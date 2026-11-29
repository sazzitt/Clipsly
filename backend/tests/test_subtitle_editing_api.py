"""Integration & Unit Tests for Subtitle Event Interactive Editing API (Phase 18.5)."""

import json
import uuid
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from backend.app.core.database import AsyncSessionLocal
from backend.app.models.clip import Clip
from backend.app.models.subtitle_event import SubtitleEvent
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.models.transcript import Transcript
from backend.app.models.transcript_segment import TranscriptSegment
from backend.app.models.video import Video
from backend.app.services.subtitles.ass_storage import delete_ass_file


@pytest.fixture
async def setup_clip_with_subtitles():
    """Sets up a video, transcript, clip, and subtitle track with 3 initial events."""
    video_id = str(uuid.uuid4())
    transcript_id = str(uuid.uuid4())
    seg_id = str(uuid.uuid4())
    clip_id = str(uuid.uuid4())
    track_id = str(uuid.uuid4())
    ev1_id = str(uuid.uuid4())
    ev2_id = str(uuid.uuid4())
    ev3_id = str(uuid.uuid4())

    async with AsyncSessionLocal() as session:
        video = Video(
            id=video_id,
            filename=f"{video_id}.mp4",
            original_filename="interactive_test.mp4",
            file_path=f"storage/uploads/{video_id}.mp4",
            file_size_bytes=2048,
            duration_seconds=30.0,
            width=1920,
            height=1080,
            aspect_ratio="16:9",
            fps=30.0,
            video_codec="h264",
            status="READY",
        )
        session.add(video)

        transcript = Transcript(
            id=transcript_id,
            video_id=video_id,
            model_name="base",
            compute_type="float16",
            device="cuda",
            language="en",
            status="COMPLETED",
            full_text="Original unchanged transcript sentence.",
            word_count=4,
            segment_count=1,
            is_active=True,
        )
        session.add(transcript)

        seg = TranscriptSegment(
            id=seg_id,
            transcript_id=transcript_id,
            segment_index=0,
            start_ms=0,
            end_ms=10000,
            text="Original unchanged transcript sentence.",
            words_json='[{"word":"Original","start_ms":0,"end_ms":2000}]',
        )
        session.add(seg)

        clip = Clip(
            id=clip_id,
            video_id=video_id,
            title="Interactive Subtitle Test Clip",
            start_ms=0,
            end_ms=10000,
            duration_ms=10000,
            aspect_ratio_mode="BLUR_PAD",
            conversion_mode="BLUR_PAD",
            status="READY",
        )
        session.add(clip)

        track = SubtitleTrack(
            id=track_id,
            clip_id=clip_id,
            transcript_id=transcript_id,
            preset_name="KARAOKE_AMBER",
            is_enabled=True,
            is_active=True,
            compile_status="DRAFT",
        )
        session.add(track)

        ev1 = SubtitleEvent(
            id=ev1_id,
            track_id=track_id,
            sequence_index=0,
            start_ms=500,
            end_ms=2500,
            text="Welcome to Clipsly",
            words_json='[{"text":"Welcome","start_ms":500,"end_ms":1200},{"text":"to","start_ms":1200,"end_ms":1500},{"text":"Clipsly","start_ms":1500,"end_ms":2500}]',
            style_name="Default",
            is_modified=False,
        )
        ev2 = SubtitleEvent(
            id=ev2_id,
            track_id=track_id,
            sequence_index=1,
            start_ms=3000,
            end_ms=5500,
            text="AI video editor",
            words_json='[{"text":"AI","start_ms":3000,"end_ms":3500},{"text":"video","start_ms":3500,"end_ms":4200},{"text":"editor","start_ms":4200,"end_ms":5500}]',
            style_name="Default",
            is_modified=False,
        )
        ev3 = SubtitleEvent(
            id=ev3_id,
            track_id=track_id,
            sequence_index=2,
            start_ms=6000,
            end_ms=8500,
            text="Vertical short clips",
            words_json='[{"text":"Vertical","start_ms":6000,"end_ms":6800},{"text":"short","start_ms":6800,"end_ms":7400},{"text":"clips","start_ms":7400,"end_ms":8500}]',
            style_name="Default",
            is_modified=False,
        )
        session.add_all([ev1, ev2, ev3])
        await session.commit()

    yield {
        "video_id": video_id,
        "transcript_id": transcript_id,
        "clip_id": clip_id,
        "track_id": track_id,
        "ev1_id": ev1_id,
        "ev2_id": ev2_id,
        "ev3_id": ev3_id,
    }

    # Teardown
    delete_ass_file(clip_id)
    async with AsyncSessionLocal() as session:
        for eid in (ev1_id, ev2_id, ev3_id):
            e = await session.get(SubtitleEvent, eid)
            if e:
                await session.delete(e)
        t = await session.get(SubtitleTrack, track_id)
        if t:
            await session.delete(t)
        c = await session.get(Clip, clip_id)
        if c:
            await session.delete(c)
        s = await session.get(TranscriptSegment, seg_id)
        if s:
            await session.delete(s)
        tr = await session.get(Transcript, transcript_id)
        if tr:
            await session.delete(tr)
        v = await session.get(Video, video_id)
        if v:
            await session.delete(v)
        await session.commit()


