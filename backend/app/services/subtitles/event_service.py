"""Subtitle Event Manipulation Service (Phase 18.5 / 18.5.1).

Provides transactional operations for interactive subtitle editing:
- Event creation, update, and deletion
- Event split and merge operations
- Batch update and full-track reconciliation
- Word timing preservation and length-weighted interpolation
- Non-overlapping timing and boundary validation
- Deterministic sequence re-indexing
- Staged ASS document compilation with rollback / compensatory recovery
- Transcript immutability guarantee (original transcripts are never modified)

Consistency Guarantee (SQLite + Local Filesystem):
Because SQLite and the Windows NTFS filesystem do not share a cross-resource two-phase
distributed lock, true hardware XA atomicity across both resources is not achievable.
Instead, mutating operations enforce the following staged-write + rollback protocol:
1. Database mutations are flushed (uncommitted) to validate DB constraints.
2. ASS document generation runs in memory. Any error rolls back the DB transaction.
3. The ASS file is written and fsynced to a unique scratch file. Any I/O error
   cleans up the scratch file and rolls back the DB transaction.
4. Existing destination `.ass` content is snapshotted in memory, and `os.replace`
   atomically replaces the destination file. If replacement fails, the scratch file
   is removed and the DB transaction is rolled back (leaving both DB and disk unchanged).
5. `session.commit()` commits the DB transaction with `compile_status='COMPILED'`.
   If DB commit fails, `session.rollback()` runs and compensatory disk recovery restores
   the snapshotted `.ass` file (or deletes the newly created `.ass` file).
"""

import json
import logging
from typing import Any, Dict, List, Optional
import uuid
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.exceptions import NotFoundError, ValidationError
from backend.app.models.clip import Clip
from backend.app.models.subtitle_event import SubtitleEvent
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.services.subtitles.ass_generator import generate_ass_document
from backend.app.services.subtitles.ass_storage import (
    atomic_write_ass_file,
    cleanup_staged_ass_file,
    commit_staged_ass_file,
    delete_ass_file,
    read_ass_file,
    stage_ass_temp_file,
)
from backend.app.services.subtitles.schemas import NormalizedWord
from backend.app.services.subtitles.sync_service import get_active_subtitle_track_for_clip
from backend.app.services.subtitles.timing_engine import interpolate_missing_word_timestamps

logger = logging.getLogger("clipsly.subtitles.event_service")

MIN_EVENT_DURATION_MS = 50


def interpolate_words_for_text(
    text: str,
    start_ms: int,
    end_ms: int,
) -> List[Dict[str, Any]]:
    """Generates length-weighted, duration-safe word timing dictionaries for a text span."""
    words = interpolate_missing_word_timestamps(
        segment_text=text,
        start_ms=start_ms,
        end_ms=end_ms,
    )
    return [w.model_dump() for w in words]


def _reindex_events(events: List[SubtitleEvent]) -> None:
    """Sorts events deterministically by start_ms and updates sequence_index."""
    events.sort(key=lambda e: (e.start_ms, e.end_ms))
    for idx, ev in enumerate(events):
        ev.sequence_index = idx


def _validate_event_bounds(
    start_ms: int,
    end_ms: int,
    clip_duration_ms: Optional[int],
) -> None:
    """Validates single-event timing bounds and minimum duration."""
    if start_ms < 0:
        raise ValidationError(f"Event start_ms cannot be negative (got {start_ms}).")
    if end_ms <= start_ms:
        raise ValidationError(
            f"Event end_ms ({end_ms}) must be strictly greater than start_ms ({start_ms})."
        )
    if (end_ms - start_ms) < MIN_EVENT_DURATION_MS:
        raise ValidationError(
            f"Event duration must be at least {MIN_EVENT_DURATION_MS}ms (got {end_ms - start_ms}ms)."
        )
    if clip_duration_ms and clip_duration_ms > 0 and end_ms > clip_duration_ms:
        raise ValidationError(
            f"Event end_ms ({end_ms}) exceeds clip duration ({clip_duration_ms}ms)."
        )


