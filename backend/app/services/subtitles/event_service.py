"""Subtitle Event Manipulation Service (Phase 18.5).

Provides transactional operations for interactive subtitle editing:
- Event creation, update, and deletion
- Event split and merge operations
- Word timing preservation and interpolation
- Deterministic sequence re-indexing
- Atomic ASS document re-compilation
- Transcript immutability guarantee (original transcripts are never modified)
"""

import json
import logging
import math
from typing import Any, Dict, List, Optional
import uuid
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.exceptions import NotFoundError, ValidationError
from backend.app.models.clip import Clip
from backend.app.models.subtitle_event import SubtitleEvent
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.services.subtitles.schemas import NormalizedWord
from backend.app.services.subtitles.sync_service import (
    compile_and_save_ass_for_clip,
    get_active_subtitle_track_for_clip,
)

logger = logging.getLogger("clipsly.subtitles.event_service")

MIN_EVENT_DURATION_MS = 50


def interpolate_words_for_text(
    text: str,
    start_ms: int,
    end_ms: int,
) -> List[Dict[str, Any]]:
    """Generates evenly distributed word timing dictionaries for a given text span."""
    clean_text = text.strip()
    if not clean_text:
        return []

    tokens = clean_text.split()
    count = len(tokens)
    duration_ms = max(count, end_ms - start_ms)
    token_dur = max(1, duration_ms // count)

    words: List[Dict[str, Any]] = []
    current_ms = start_ms

    for i, tok in enumerate(tokens):
        if i == count - 1:
            w_end = end_ms
        else:
            w_end = min(end_ms - 1, current_ms + token_dur)

        words.append({
            "text": tok,
            "start_ms": current_ms,
            "end_ms": max(current_ms + 1, w_end),
        })
        current_ms = w_end

    return words


def _reindex_events(events: List[SubtitleEvent]) -> None:
    """Sorts events deterministically by start_ms and updates sequence_index."""
    events.sort(key=lambda e: (e.start_ms, e.end_ms))
    for idx, ev in enumerate(events):
        ev.sequence_index = idx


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


async def update_subtitle_event(
    session: AsyncSession,
    clip_id: str,
    event_id: str,
    text: Optional[str] = None,
    start_ms: Optional[int] = None,
    end_ms: Optional[int] = None,
    style_name: Optional[str] = None,
    words: Optional[List[NormalizedWord]] = None,
    recompile: bool = True,
) -> tuple[SubtitleTrack, SubtitleEvent]:
    """Updates text, timing, or style for an existing subtitle event."""
    clip, track = await _get_track_and_clip(session=session, clip_id=clip_id)

    target_ev: Optional[SubtitleEvent] = None
    for ev in track.events:
        if ev.id == event_id:
            target_ev = ev
            break

    if not target_ev:
        raise NotFoundError(f"Subtitle event '{event_id}' not found in active track.")

    # 1. Timing validation
    new_start = start_ms if start_ms is not None else target_ev.start_ms
    new_end = end_ms if end_ms is not None else target_ev.end_ms

    if new_start < 0:
        raise ValidationError(f"Event start_ms cannot be negative (got {new_start}).")

    if new_end <= new_start:
        raise ValidationError(
            f"Event end_ms ({new_end}) must be strictly greater than start_ms ({new_start})."
        )

    if (new_end - new_start) < MIN_EVENT_DURATION_MS:
        raise ValidationError(
            f"Event duration must be at least {MIN_EVENT_DURATION_MS}ms (got {new_end - new_start}ms)."
        )

    if clip.duration_ms and new_end > clip.duration_ms:
        raise ValidationError(
            f"Event end_ms ({new_end}) exceeds clip duration ({clip.duration_ms}ms)."
        )

    timing_changed = (new_start != target_ev.start_ms) or (new_end != target_ev.end_ms)
    target_ev.start_ms = new_start
    target_ev.end_ms = new_end

    # 2. Text and Words validation
    if text is not None:
        clean_text = text.strip()
        if not clean_text:
            raise ValidationError("Subtitle text cannot be empty or whitespace only.")
        text_changed = (clean_text != target_ev.text)
        target_ev.text = clean_text

        if words is not None:
            # Explicit word timing provided
            words_dicts = [w.model_dump() for w in words]
            target_ev.words_json = json.dumps(words_dicts, ensure_ascii=False)
        elif text_changed or timing_changed:
            # Rebuild word timings across the new timing range
            words_dicts = interpolate_words_for_text(clean_text, new_start, new_end)
            target_ev.words_json = json.dumps(words_dicts, ensure_ascii=False)
    elif timing_changed:
        # Scale existing word timestamps or interpolate
        words_dicts = interpolate_words_for_text(target_ev.text, new_start, new_end)
        target_ev.words_json = json.dumps(words_dicts, ensure_ascii=False)

    if style_name is not None:
        target_ev.style_name = style_name.strip() or "Default"

    target_ev.is_modified = True

    _reindex_events(track.events)
    await session.commit()

    # 4. Atomic ASS document re-compilation
    if recompile:
        await compile_and_save_ass_for_clip(session=session, clip_id=clip_id)

    # Reload fresh track with events
    fresh_track = await get_active_subtitle_track_for_clip(session=session, clip_id=clip_id)
    if not fresh_track:
        raise NotFoundError(f"Track for clip '{clip_id}' disappeared unexpectedly.")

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

    if start_ms < 0:
        raise ValidationError(f"Event start_ms cannot be negative (got {start_ms}).")

    if end_ms <= start_ms:
        raise ValidationError(f"Event end_ms ({end_ms}) must be strictly greater than start_ms ({start_ms}).")

    if (end_ms - start_ms) < MIN_EVENT_DURATION_MS:
        raise ValidationError(f"Event duration must be at least {MIN_EVENT_DURATION_MS}ms.")

    if clip.duration_ms and end_ms > clip.duration_ms:
        raise ValidationError(f"Event end_ms ({end_ms}) exceeds clip duration ({clip.duration_ms}ms).")

    clean_text = text.strip()
    if not clean_text:
        raise ValidationError("Subtitle text cannot be empty or whitespace only.")

    if words is not None and len(words) > 0:
        words_dicts = [w.model_dump() for w in words]
    else:
        words_dicts = interpolate_words_for_text(clean_text, start_ms, end_ms)

    new_event = SubtitleEvent(
        id=str(uuid.uuid4()),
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

    _reindex_events(track.events)
    await session.commit()

    if recompile:
        await compile_and_save_ass_for_clip(session=session, clip_id=clip_id)

    fresh_track = await get_active_subtitle_track_for_clip(session=session, clip_id=clip_id)
    if not fresh_track:
        raise NotFoundError(f"Track for clip '{clip_id}' disappeared unexpectedly.")

    fresh_ev = next((e for e in fresh_track.events if e.id == new_event.id), new_event)
    return fresh_track, fresh_ev


async def delete_subtitle_event(
    session: AsyncSession,
    clip_id: str,
    event_id: str,
    recompile: bool = True,
) -> SubtitleTrack:
    """Deletes a subtitle event and re-indexes remaining events."""
    _, track = await _get_track_and_clip(session=session, clip_id=clip_id)

    target_ev: Optional[SubtitleEvent] = None
    for ev in track.events:
        if ev.id == event_id:
            target_ev = ev
            break

    if not target_ev:
        raise NotFoundError(f"Subtitle event '{event_id}' not found in active track.")

    await session.delete(target_ev)
    track.events = [ev for ev in track.events if ev.id != event_id]

    _reindex_events(track.events)
    await session.commit()

    if recompile:
        await compile_and_save_ass_for_clip(session=session, clip_id=clip_id)

    fresh_track = await get_active_subtitle_track_for_clip(session=session, clip_id=clip_id)
    if not fresh_track:
        raise NotFoundError(f"Track for clip '{clip_id}' disappeared unexpectedly.")

    return fresh_track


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

    target_ev: Optional[SubtitleEvent] = None
    for ev in track.events:
        if ev.id == event_id:
            target_ev = ev
            break

    if not target_ev:
        raise NotFoundError(f"Subtitle event '{event_id}' not found in active track.")

    # Validate split timestamp
    min_split = target_ev.start_ms + MIN_EVENT_DURATION_MS
    max_split = target_ev.end_ms - MIN_EVENT_DURATION_MS

    if split_ms < min_split or split_ms > max_split:
        raise ValidationError(
            f"split_ms ({split_ms}) must be between {min_split}ms and {max_split}ms."
        )

    # Determine texts
    if first_part_text is not None and second_part_text is not None:
        t1 = first_part_text.strip()
        t2 = second_part_text.strip()
        if not t1 or not t2:
            raise ValidationError("Split text parts cannot be empty.")
    else:
        # Split text proportionally by words
        words = target_ev.text.strip().split()
        if len(words) <= 1:
            t1 = target_ev.text
            t2 = target_ev.text
        else:
            ratio = (split_ms - target_ev.start_ms) / (target_ev.end_ms - target_ev.start_ms)
            split_idx = max(1, min(len(words) - 1, round(ratio * len(words))))
            t1 = " ".join(words[:split_idx])
            t2 = " ".join(words[split_idx:])

    words1 = interpolate_words_for_text(t1, target_ev.start_ms, split_ms)
    words2 = interpolate_words_for_text(t2, split_ms, target_ev.end_ms)

    original_end_ms = target_ev.end_ms
    style_name = target_ev.style_name
    part2_id = str(uuid.uuid4())

    # Part 1: Modify existing event
    target_ev.end_ms = split_ms
    target_ev.text = t1
    target_ev.words_json = json.dumps(words1, ensure_ascii=False)
    target_ev.is_modified = True

    # Part 2: Create new event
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

    _reindex_events(track.events)
    await session.commit()

    if recompile:
        await compile_and_save_ass_for_clip(session=session, clip_id=clip_id)

    fresh_track = await get_active_subtitle_track_for_clip(session=session, clip_id=clip_id)
    if not fresh_track:
        raise NotFoundError(f"Track for clip '{clip_id}' disappeared unexpectedly.")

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

    _, track = await _get_track_and_clip(session=session, clip_id=clip_id)

    id_set = set(event_ids)
    selected_events = [ev for ev in track.events if ev.id in id_set]

    if len(selected_events) != len(event_ids):
        found_ids = {e.id for e in selected_events}
        missing = id_set - found_ids
        raise NotFoundError(f"Subtitle event(s) not found in track: {list(missing)}")

    # Sort selected events chronologically
    selected_events.sort(key=lambda e: (e.start_ms, e.sequence_index))

    # Verify adjacency: sequence indices must be consecutive in the track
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

    # Combine word timings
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

    # Base event receives merged data
    base_ev = selected_events[0]
    base_ev.start_ms = merged_start_ms
    base_ev.end_ms = merged_end_ms
    base_ev.text = merged_text
    base_ev.words_json = json.dumps(merged_words, ensure_ascii=False)
    base_ev.is_modified = True

    # Delete subsequent merged events
    events_to_delete = selected_events[1:]
    for ev in events_to_delete:
        await session.delete(ev)

    delete_ids = {e.id for e in events_to_delete}
    track.events = [e for e in track.events if e.id not in delete_ids]

    _reindex_events(track.events)
    await session.commit()

    if recompile:
        await compile_and_save_ass_for_clip(session=session, clip_id=clip_id)

    fresh_track = await get_active_subtitle_track_for_clip(session=session, clip_id=clip_id)
    if not fresh_track:
        raise NotFoundError(f"Track for clip '{clip_id}' disappeared unexpectedly.")

    fresh_base_ev = next((e for e in fresh_track.events if e.id == base_ev.id), base_ev)
    return fresh_track, fresh_base_ev


async def batch_update_subtitle_events(
    session: AsyncSession,
    clip_id: str,
    event_updates: List[Dict[str, Any]],
    recompile: bool = True,
) -> SubtitleTrack:
    """Updates multiple subtitle events in a single atomic database transaction."""
    clip, track = await _get_track_and_clip(session=session, clip_id=clip_id)

    event_map = {e.id: e for e in track.events}

    for item in event_updates:
        ev_id = item["id"]
        if ev_id not in event_map:
            raise NotFoundError(f"Event '{ev_id}' not found in active subtitle track.")

        ev = event_map[ev_id]
        new_start = item.get("start_ms", ev.start_ms)
        new_end = item.get("end_ms", ev.end_ms)
        new_text = item.get("text", ev.text)

        if new_start < 0:
            raise ValidationError(f"Event start_ms cannot be negative (got {new_start}).")
        if new_end <= new_start:
            raise ValidationError(f"Event end_ms ({new_end}) must be greater than start_ms ({new_start}).")
        if (new_end - new_start) < MIN_EVENT_DURATION_MS:
            raise ValidationError(f"Event duration must be at least {MIN_EVENT_DURATION_MS}ms.")
        if clip.duration_ms and new_end > clip.duration_ms:
            raise ValidationError(f"Event end_ms ({new_end}) exceeds clip duration ({clip.duration_ms}ms).")

        clean_text = new_text.strip()
        if not clean_text:
            raise ValidationError("Event text cannot be empty.")

        timing_or_text_changed = (
            new_start != ev.start_ms or new_end != ev.end_ms or clean_text != ev.text
        )

        ev.start_ms = new_start
        ev.end_ms = new_end
        ev.text = clean_text

        if timing_or_text_changed:
            ev.words_json = json.dumps(
                interpolate_words_for_text(clean_text, new_start, new_end),
                ensure_ascii=False,
            )
            ev.is_modified = True

    _reindex_events(track.events)
    await session.commit()

    if recompile:
        await compile_and_save_ass_for_clip(session=session, clip_id=clip_id)

    fresh_track = await get_active_subtitle_track_for_clip(session=session, clip_id=clip_id)
    if not fresh_track:
        raise NotFoundError(f"Track for clip '{clip_id}' disappeared unexpectedly.")

    return fresh_track