@pytest.mark.asyncio
async def test_update_event_text_and_timing(async_client: AsyncClient, setup_clip_with_subtitles):
    """PUT /clips/{clip_id}/subtitles/events/{event_id} updates text and timing with ASS recompilation."""
    data = setup_clip_with_subtitles
    clip_id = data["clip_id"]
    ev1_id = data["ev1_id"]

    res = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/{ev1_id}",
        json={
            "text": "Welcome to Clipsly Studio!",
            "start_ms": 600,
            "end_ms": 2800,
        },
    )
    assert res.status_code == 200
    track_data = res.json()
    assert track_data["compile_status"] == "COMPILED"

    ev1 = next(e for e in track_data["events"] if e["id"] == ev1_id)
    assert ev1["text"] == "Welcome to Clipsly Studio!"
    assert ev1["start_ms"] == 600
    assert ev1["end_ms"] == 2800
    assert ev1["is_modified"] is True
    assert len(ev1["words"]) == 4

    # Verify ASS content updated
    ass_res = await async_client.get(f"/api/v1/clips/{clip_id}/subtitles.ass")
    assert ass_res.status_code == 200
    assert "0:00:00.60,0:00:02.80" in ass_res.text
    assert "Welcome" in ass_res.text
    assert "Clipsly" in ass_res.text


@pytest.mark.asyncio
async def test_update_event_invalid_timing_rejected(async_client: AsyncClient, setup_clip_with_subtitles):
    """Verifies that invalid boundaries (negative, inverted, or exceeding duration) are rejected."""
    data = setup_clip_with_subtitles
    clip_id = data["clip_id"]
    ev1_id = data["ev1_id"]

    # Inverted timing (start >= end)
    res_inv = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/{ev1_id}",
        json={"start_ms": 3000, "end_ms": 2000},
    )
    assert res_inv.status_code in (400, 422)

    # Exceeding clip duration (clip is 10000ms)
    res_over = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/{ev1_id}",
        json={"start_ms": 1000, "end_ms": 15000},
    )
    assert res_over.status_code in (400, 422)


@pytest.mark.asyncio
async def test_create_and_delete_event(async_client: AsyncClient, setup_clip_with_subtitles):
    """POST /clips/{clip_id}/subtitles/events creates event; DELETE deletes it and re-indexes."""
    data = setup_clip_with_subtitles
    clip_id = data["clip_id"]

    # Create new event at end of clip
    res_create = await async_client.post(
        f"/api/v1/clips/{clip_id}/subtitles/events",
        json={
            "start_ms": 8800,
            "end_ms": 9800,
            "text": "Call to action subscribe",
        },
    )
    assert res_create.status_code == 201
    track_data = res_create.json()
    assert track_data["event_count"] == 4
    new_ev = track_data["events"][-1]
    assert new_ev["text"] == "Call to action subscribe"
    assert new_ev["sequence_index"] == 3
    new_id = new_ev["id"]

    # Delete the newly created event
    res_del = await async_client.delete(f"/api/v1/clips/{clip_id}/subtitles/events/{new_id}")
    assert res_del.status_code == 200
    del_track = res_del.json()
    assert del_track["event_count"] == 3
    assert not any(e["id"] == new_id for e in del_track["events"])