def _validate_no_overlaps(events: List[SubtitleEvent]) -> None:
    """Ensures sorted events do not overlap in clip-relative milliseconds."""
    ordered = sorted(events, key=lambda e: (e.start_ms, e.end_ms))
    for i in range(1, len(ordered)):
        prev_ev = ordered[i - 1]
        curr_ev = ordered[i]
        if curr_ev.start_ms < prev_ev.end_ms:
            raise ValidationError(
                f"Subtitle event timing overlap detected: event at [{curr_ev.start_ms}, {curr_ev.end_ms}] "
                f"overlaps preceding event [{prev_ev.start_ms}, {prev_ev.end_ms}]."
            )


async def _get_track_and_clip(
    session: AsyncSession,
    clip_id: str,
) -> tuple[Clip, SubtitleTrack]:
    """Retrieves clip and its active subtitle track with eagerly loaded events."""
    stmt_clip = select(Clip).where(Clip.id == clip_id)
    clip_res = await session.execute(stmt_clip)
    clip = clip_res.scalar_one_or_none()
    if not clip:
        raise NotFoundError(f"Clip '{clip_id}' not found.")

    track = await get_active_subtitle_track_for_clip(session=session, clip_id=clip_id)
    if not track:
        raise NotFoundError(f"No active subtitle track found for clip '{clip_id}'.")

    return clip, track


async def _commit_with_ass_recompilation(
    session: AsyncSession,
    clip_id: str,
    track: SubtitleTrack,
    recompile: bool = True,
) -> SubtitleTrack:
    """Flushes DB changes, performs staged ASS write + replacement, and commits DB cleanly."""
    _reindex_events(track.events)

    try:
        await session.flush()
    except Exception:
        await session.rollback()
        raise

    if not recompile:
        track.compile_status = "DRAFT"
        try:
            await session.commit()
        except Exception:
            await session.rollback()
            raise
    else:
        # Step 1: Compile ASS document in memory before modifying filesystem or committing DB
        try:
            ass_doc = generate_ass_document(track=track)
        except Exception:
            await session.rollback()
            raise

        # Step 2: Snapshot previous .ass content for compensatory recovery if DB commit fails
        previous_ass = read_ass_file(clip_id)

        # Step 3: Stage temporary .ass file on disk (write + flush + fsync)
        temp_path = None
        try:
            temp_path, dest_path = stage_ass_temp_file(clip_id=clip_id, content=ass_doc)
        except Exception:
            cleanup_staged_ass_file(temp_path)
            await session.rollback()
            raise

        # Step 4: Atomically replace destination .ass file before DB commit
        try:
            commit_staged_ass_file(temp_path, dest_path)
        except Exception:
            cleanup_staged_ass_file(temp_path)
            await session.rollback()
            raise

        track.ass_file_path = str(dest_path)
        track.compile_status = "COMPILED"

        # Step 5: Commit DB transaction; run compensatory restore on disk if commit fails
        try:
            await session.commit()
        except Exception as db_exc:
            await session.rollback()
            try:
                if previous_ass is not None:
                    atomic_write_ass_file(clip_id=clip_id, content=previous_ass)
                else:
                    delete_ass_file(clip_id=clip_id)
            except Exception as restore_exc:
                logger.critical(
                    "DB commit failed AND compensatory ASS restore failed for clip %s: %s (restore err: %s)",
                    clip_id,
                    db_exc,
                    restore_exc,
                )
            raise

    fresh_track = await get_active_subtitle_track_for_clip(session=session, clip_id=clip_id)
    if not fresh_track:
        raise NotFoundError(f"Track for clip '{clip_id}' disappeared unexpectedly.")
    return fresh_track


def _remap_words_preserving_timestamps(
    existing_words_json: Optional[str],
    new_text: str,
    start_ms: int,
    end_ms: int,
) -> List[Dict[str, Any]]:
    """Preserves original per-word timestamps when word count matches after manual edit; falls back to interpolation."""
    tokens = new_text.strip().split()
    if existing_words_json and existing_words_json.strip():
        try:
            old_words = json.loads(existing_words_json)
            if isinstance(old_words, list) and len(old_words) == len(tokens) and len(tokens) > 0:
                preserved: List[Dict[str, Any]] = []
                valid_order = True
                for idx, (ow, tok) in enumerate(zip(old_words, tokens)):
                    ws = int(ow.get("start_ms", start_ms))
                    we = int(ow.get("end_ms", end_ms))
                    if ws < start_ms or we > end_ms or we <= ws or (idx > 0 and ws < preserved[-1]["end_ms"]):
                        valid_order = False
                        break
                    item_dict: Dict[str, Any] = {"text": tok, "start_ms": ws, "end_ms": we}
                    if ow.get("confidence") is not None:
                        item_dict["confidence"] = ow["confidence"]
                    preserved.append(item_dict)
                if valid_order:
                    return preserved
        except Exception:
            pass
    return interpolate_words_for_text(new_text, start_ms, end_ms)


async def update_subtitle_event(
    session: AsyncSession,
    clip_id: str,
    event_id: str,
    text: Optional[str] = None,
    start_ms: Optional[int] = None,
    end_ms: Optional[int] = None,
    style_name: Optional[str] = None,
    words: Optional[List[NormalizedWord]] = None,
    needs_review: Optional[bool] = None,
    recompile: bool = True,
) -> tuple[SubtitleTrack, SubtitleEvent]:
    """Updates text, timing, or style for an existing subtitle event."""
    clip, track = await _get_track_and_clip(session=session, clip_id=clip_id)

    target_ev: Optional[SubtitleEvent] = next(
        (ev for ev in track.events if ev.id == event_id),
        None,
    )
    if not target_ev:
        raise NotFoundError(f"Subtitle event '{event_id}' not found in active track.")

    # 1. Timing validation
    new_start = start_ms if start_ms is not None else target_ev.start_ms
    new_end = end_ms if end_ms is not None else target_ev.end_ms
    _validate_event_bounds(new_start, new_end, clip.duration_ms)

    timing_changed = (new_start != target_ev.start_ms) or (new_end != target_ev.end_ms)
    text_changed = text is not None and text.strip() != target_ev.text

    target_ev.start_ms = new_start
    target_ev.end_ms = new_end

    if text is not None:
        clean_text = text.strip()
        if not clean_text:
            raise ValidationError("Subtitle text cannot be empty or whitespace only.")
        target_ev.text = clean_text

    if style_name is not None:
        target_ev.style_name = style_name

    # Check non-overlap against all other events
    _validate_no_overlaps(track.events)

    # 2. Word timing synchronization (preserve existing word timestamps on manual text fix when aligned)
    if words is not None:
        words_dicts = [w.model_dump() for w in words]
        target_ev.words_json = json.dumps(words_dicts, ensure_ascii=False)
    elif text_changed and not timing_changed:
        remapped = _remap_words_preserving_timestamps(target_ev.words_json, target_ev.text, new_start, new_end)
        target_ev.words_json = json.dumps(remapped, ensure_ascii=False)
    elif timing_changed:
        interpolated = interpolate_words_for_text(target_ev.text, new_start, new_end)
        target_ev.words_json = json.dumps(interpolated, ensure_ascii=False)

    target_ev.is_modified = True
    if needs_review is not None:
        target_ev.needs_review = needs_review
        if not needs_review:
            target_ev.review_reason = None
    elif text_changed:
        target_ev.needs_review = False
        target_ev.review_reason = None

    fresh_track = await _commit_with_ass_recompilation(
        session=session,
        clip_id=clip_id,
        track=track,
        recompile=recompile,
    )
    fresh_ev = next((e for e in fresh_track.events if e.id == event_id), target_ev)
    return fresh_track, fresh_ev