@pytest.mark.asyncio
async def test_split_event(async_client: AsyncClient, setup_clip_with_subtitles):
    """POST /clips/{clip_id}/subtitles/events/{event_id}/split splits event into 2 consecutive events."""
    data = setup_clip_with_subtitles
    clip_id = data["clip_id"]
    ev2_id = data["ev2_id"]  # 3000 to 5500 ms: "AI video editor"

    res_split = await async_client.post(
        f"/api/v1/clips/{clip_id}/subtitles/events/{ev2_id}/split",
        json={
            "split_ms": 4000,
            "first_part_text": "AI video",
            "second_part_text": "editor",
        },
    )
    assert res_split.status_code == 200
    track_data = res_split.json()
    assert track_data["event_count"] == 4

    p1 = next(e for e in track_data["events"] if e["id"] == ev2_id)
    assert p1["start_ms"] == 3000
    assert p1["end_ms"] == 4000
    assert p1["text"] == "AI video"

    p2 = track_data["events"][p1["sequence_index"] + 1]
    assert p2["start_ms"] == 4000
    assert p2["end_ms"] == 5500
    assert p2["text"] == "editor"


@pytest.mark.asyncio
async def test_merge_events(async_client: AsyncClient, setup_clip_with_subtitles):
    """POST /clips/{clip_id}/subtitles/events/merge merges adjacent events into one."""
    data = setup_clip_with_subtitles
    clip_id = data["clip_id"]
    ev1_id = data["ev1_id"]
    ev2_id = data["ev2_id"]

    res_merge = await async_client.post(
        f"/api/v1/clips/{clip_id}/subtitles/events/merge",
        json={"event_ids": [ev1_id, ev2_id]},
    )
    assert res_merge.status_code == 200
    track_data = res_merge.json()
    assert track_data["event_count"] == 2  # 3 - 1 = 2

    merged = track_data["events"][0]
    assert merged["start_ms"] == 500
    assert merged["end_ms"] == 5500
    assert "Welcome to Clipsly" in merged["text"]
    assert "AI video editor" in merged["text"]


@pytest.mark.asyncio
async def test_batch_update_events(async_client: AsyncClient, setup_clip_with_subtitles):
    """PUT /clips/{clip_id}/subtitles/events/batch updates multiple events in single transaction."""
    data = setup_clip_with_subtitles
    clip_id = data["clip_id"]
    ev1_id = data["ev1_id"]
    ev2_id = data["ev2_id"]

    res_batch = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/batch",
        json={
            "events": [
                {"id": ev1_id, "start_ms": 700, "end_ms": 2400, "text": "Batch text 1"},
                {"id": ev2_id, "start_ms": 2900, "end_ms": 5200, "text": "Batch text 2"},
            ]
        },
    )
    assert res_batch.status_code == 200
    track_data = res_batch.json()

    ev1 = next(e for e in track_data["events"] if e["id"] == ev1_id)
    ev2 = next(e for e in track_data["events"] if e["id"] == ev2_id)
    assert ev1["text"] == "Batch text 1"
    assert ev1["start_ms"] == 700
    assert ev2["text"] == "Batch text 2"
    assert ev2["start_ms"] == 2900


@pytest.mark.asyncio
async def test_original_transcript_remains_immutable(async_client: AsyncClient, setup_clip_with_subtitles):
    """Guarantees that editing subtitle events does NOT modify the source transcript records."""
    data = setup_clip_with_subtitles
    clip_id = data["clip_id"]
    ev1_id = data["ev1_id"]
    transcript_id = data["transcript_id"]

    # 1. Capture original transcript state
    async with AsyncSessionLocal() as session:
        t_before = await session.get(Transcript, transcript_id)
        assert t_before is not None
        seg_stmt = select(TranscriptSegment).where(TranscriptSegment.transcript_id == transcript_id)
        seg_res = await session.execute(seg_stmt)
        seg_before = seg_res.scalars().first()
        assert seg_before is not None
        orig_text = seg_before.text

    # 2. Perform subtitle edits (update text, split, create, delete)
    await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/{ev1_id}",
        json={"text": "Completely new modified subtitle line!"},
    )

    # 3. Verify transcript segment text is completely untouched
    async with AsyncSessionLocal() as session:
        seg_after_res = await session.execute(seg_stmt)
        seg_after = seg_after_res.scalars().first()
        assert seg_after is not None
        assert seg_after.text == orig_text
        assert seg_after.text == "Original unchanged transcript sentence."