async def create_subtitle_event(
    session: AsyncSession,
    clip_id: str,
    start_ms: int,
    end_ms: int,
    text: str,
    style_name: str = "Default",
    words: Optional[List[NormalizedWord]] = None,
    recompile: bool = True,
) -> tuple[SubtitleTrack, SubtitleEvent]:
    """Creates a new subtitle event in the clip's active track."""
    clip, track = await _get_track_and_clip(session=session, clip_id=clip_id)

    _validate_event_bounds(start_ms, end_ms, clip.duration_ms)

    clean_text = text.strip()
    if not clean_text:
        raise ValidationError("Subtitle text cannot be empty or whitespace only.")

    if words is not None and len(words) > 0:
        words_dicts = [w.model_dump() for w in words]
    else:
        words_dicts = interpolate_words_for_text(clean_text, start_ms, end_ms)

    new_event_id = str(uuid.uuid4())
    new_event = SubtitleEvent(
        id=new_event_id,
        track_id=track.id,
        sequence_index=len(track.events),
        start_ms=start_ms,
        end_ms=end_ms,
        text=clean_text,
        words_json=json.dumps(words_dicts, ensure_ascii=False),
        style_name=style_name or "Default",
        is_modified=True,
    )
    session.add(new_event)
    track.events.append(new_event)

    _validate_no_overlaps(track.events)

    fresh_track = await _commit_with_ass_recompilation(
        session=session,
        clip_id=clip_id,
        track=track,
        recompile=recompile,
    )
    fresh_ev = next((e for e in fresh_track.events if e.id == new_event_id), new_event)
    return fresh_track, fresh_ev


async def delete_subtitle_event(
    session: AsyncSession,
    clip_id: str,
    event_id: str,
    recompile: bool = True,
) -> SubtitleTrack:
    """Deletes a subtitle event and re-indexes remaining events."""
    _, track = await _get_track_and_clip(session=session, clip_id=clip_id)

    target_ev: Optional[SubtitleEvent] = next(
        (ev for ev in track.events if ev.id == event_id),
        None,
    )
    if not target_ev:
        raise NotFoundError(f"Subtitle event '{event_id}' not found in active track.")

    await session.delete(target_ev)
    track.events = [ev for ev in track.events if ev.id != event_id]

    return await _commit_with_ass_recompilation(
        session=session,
        clip_id=clip_id,
        track=track,
        recompile=recompile,
    )


def _split_persisted_words_if_clean(
    target_ev: SubtitleEvent,
    split_ms: int,
    t1: str,
    t2: str,
) -> Optional[tuple[List[Dict[str, Any]], List[Dict[str, Any]]]]:
    """Splits persisted word timestamps cleanly around split_ms without fabricating timings
    when existing words match the split halves. Returns None if interpolation fallback is needed.
    """
    if not target_ev.words_json:
        return None
    try:
        raw_words = json.loads(target_ev.words_json)
    except Exception:
        return None
    if not isinstance(raw_words, list) or len(raw_words) < 2:
        return None

    w1_candidates: List[Dict[str, Any]] = []
    w2_candidates: List[Dict[str, Any]] = []
    for w in raw_words:
        w_start = int(w.get("start_ms", target_ev.start_ms))
        w_end = int(w.get("end_ms", target_ev.end_ms))
        w_text = str(w.get("text") or w.get("word") or "").strip()
        if not w_text:
            continue
        mid = (w_start + w_end) / 2.0
        if mid <= split_ms:
            clamped_end = min(split_ms, max(w_start + 1, w_end))
            clamped_start = max(target_ev.start_ms, min(w_start, clamped_end - 1))
            w1_candidates.append({
                "text": w_text,
                "start_ms": clamped_start,
                "end_ms": clamped_end,
                **({"confidence": w["confidence"]} if "confidence" in w and w["confidence"] is not None else {}),
            })
        else:
            clamped_start = max(split_ms, min(w_start, target_ev.end_ms - 1))
            clamped_end = max(clamped_start + 1, min(target_ev.end_ms, w_end))
            w2_candidates.append({
                "text": w_text,
                "start_ms": clamped_start,
                "end_ms": clamped_end,
                **({"confidence": w["confidence"]} if "confidence" in w and w["confidence"] is not None else {}),
            })

    if not w1_candidates or not w2_candidates:
        return None

    joined1 = " ".join(w["text"] for w in w1_candidates)
    joined2 = " ".join(w["text"] for w in w2_candidates)
    if joined1 != t1 or joined2 != t2:
        return None

    return w1_candidates, w2_candidates


async def split_subtitle_event(
    session: AsyncSession,
    clip_id: str,
    event_id: str,
    split_ms: int,
    first_part_text: Optional[str] = None,
    second_part_text: Optional[str] = None,
    recompile: bool = True,
) -> tuple[SubtitleTrack, SubtitleEvent, SubtitleEvent]:
    """Splits an existing subtitle event into two consecutive events at split_ms."""
    _, track = await _get_track_and_clip(session=session, clip_id=clip_id)

    target_ev: Optional[SubtitleEvent] = next(
        (ev for ev in track.events if ev.id == event_id),
        None,
    )
    if not target_ev:
        raise NotFoundError(f"Subtitle event '{event_id}' not found in active track.")

    min_split = target_ev.start_ms + MIN_EVENT_DURATION_MS
    max_split = target_ev.end_ms - MIN_EVENT_DURATION_MS

    if min_split > max_split:
        raise ValidationError(
            f"Event duration ({target_ev.end_ms - target_ev.start_ms}ms) is too short to split "
            f"(minimum split part duration is {MIN_EVENT_DURATION_MS}ms each)."
        )

    if split_ms < min_split or split_ms > max_split:
        raise ValidationError(
            f"split_ms ({split_ms}) must be between {min_split}ms and {max_split}ms."
        )

    # Determine texts
    if first_part_text is not None or second_part_text is not None:
        if first_part_text is None or second_part_text is None:
            raise ValidationError("Both first_part_text and second_part_text must be provided together.")
        t1 = first_part_text.strip()
        t2 = second_part_text.strip()
        if not t1 or not t2:
            raise ValidationError("Split text parts cannot be empty.")
    else:
        words = target_ev.text.strip().split()
        if len(words) <= 1:
            t1 = target_ev.text
            t2 = target_ev.text
        else:
            ratio = (split_ms - target_ev.start_ms) / (target_ev.end_ms - target_ev.start_ms)
            split_idx = max(1, min(len(words) - 1, round(ratio * len(words))))
            t1 = " ".join(words[:split_idx])
            t2 = " ".join(words[split_idx:])

    preserved_split = _split_persisted_words_if_clean(target_ev, split_ms, t1, t2)
    if preserved_split is not None:
        words1, words2 = preserved_split
    else:
        words1 = interpolate_words_for_text(t1, target_ev.start_ms, split_ms)
        words2 = interpolate_words_for_text(t2, split_ms, target_ev.end_ms)

    original_end_ms = target_ev.end_ms
    style_name = target_ev.style_name
    part2_id = str(uuid.uuid4())

    target_ev.end_ms = split_ms
    target_ev.text = t1
    target_ev.words_json = json.dumps(words1, ensure_ascii=False)
    target_ev.is_modified = True

    part2_ev = SubtitleEvent(
        id=part2_id,
        track_id=track.id,
        sequence_index=target_ev.sequence_index + 1,
        start_ms=split_ms,
        end_ms=original_end_ms,
        text=t2,
        words_json=json.dumps(words2, ensure_ascii=False),
        style_name=style_name,
        is_modified=True,
    )
    session.add(part2_ev)
    track.events.append(part2_ev)

    fresh_track = await _commit_with_ass_recompilation(
        session=session,
        clip_id=clip_id,
        track=track,
        recompile=recompile,
    )
    fresh_ev1 = next((e for e in fresh_track.events if e.id == event_id), target_ev)
    fresh_ev2 = next((e for e in fresh_track.events if e.id == part2_id), part2_ev)
    return fresh_track, fresh_ev1, fresh_ev2