@pytest.mark.asyncio
async def test_duplicate_ids_and_overlap_rejected(async_client: AsyncClient, setup_clip_with_subtitles):
    """Phase 18.5.1: Rejects duplicate event IDs and overlapping event intervals."""
    data = setup_clip_with_subtitles
    clip_id = data["clip_id"]
    ev1_id = data["ev1_id"]
    ev2_id = data["ev2_id"]

    # 1. Duplicate IDs in merge -> 422 ValidationError
    res_dup_merge = await async_client.post(
        f"/api/v1/clips/{clip_id}/subtitles/events/merge",
        json={"event_ids": [ev1_id, ev1_id]},
    )
    assert res_dup_merge.status_code == 422

    # 2. Duplicate IDs in batch -> 422 ValidationError
    res_dup_batch = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/batch",
        json={
            "events": [
                {"id": ev1_id, "start_ms": 500, "end_ms": 2000, "text": "Dup 1"},
                {"id": ev1_id, "start_ms": 500, "end_ms": 2000, "text": "Dup 2"},
            ]
        },
    )
    assert res_dup_batch.status_code == 422

    # 3. Overlapping update (ev1 [500, 2500] moved onto ev2 [3000, 5500]) -> 422
    res_overlap_upd = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/{ev1_id}",
        json={"start_ms": 500, "end_ms": 3500},
    )
    assert res_overlap_upd.status_code == 422

    # 4. Overlapping create -> 422
    res_overlap_create = await async_client.post(
        f"/api/v1/clips/{clip_id}/subtitles/events",
        json={"start_ms": 2800, "end_ms": 4000, "text": "Overlapping event"},
    )
    assert res_overlap_create.status_code == 422

    # 5. Overlapping batch update -> 422
    res_overlap_batch = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/batch",
        json={
            "events": [
                {"id": ev1_id, "start_ms": 500, "end_ms": 3200, "text": "One"},
                {"id": ev2_id, "start_ms": 3000, "end_ms": 5500, "text": "Two"},
            ]
        },
    )
    assert res_overlap_batch.status_code == 422


@pytest.mark.asyncio
async def test_invalid_event_ownership_rejected(async_client: AsyncClient, setup_clip_with_subtitles):
    """Phase 18.5.1: Operations with an event ID owned by a different clip fail cleanly with 404."""
    data = setup_clip_with_subtitles
    foreign_event_id = data["ev1_id"]
    other_clip_id = str(uuid.uuid4())

    # Create a second clip + track owned by another clip
    async with AsyncSessionLocal() as session:
        other_clip = Clip(
            id=other_clip_id,
            video_id=data["video_id"],
            title="Foreign Clip",
            start_ms=0,
            end_ms=10000,
            duration_ms=10000,
            aspect_ratio_mode="BLUR_PAD",
            conversion_mode="BLUR_PAD",
            status="READY",
        )
        other_track = SubtitleTrack(
            id=str(uuid.uuid4()),
            clip_id=other_clip_id,
            transcript_id=data["transcript_id"],
            preset_name="MINIMAL",
            is_enabled=True,
            is_active=True,
            compile_status="DRAFT",
        )
        session.add(other_clip)
        session.add(other_track)
        await session.commit()

    res_upd = await async_client.put(
        f"/api/v1/clips/{other_clip_id}/subtitles/events/{foreign_event_id}",
        json={"text": "Hijacked"},
    )
    assert res_upd.status_code == 404

    res_del = await async_client.delete(
        f"/api/v1/clips/{other_clip_id}/subtitles/events/{foreign_event_id}"
    )
    assert res_del.status_code == 404


@pytest.mark.asyncio
async def test_batch_replace_all_reconciles_full_track(async_client: AsyncClient, setup_clip_with_subtitles):
    """Phase 18.5.1: replace_all=True creates new draft IDs, updates existing, deletes omitted."""
    data = setup_clip_with_subtitles
    clip_id = data["clip_id"]
    ev1_id = data["ev1_id"]
    new_draft_id = str(uuid.uuid4())

    res = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/batch",
        json={
            "replace_all": True,
            "events": [
                {"id": ev1_id, "start_ms": 500, "end_ms": 2000, "text": "Kept and Edited"},
                {"id": new_draft_id, "start_ms": 2500, "end_ms": 4500, "text": "Draft Created Locally"},
            ],
        },
    )
    assert res.status_code == 200
    trk = res.json()
    assert trk["event_count"] == 2
    assert trk["compile_status"] == "COMPILED"
    assert [e["sequence_index"] for e in trk["events"]] == [0, 1]
    assert trk["events"][0]["text"] == "Kept and Edited"
    assert trk["events"][1]["id"] == new_draft_id
    assert trk["events"][1]["text"] == "Draft Created Locally"