async def merge_subtitle_events(
    session: AsyncSession,
    clip_id: str,
    event_ids: List[str],
    recompile: bool = True,
) -> tuple[SubtitleTrack, SubtitleEvent]:
    """Merges two or more adjacent subtitle events into a single consolidated event."""
    if len(event_ids) < 2:
        raise ValidationError("At least two event IDs are required to merge.")

    if len(set(event_ids)) != len(event_ids):
        raise ValidationError("Duplicate event IDs are not allowed when merging subtitle events.")

    _, track = await _get_track_and_clip(session=session, clip_id=clip_id)

    id_set = set(event_ids)
    selected_events = [ev for ev in track.events if ev.id in id_set]

    if len(selected_events) != len(event_ids):
        found_ids = {e.id for e in selected_events}
        missing = sorted(id_set - found_ids)
        raise NotFoundError(f"Subtitle event(s) not found in track: {missing}")

    # Sort selected events chronologically
    selected_events.sort(key=lambda e: (e.start_ms, e.sequence_index))

    # Verify adjacency: sequence indices must be strictly consecutive in the track
    track_events_sorted = sorted(track.events, key=lambda e: e.sequence_index)
    track_id_order = [e.id for e in track_events_sorted]

    first_idx = track_id_order.index(selected_events[0].id)
    for i, ev in enumerate(selected_events):
        expected_idx = first_idx + i
        if expected_idx >= len(track_id_order) or track_id_order[expected_idx] != ev.id:
            raise ValidationError(
                "Cannot merge non-adjacent subtitle events. All events to merge must be consecutive in the timeline."
            )

    merged_start_ms = selected_events[0].start_ms
    merged_end_ms = selected_events[-1].end_ms
    merged_text = " ".join(e.text.strip() for e in selected_events)

    # Combine preserved word timings
    merged_words: List[Dict[str, Any]] = []
    for ev in selected_events:
        ev_words: List[Dict[str, Any]] = []
        if ev.words_json:
            try:
                ev_words = json.loads(ev.words_json)
            except Exception:
                pass
        if not ev_words:
            ev_words = interpolate_words_for_text(ev.text, ev.start_ms, ev.end_ms)
        merged_words.extend(ev_words)

    base_ev = selected_events[0]
    base_ev.start_ms = merged_start_ms
    base_ev.end_ms = merged_end_ms
    base_ev.text = merged_text
    base_ev.words_json = json.dumps(merged_words, ensure_ascii=False)
    base_ev.is_modified = True

    events_to_delete = selected_events[1:]
    for ev in events_to_delete:
        await session.delete(ev)

    delete_ids = {e.id for e in events_to_delete}
    track.events = [e for e in track.events if e.id not in delete_ids]

    fresh_track = await _commit_with_ass_recompilation(
        session=session,
        clip_id=clip_id,
        track=track,
        recompile=recompile,
    )
    fresh_base_ev = next((e for e in fresh_track.events if e.id == base_ev.id), base_ev)
    return fresh_track, fresh_base_ev


async def batch_update_subtitle_events(
    session: AsyncSession,
    clip_id: str,
    event_updates: List[Dict[str, Any]],
    replace_all: bool = False,
    recompile: bool = True,
) -> SubtitleTrack:
    """Atomically updates multiple subtitle events or reconciles the entire track."""
    if not replace_all and len(event_updates) == 0:
        raise ValidationError("At least one event update is required when replace_all is false.")

    seen_ids: set[str] = set()
    for item in event_updates:
        ev_id = item.get("id")
        if not ev_id:
            raise ValidationError("Each batch event item must specify a non-empty 'id'.")
        if ev_id in seen_ids:
            raise ValidationError(f"Duplicate event ID '{ev_id}' detected in batch payload.")
        seen_ids.add(ev_id)

    clip, track = await _get_track_and_clip(session=session, clip_id=clip_id)
    event_map = {e.id: e for e in track.events}

    if replace_all:
        # Delete events not present in reconciled track state
        removed_events = [e for e in track.events if e.id not in seen_ids]
        for rem in removed_events:
            await session.delete(rem)
        next_events: List[SubtitleEvent] = []
    else:
        next_events = list(track.events)

    for item in event_updates:
        ev_id = item["id"]
        if ev_id not in event_map:
            if not replace_all:
                raise NotFoundError(f"Event '{ev_id}' not found in active subtitle track.")
            # Create new event created locally during draft editing (split/create)
            new_start = item["start_ms"]
            new_end = item["end_ms"]
            clean_text = item["text"].strip()
            _validate_event_bounds(new_start, new_end, clip.duration_ms)
            if not clean_text:
                raise ValidationError("Event text cannot be empty.")

            raw_words = item.get("words")
            if raw_words:
                words_dicts = [
                    w.model_dump() if hasattr(w, "model_dump") else dict(w)
                    for w in raw_words
                ]
            else:
                words_dicts = interpolate_words_for_text(clean_text, new_start, new_end)

            new_ev = SubtitleEvent(
                id=ev_id if len(ev_id) <= 36 else str(uuid.uuid4()),
                track_id=track.id,
                sequence_index=len(next_events),
                start_ms=new_start,
                end_ms=new_end,
                text=clean_text,
                words_json=json.dumps(words_dicts, ensure_ascii=False),
                style_name=item.get("style_name") or "Default",
                is_modified=True,
            )
            session.add(new_ev)
            next_events.append(new_ev)
            continue

        ev = event_map[ev_id]
        new_start = item.get("start_ms", ev.start_ms)
        new_end = item.get("end_ms", ev.end_ms)
        new_text = item.get("text", ev.text)

        _validate_event_bounds(new_start, new_end, clip.duration_ms)
        clean_text = new_text.strip()
        if not clean_text:
            raise ValidationError("Event text cannot be empty.")

        timing_changed = new_start != ev.start_ms or new_end != ev.end_ms
        text_changed = clean_text != ev.text
        timing_or_text_changed = timing_changed or text_changed

        ev.start_ms = new_start
        ev.end_ms = new_end
        ev.text = clean_text
        if item.get("style_name"):
            ev.style_name = item["style_name"]

        raw_words = item.get("words")
        if raw_words:
            words_dicts = [
                w.model_dump() if hasattr(w, "model_dump") else dict(w)
                for w in raw_words
            ]
            ev.words_json = json.dumps(words_dicts, ensure_ascii=False)
            if timing_or_text_changed:
                ev.is_modified = True
        elif text_changed and not timing_changed:
            ev.words_json = json.dumps(
                _remap_words_preserving_timestamps(ev.words_json, clean_text, new_start, new_end),
                ensure_ascii=False,
            )
            ev.is_modified = True
        elif timing_or_text_changed:
            ev.words_json = json.dumps(
                interpolate_words_for_text(clean_text, new_start, new_end),
                ensure_ascii=False,
            )
            ev.is_modified = True

        if item.get("needs_review") is not None:
            ev.needs_review = bool(item["needs_review"])
            if not ev.needs_review:
                ev.review_reason = None
        elif text_changed:
            ev.needs_review = False
            ev.review_reason = None

        if replace_all:
            next_events.append(ev)

    if replace_all:
        track.events = next_events

    _validate_no_overlaps(track.events)

    return await _commit_with_ass_recompilation(
        session=session,
        clip_id=clip_id,
        track=track,
        recompile=recompile,
    )