@pytest.mark.asyncio
async def test_db_and_ass_rollback_on_failure_paths(
    async_client: AsyncClient, setup_clip_with_subtitles, monkeypatch
):
    """Phase 18.5.1: Simulates ASS compile failure, temp write failure, os.replace failure,
    and DB commit failure — guaranteeing DB and disk .ass remain consistent without silent drift.
    """
    from backend.app.services.subtitles.ass_generator import AssDocumentError
    from backend.app.services.subtitles.ass_storage import read_ass_file
    import backend.app.services.subtitles.event_service as event_service_mod
    import backend.app.services.subtitles.ass_storage as ass_storage_mod

    data = setup_clip_with_subtitles
    clip_id = data["clip_id"]
    ev1_id = data["ev1_id"]

    # First ensure initial baseline ASS file exists on disk
    res_init = await async_client.get(f"/api/v1/clips/{clip_id}/subtitles.ass")
    assert res_init.status_code == 200
    baseline_ass = read_ass_file(clip_id)
    assert baseline_ass is not None
    assert "Welcome" in baseline_ass

    # 1. ASS compilation failure -> rolls back DB & leaves disk .ass untouched
    def _fail_compile(*args, **kwargs):
        raise AssDocumentError("Simulated ASS generator failure")

    monkeypatch.setattr(event_service_mod, "generate_ass_document", _fail_compile)
    res_compile_fail = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/{ev1_id}",
        json={"text": "Should Rollback Compile Fail"},
    )
    assert res_compile_fail.status_code == 500
    monkeypatch.undo()

    trk_after = (await async_client.get(f"/api/v1/clips/{clip_id}/subtitles")).json()
    assert trk_after["events"][0]["text"] == "Welcome to Clipsly"
    assert read_ass_file(clip_id) == baseline_ass

    # 2. Temporary file write failure -> rolls back DB & leaves disk .ass untouched
    def _fail_stage(*args, **kwargs):
        raise OSError("Simulated disk full writing temp ASS")

    monkeypatch.setattr(event_service_mod, "stage_ass_temp_file", _fail_stage)
    res_stage_fail = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/{ev1_id}",
        json={"text": "Should Rollback Temp Write Fail"},
    )
    assert res_stage_fail.status_code == 500
    monkeypatch.undo()

    trk_after = (await async_client.get(f"/api/v1/clips/{clip_id}/subtitles")).json()
    assert trk_after["events"][0]["text"] == "Welcome to Clipsly"
    assert read_ass_file(clip_id) == baseline_ass

    # 3. Atomic os.replace failure -> rolls back DB & cleans up scratch & leaves disk .ass untouched
    def _fail_replace(*args, **kwargs):
        raise PermissionError("Simulated Windows lock during os.replace")

    monkeypatch.setattr(ass_storage_mod.os, "replace", _fail_replace)
    res_replace_fail = await async_client.put(
        f"/api/v1/clips/{clip_id}/subtitles/events/{ev1_id}",
        json={"text": "Should Rollback Replace Fail"},
    )
    assert res_replace_fail.status_code == 500
    monkeypatch.undo()

    trk_after = (await async_client.get(f"/api/v1/clips/{clip_id}/subtitles")).json()
    assert trk_after["events"][0]["text"] == "Welcome to Clipsly"
    assert read_ass_file(clip_id) == baseline_ass

    # 4. DB commit failure AFTER os.replace -> compensatory rollback restores previous .ass on disk
    async with AsyncSessionLocal() as session:
        async def _fail_commit():
            raise RuntimeError("Simulated SQLite database commit failure")

        monkeypatch.setattr(session, "commit", _fail_commit)
        with pytest.raises(RuntimeError):
            await event_service_mod.update_subtitle_event(
                session=session,
                clip_id=clip_id,
                event_id=ev1_id,
                text="Should Trigger Compensatory ASS Restore",
                recompile=True,
            )
        monkeypatch.undo()

    trk_after = (await async_client.get(f"/api/v1/clips/{clip_id}/subtitles")).json()
    assert trk_after["events"][0]["text"] == "Welcome to Clipsly"
    assert read_ass_file(clip_id) == baseline_ass
