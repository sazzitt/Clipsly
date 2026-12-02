"""Comprehensive tests for AI Auto Clips workflow, long-video support (up to 2h),
candidate scoring/deduplication, failure isolation, retry, cancellation, restart recovery,
and clip-relative subtitle alignment.
"""
import asyncio
import json
import math
import struct
import subprocess
import uuid
import wave
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app.api.dependencies import get_database
from backend.app.core import database as db_module
from backend.app.core.config import settings
from backend.app.main import app
from backend.app.models.audio_asset import AudioAsset
from backend.app.models.auto_clip_batch import AutoClipBatch, AutoClipBatchItem
from backend.app.models.base import Base
from backend.app.models.clip import Clip
from backend.app.models.highlight import Highlight
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.subtitle_event import SubtitleEvent
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.models.transcript import Transcript
from backend.app.models.transcript_segment import TranscriptSegment
from backend.app.models.video import Video
from backend.app.services.audio_extraction import extract_and_preprocess_audio
from backend.app.services.clip_generation.validator import validate_clip_output
from backend.app.services.highlight_detection.candidate_generator import generate_candidate_windows
from backend.app.services.highlight_detection.deduplication import deduplicate_candidates
from backend.app.services.highlight_detection.detector import detect_highlights_pipeline
from backend.app.services.highlight_detection.ranking import rank_and_filter_candidates
from backend.app.services.highlight_detection.schemas import DetectionConfig, ScoredCandidate
from backend.app.services.highlight_detection.scoring_engine import score_candidate_window
from backend.app.services.queue import job_queue, reconcile_interrupted_startup_state
from backend.app.services.transcription import (
    model_manager,
    transcribe_audio_pipeline,
)


def _ffmpeg_build_clip(out_path: Path, duration_s: float = 40.0, size: str = "640x360") -> Path:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"testsrc2=duration={duration_s}:size={size}:rate=24",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration_s}",
            "-ac", "2",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-c:a", "aac", "-pix_fmt", "yuv420p",
            str(out_path),
        ],
        check=True,
    )
    return out_path


def _ffprobe_info(media_path: Path) -> dict:
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,codec_name,width,height",
            "-of", "json", str(media_path),
        ],
        text=True,
    )
    return json.loads(out)


def _synth_tts_wav(out_wav: Path, spoken_text: str) -> Path:
    """Synthesizes real 16kHz mono PCM speech WAV using Windows System.Speech when available."""
    raw_tts = out_wav.with_name(f"tts_raw_{out_wav.stem}.wav")
    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.Rate = 0; "
        f"$s.SetOutputToWaveFile('{str(raw_tts)}'); "
        f"$s.Speak('{spoken_text.replace(chr(39), '')}'); "
        "$s.Dispose();"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], check=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(raw_tts),
            "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
            str(out_wav),
        ],
        check=True,
    )
    raw_tts.unlink(missing_ok=True)
    return out_wav


@pytest.fixture
async def isolated_env(tmp_path, monkeypatch):
    """Creates an isolated SQLite DB, AsyncSessionLocal patch, storage root, and FastAPI dependency override."""
    temp_storage = tmp_path / "storage"
    for sub in ("uploads", "audio", "clips", "exports", "subtitles", "temp", "cache"):
        (temp_storage / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "STORAGE_DIR", temp_storage)
    monkeypatch.setattr(settings, "MIN_FREE_DISK_SPACE_GB", 0)

    disp_db = tmp_path / "ai_auto_clips_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{disp_db}", echo=False)

    @event.listens_for(engine.sync_engine, "connect")
    def _pragmas(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    # Patch AsyncSessionLocal across services & modules cleanly
    import backend.app.services.audio_extraction as audio_mod
    import backend.app.services.transcription as tx_mod
    import backend.app.services.highlight_detection.detector as det_mod
    import backend.app.services.clip_generation.generator as gen_mod
    import backend.app.services.queue as queue_mod
    import backend.app.services.auto_clips.orchestrator as orch_mod

    for mod in (db_module, audio_mod, tx_mod, det_mod, gen_mod, queue_mod, orch_mod):
        monkeypatch.setattr(mod, "AsyncSessionLocal", session_factory)

    async def _override_get_db():
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_database] = _override_get_db
    await job_queue.start()
    try:
        yield {
            "tmp_path": tmp_path,
            "storage": temp_storage,
            "session_factory": session_factory,
        }
    finally:
        await job_queue.stop()
        app.dependency_overrides.pop(get_database, None)
        await engine.dispose()


class _FakeWord:
    def __init__(self, word: str, start: float, end: float, probability: float = 0.98):
        self.word = word
        self.start = start
        self.end = end
        self.probability = probability


class _FakeSeg:
    def __init__(self, start: float, end: float, text: str, words=None):
        self.start = start
        self.end = end
        self.text = text
        self.words = words or []
        self.avg_logprob = -0.15
        self.no_speech_prob = 0.02


class _FakeInfo:
    def __init__(self, duration: float, language: str = "en"):
        self.language = language
        self.language_probability = 0.99
        self.duration = duration


class _SegObj:
    def __init__(self, idx: int, start_ms: int, end_ms: int, text: str, words=None):
        self.id = f"seg-{idx}"
        self.segment_index = idx
        self.start_ms = start_ms
        self.end_ms = end_ms
        self.text = text
        self.words_json = json.dumps(words or [])


# ---------------------------------------------------------------------------
# 1. Highlight Detection Quality, Suppression & Ranking Tests
# ---------------------------------------------------------------------------

def test_duplicate_and_overlapping_candidate_suppression_and_ranking():
    """Verifies multi-sentence boundary coherence, near-duplicate text suppression, overlap NMS, and ranking."""
    base_words_a = [
        {"word": "Why", "start_ms": 0, "end_ms": 400},
        {"word": "do", "start_ms": 500, "end_ms": 900},
        {"word": "developers", "start_ms": 1000, "end_ms": 2000},
        {"word": "ignore", "start_ms": 2100, "end_ms": 2900},
        {"word": "memory", "start_ms": 3000, "end_ms": 4000},
        {"word": "orchestration?", "start_ms": 4100, "end_ms": 6000},
    ]
    segments = [
        _SegObj(0, 0, 8000, "Why do developers ignore memory orchestration on laptops?", base_words_a),
        _SegObj(1, 8100, 17000, "Here is the secret to cutting render crashes without buying cloud GPUs!"),
        _SegObj(2, 17200, 26000, "Sequential pipelines guarantee stability every single time."),
        # Overlapping variant right nearby
        _SegObj(3, 26100, 35000, "Always inspect hardware telemetry before queuing jobs."),
        # Non-overlapping exact repeated 2-sentence highlight pitch far later
        _SegObj(4, 120000, 129000, "Here is the secret to cutting render crashes without buying cloud GPUs!"),
        _SegObj(5, 129100, 138000, "Sequential pipelines guarantee stability every single time."),
        # Distinct high-value moment at another timestamp
        _SegObj(6, 220000, 230000, "What happens when cloud APIs fail during a live broadcast?"),
        _SegObj(7, 230100, 240000, "Local sovereignty proves essential because your workstation never goes offline!"),
    ]
    cfg = DetectionConfig(
        target_duration_presets=["15-30"],
        min_duration_seconds=15.0,
        max_duration_seconds=30.0,
        min_score=40.0,
        max_results=10,
        overlap_threshold=0.45,
    )
    windows = generate_candidate_windows(segments, cfg, video_duration_seconds=300.0)
    assert len(windows) >= 2
    for w in windows:
        assert 15000 <= w.duration_ms <= 30000

    scored = [ScoredCandidate(window=w, scores=score_candidate_window(w, cfg)) for w in windows]
    deduped = deduplicate_candidates(scored, overlap_threshold=0.45, text_similarity_threshold=0.72)

    # Confirm no two retained candidates overlap >= 45% or repeat the winning block at 120s
    for i in range(len(deduped)):
        for j in range(i + 1, len(deduped)):
            inter = max(0, min(deduped[i].end_ms, deduped[j].end_ms) - max(deduped[i].start_ms, deduped[j].start_ms))
            min_dur = min(deduped[i].duration_ms, deduped[j].duration_ms)
            assert (inter / min_dur) < 0.45
    near_120 = [c for c in deduped if 115000 <= c.start_ms <= 145000]
    assert len(near_120) == 0

    ranked = rank_and_filter_candidates(deduped, min_score=cfg.min_score, max_results=cfg.max_results)
    assert [r.rank for r in ranked] == list(range(1, len(ranked) + 1))
    assert all(ranked[i].composite_score >= ranked[i + 1].composite_score for i in range(len(ranked) - 1))


@pytest.mark.asyncio
async def test_empty_transcript_returns_zero_candidates_cleanly(isolated_env):
    sf = isolated_env["session_factory"]
    storage = isolated_env["storage"]
    video_id = str(uuid.uuid4())
    vid_file = storage / "uploads" / f"{video_id}.mp4"
    _ffmpeg_build_clip(vid_file, duration_s=8.0)

    async with sf() as db:
        db.add(
            Video(
                id=video_id, filename=vid_file.name, original_filename="silent.mp4",
                file_path=str(vid_file), file_size_bytes=vid_file.stat().st_size,
                duration_seconds=8.0, width=640, height=360, aspect_ratio="16:9",
                fps=24.0, video_codec="h264", audio_codec="aac",
                audio_sample_rate=48000, audio_channels=2, status="READY",
            )
        )
        db.add(
            Transcript(
                id=str(uuid.uuid4()), video_id=video_id, model_name="base",
                compute_type="int8", device="cpu", language="en", language_probability=1.0,
                status="COMPLETED", full_text="", word_count=0, segment_count=0, is_active=True,
            )
        )
        await db.commit()

    res = await detect_highlights_pipeline(video_id=video_id)
    assert res == []


# ---------------------------------------------------------------------------
# 2. Long Video Support (Up to 2 Hours / 7200s): Audio + Chunked Continuity
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_two_hour_video_audio_extraction_and_chunked_transcription_continuity(isolated_env):
    """Generates a genuine 7200s (2-hour) H.264/AAC MP4 via FFmpeg stream_loop, verifies streaming
    audio extraction without loading video into RAM, runs multi-chunk transcription across all 2h seams,
    handles silent chunks, deduplicates boundaries, preserves global timestamps, and rejects >2h cleanly.
    """
    sf = isolated_env["session_factory"]
    storage = isolated_env["storage"]

    # Build a small 20s valid base clip and loop cleanly x360 = 7200s (2.0 hours) in ~2s
    base_clip = storage / "temp" / "base_20s.mp4"
    _ffmpeg_build_clip(base_clip, duration_s=20.0, size="320x240")
    long_video_id = str(uuid.uuid4())
    long_mp4 = storage / "uploads" / f"{long_video_id}.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-stream_loop", "360", "-i", str(base_clip),
            "-t", "7200",
            "-c", "copy", str(long_mp4),
        ],
        check=True,
    )
    base_clip.unlink(missing_ok=True)

    probe = _ffprobe_info(long_mp4)
    real_dur_s = float(probe["format"]["duration"])
    assert 7180.0 <= real_dur_s <= 7200.5

    async with sf() as db:
        db.add(
            Video(
                id=long_video_id, filename=long_mp4.name, original_filename="podcast_2h.mp4",
                file_path=str(long_mp4), file_size_bytes=long_mp4.stat().st_size,
                duration_seconds=real_dur_s, width=320, height=240, aspect_ratio="4:3",
                fps=24.0, video_codec="h264", audio_codec="aac",
                audio_sample_rate=48000, audio_channels=2, status="READY",
            )
        )
        await db.commit()

    # Step A: Streaming 2-hour PCM WAV extraction (zero full-file RAM load)
    asset = await extract_and_preprocess_audio(video_id=long_video_id)
    assert asset.status == "COMPLETED"
    assert 7180.0 <= asset.duration_seconds <= 7200.5
    assert Path(asset.file_path).exists()

    # Step B: Multi-chunk transcription across all ~900s windows with 5s overlap + silent chunk + seam duplicate
    seen_chunks = []

    def _chunk_transcribe(audio, **kwargs):
        chunk_idx = len(seen_chunks)
        with wave.open(str(audio), "rb") as wf:
            chunk_dur = wf.getnframes() / float(wf.getframerate())
        seen_chunks.append((Path(audio).name, round(chunk_dur, 2)))

        # Simulate Chunk 2 being speech-free (silence only)
        if chunk_idx == 2:
            return iter([]), _FakeInfo(duration=chunk_dur)

        segs = [
            # Boundary overlap duplicate near start of chunk >= 1 (0.5s..4.0s within 5s overlap)
            _FakeSeg(
                0.5, 4.0,
                "Overlap recap sentence.",
                [_FakeWord("Overlap", 0.5, 1.5), _FakeWord("recap", 1.6, 2.8), _FakeWord("sentence.", 2.9, 4.0)],
            ),
            # Fresh speech in middle of chunk
            _FakeSeg(
                100.0, 118.0,
                f"Why does chunk {chunk_idx} matter for long videos? Because global alignment stays exact!",
                [
                    _FakeWord("Why", 100.0, 102.0),
                    _FakeWord("does", 102.2, 104.0),
                    _FakeWord("chunk", 104.2, 107.0),
                    _FakeWord("matter?", 107.5, 118.0),
                ],
            ),
            # Trailing speech extending right into the tail seam (chunk_dur - 4.2s .. chunk_dur - 0.5s)
            _FakeSeg(
                max(125.0, chunk_dur - 4.2), max(129.0, chunk_dur - 0.5),
                "Overlap recap sentence.",
                [
                    _FakeWord("Overlap", max(125.0, chunk_dur - 4.2), max(126.0, chunk_dur - 3.0)),
                    _FakeWord("recap", max(126.2, chunk_dur - 2.8), max(127.5, chunk_dur - 1.6)),
                    _FakeWord("sentence.", max(127.7, chunk_dur - 1.4), max(129.0, chunk_dur - 0.5)),
                ],
            ),
        ]
        return iter(segs), _FakeInfo(duration=chunk_dur)

    fake_model = type("M", (), {"transcribe": staticmethod(_chunk_transcribe)})()
    with patch.object(model_manager, "get_or_load_model", return_value=(fake_model, "cpu", "int8")):
        transcript = await transcribe_audio_pipeline(
            video_id=long_video_id,
            model_name="base",
            device="cpu",
            compute_type="int8",
            chunk_threshold_seconds=900.0,
            chunk_duration_seconds=900.0,
            chunk_overlap_seconds=5.0,
        )

    assert len(seen_chunks) >= 8
    assert transcript.status == "COMPLETED"
    # Verify NO temporary chunk WAVs leaked in TEMP_DIR
    assert list(settings.TEMP_DIR.glob("temp_tx_chunk_*.wav")) == []

    async with sf() as db:
        segs = (
            await db.execute(
                select(TranscriptSegment)
                .where(TranscriptSegment.transcript_id == transcript.id)
                .order_by(TranscriptSegment.start_ms.asc())
            )
        ).scalars().all()

    assert len(segs) >= 14
    # Strictly monotonic global timestamps spanning nearly the full 2-hour timeline (> 6000s)
    assert segs[-1].end_ms > 6_000_000
    for i in range(len(segs) - 1):
        assert segs[i].end_ms <= segs[i + 1].start_ms
        # Seam duplicate check: should never have consecutive duplicate "Overlap recap sentence." across a seam
        if segs[i].text.strip() == "Overlap recap sentence." and (segs[i + 1].start_ms - segs[i].end_ms) <= 15_000:
            assert segs[i + 1].text.strip() != "Overlap recap sentence."

    # Also verify video > MAX_VIDEO_DURATION_SECONDS (7200s) is clearly rejected without truncation
    over_id = str(uuid.uuid4())
    over_file = storage / "uploads" / f"{over_id}.mp4"
    over_file.write_bytes(b"0" * 64)
    async with sf() as db:
        db.add(
            Video(
                id=over_id, filename=over_file.name, original_filename="too_long_3h.mp4",
                file_path=str(over_file), file_size_bytes=64,
                duration_seconds=10800.0, width=1280, height=720, aspect_ratio="16:9",
                fps=30.0, video_codec="h264", audio_codec="aac",
                audio_sample_rate=48000, audio_channels=2, status="READY",
            )
        )
        await db.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        resp = await client.post(f"/api/v1/ai-clips/videos/{over_id}/run", json={})
        assert resp.status_code == 400
        assert "120 minutes" in resp.text or "7200" in resp.text


@pytest.mark.asyncio
async def test_real_whisper_chunked_transcription_on_tts_audio(isolated_env):
    """Runs REAL Faster-Whisper (tiny on CPU int8) across 2 chunks of genuine Windows TTS WAV audio
    to confirm real multi-chunk word/segment global timestamp continuity."""
    sf = isolated_env["session_factory"]
    storage = isolated_env["storage"]
    video_id = str(uuid.uuid4())
    wav_path = storage / "audio" / f"{video_id}.wav"
    _synth_tts_wav(
        wav_path,
        "First, why does local video editing keep all private media on your laptop? "
        "Because nothing leaves your disk. "
        "Second, how do sequential pipelines run safely on four gigabytes of video memory? "
        "They isolate audio, speech recognition, and vertical encoding one step at a time."
    )
    with wave.open(str(wav_path), "rb") as wf:
        wav_dur = wf.getnframes() / float(wf.getframerate())
    assert wav_dur >= 6.0

    # Pick chunk_threshold slightly under real wav_dur so real Whisper splits into 2+ chunks
    half_threshold = round(wav_dur * 0.45, 2)
    chunk_dur = round(max(4.0, wav_dur * 0.6), 2)

    async with sf() as db:
        db.add(
            Video(
                id=video_id, filename=f"{video_id}.mp4", original_filename="tts_chunk_test.mp4",
                file_path=str(storage / "uploads" / f"{video_id}.mp4"), file_size_bytes=1024,
                duration_seconds=wav_dur, width=640, height=360, aspect_ratio="16:9",
                fps=24.0, video_codec="h264", audio_codec="aac",
                audio_sample_rate=16000, audio_channels=1, status="READY",
            )
        )
        db.add(
            AudioAsset(
                id=str(uuid.uuid4()), video_id=video_id, filename=wav_path.name,
                file_path=str(wav_path), codec="pcm_s16le", sample_rate=16000, channels=1,
                channel_layout="mono", bit_depth=16, duration_seconds=wav_dur,
                file_size_bytes=wav_path.stat().st_size, status="COMPLETED",
            )
        )
        await db.commit()

    tx = await transcribe_audio_pipeline(
        video_id=video_id,
        model_name="tiny",
        device="cpu",
        compute_type="int8",
        language="en",
        vad_filter=False,
        chunk_threshold_seconds=half_threshold,
        chunk_duration_seconds=chunk_dur,
        chunk_overlap_seconds=1.5,
    )
    assert tx.status == "COMPLETED"
    assert tx.word_count >= 15
    assert list(settings.TEMP_DIR.glob("temp_tx_chunk_*.wav")) == []

    async with sf() as db:
        segs = (
            await db.execute(
                select(TranscriptSegment)
                .where(TranscriptSegment.transcript_id == tx.id)
                .order_by(TranscriptSegment.start_ms.asc())
            )
        ).scalars().all()
    assert len(segs) >= 2
    assert segs[-1].end_ms > int(half_threshold * 1000)
    for i in range(len(segs) - 1):
        assert segs[i].end_ms <= segs[i + 1].start_ms


# ---------------------------------------------------------------------------
# 3. End-to-End Multi-Clip Generation, Subtitles, Failure Isolation,
#    Retry, Regeneration, Cancellation & Restart Recovery
# ---------------------------------------------------------------------------

async def _seed_ready_transcribed_video(sf, storage: Path, duration_s: float = 55.0) -> str:
    video_id = str(uuid.uuid4())
    vid_file = storage / "uploads" / f"{video_id}.mp4"
    _ffmpeg_build_clip(vid_file, duration_s=duration_s, size="640x360")
    wav_file = storage / "audio" / f"{video_id}.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(vid_file), "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", str(wav_file)],
        check=True,
    )
    tx_id = str(uuid.uuid4())
    # Create 3 distinct non-overlapping high-scoring 16s moments separated by gaps
    seg_specs = [
        (500, 17500, "Why is local first AI video editing taking over creators? Because your hardware runs smoothly without fees!"),
        (19500, 36000, "Nobody talks about the secret to zero cloud latency! Sequential queues keep four gigabytes of memory fast and reliable."),
        (38000, 54000, "How do you export vertical reels with karaoke captions? Automatic word timing aligns subtitles permanently with libx264!"),
    ]
    async with sf() as db:
        db.add(
            Video(
                id=video_id, filename=vid_file.name, original_filename="multi_clip_source.mp4",
                file_path=str(vid_file), file_size_bytes=vid_file.stat().st_size,
                duration_seconds=duration_s, width=640, height=360, aspect_ratio="16:9",
                fps=24.0, video_codec="h264", audio_codec="aac",
                audio_sample_rate=48000, audio_channels=2, status="READY",
            )
        )
        db.add(
            AudioAsset(
                id=str(uuid.uuid4()), video_id=video_id, filename=wav_file.name,
                file_path=str(wav_file), codec="pcm_s16le", sample_rate=16000, channels=1,
                channel_layout="mono", bit_depth=16, duration_seconds=duration_s,
                file_size_bytes=wav_file.stat().st_size, status="COMPLETED",
            )
        )
        db.add(
            Transcript(
                id=tx_id, video_id=video_id, model_name="base", compute_type="float16",
                device="cuda", language="en", language_probability=0.99, status="COMPLETED",
                full_text=" ".join(t for _, _, t in seg_specs), word_count=45, segment_count=len(seg_specs),
                audio_duration_seconds=duration_s, is_active=True,
            )
        )
        for idx, (s_ms, e_ms, txt) in enumerate(seg_specs):
            words = txt.split()
            step = (e_ms - s_ms) // max(1, len(words))
            words_json = [
                {
                    "word": w,
                    "start_ms": s_ms + k * step,
                    "end_ms": min(e_ms, s_ms + (k + 1) * step - 20),
                    "prob": 0.96,
                }
                for k, w in enumerate(words)
            ]
            db.add(
                TranscriptSegment(
                    id=str(uuid.uuid4()), transcript_id=tx_id, segment_index=idx,
                    start_ms=s_ms, end_ms=e_ms, text=txt, words_json=json.dumps(words_json),
                    avg_confidence=0.96, no_speech_prob=0.01,
                )
            )
        await db.commit()
    return video_id


async def _poll_batch_until_done(client: AsyncClient, batch_id: str, timeout_s: float = 90.0) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while loop.time() < deadline:
        res = await client.get(f"/api/v1/ai-clips/batches/{batch_id}")
        assert res.status_code == 200
        body = res.json()
        if body["status"] not in ("QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING", "GENERATING"):
            return body
        await asyncio.sleep(0.25)
    raise AssertionError(f"Batch {batch_id} did not finish within {timeout_s}s")


@pytest.mark.asyncio
async def test_ai_auto_clips_multi_clip_generation_subtitles_and_ffprobe_validation(isolated_env):
    """Tests 1-click multi-clip generation + real FFmpeg 1080x1920 outputs + global-to-clip subtitles + regenerate."""
    sf = isolated_env["session_factory"]
    storage = isolated_env["storage"]
    video_id = await _seed_ready_transcribed_video(sf, storage, duration_s=55.0)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        start_resp = await client.post(
            f"/api/v1/ai-clips/videos/{video_id}/run",
            json={
                "desired_clip_count": 2,
                "clip_duration_preset": "15-30",
                "min_highlight_score": 40.0,
                "conversion_mode": "BLUR_PAD",
                "subtitle_enabled": True,
                "subtitle_preset": "BOLD",
                "auto_generate_clips": True,
                "force_cpu": True,
            },
        )
        assert start_resp.status_code == 202
        batch_id = start_resp.json()["id"]

        done = await _poll_batch_until_done(client, batch_id, timeout_s=90.0)
        assert done["status"] == "COMPLETED"
        assert done["completed_clips_count"] == 2
        assert done["failed_clips_count"] == 0
        assert done["progress_percent"] == 100.0

        completed_items = [i for i in done["items"] if i["status"] == "COMPLETED"]
        assert len(completed_items) == 2

        for item in completed_items:
            clip_id = item["clip_id"]
            assert clip_id
            assert item["subtitle_status"] == "GENERATED"
            clip_mp4 = storage / "clips" / f"{clip_id}.mp4"
            assert clip_mp4.exists()

            # Real FFprobe validation
            probe = await validate_clip_output(
                file_path=clip_mp4,
                expected_duration_seconds=item["duration_ms"] / 1000.0,
                expected_width=1080,
                expected_height=1920,
                source_has_audio=True,
            )
            assert probe.valid
            assert probe.width == 1080
            assert probe.height == 1920

            # Verify clip-relative subtitle timestamps align within [0, duration_ms]
            sub_res = await client.get(f"/api/v1/clips/{clip_id}/subtitles")
            assert sub_res.status_code == 200
            track = sub_res.json()
            assert track["preset_name"] == "BOLD"
            assert track["compile_status"] == "COMPILED"
            assert track["event_count"] > 0
            clip_dur = item["duration_ms"]
            for ev in track["events"]:
                assert 0 <= ev["start_ms"] < ev["end_ms"] <= clip_dur + 50
            assert (storage / "subtitles" / f"{clip_id}.ass").exists()

        # Test regenerating single candidate with updated conversion mode (CROP_CENTER)
        target_item = completed_items[0]
        regen_resp = await client.post(
            f"/api/v1/ai-clips/batches/{batch_id}/items/{target_item['id']}/regenerate",
            json={"conversion_mode": "CROP_CENTER", "force_cpu": True},
        )
        assert regen_resp.status_code == 202
        regen_done = await _poll_batch_until_done(client, batch_id, timeout_s=60.0)
        assert regen_done["status"] == "COMPLETED"
        updated_target = next(i for i in regen_done["items"] if i["id"] == target_item["id"])
        assert updated_target["conversion_mode"] == "CROP_CENTER"
        assert updated_target["clip"]["conversion_mode"] == "CROP_CENTER"


@pytest.mark.asyncio
async def test_failure_isolation_and_retry_without_duplicating_completed_clips(isolated_env, monkeypatch):
    """If candidate #2 fails during FFmpeg generation, candidate #1/#3 succeed (PARTIAL_COMPLETED),
    and /retry only generates candidate #2 without touching or duplicating #1/#3."""
    sf = isolated_env["session_factory"]
    storage = isolated_env["storage"]
    video_id = await _seed_ready_transcribed_video(sf, storage, duration_s=55.0)

    import backend.app.services.auto_clips.orchestrator as orch_mod
    real_exec = orch_mod.execute_clip_generation
    generated_clip_calls = []

    async def _flaky_exec(*, job_id, clip_id, req_dict, force_cpu=False, timeout_seconds=300.0):
        generated_clip_calls.append(clip_id)
        if len(generated_clip_calls) == 2:
            async with sf() as db:
                c = await db.get(Clip, clip_id)
                j = await db.get(ProcessingJob, job_id)
                if c:
                    c.status = "FAILED"
                    c.error_message = "Simulated FFmpeg failure on candidate #2"
                if j:
                    j.status = "FAILED"
                    j.error_message = "Simulated FFmpeg failure on candidate #2"
                await db.commit()
            return
        await real_exec(job_id=job_id, clip_id=clip_id, req_dict=req_dict, force_cpu=force_cpu, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(orch_mod, "execute_clip_generation", _flaky_exec)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # Step 1: Detect candidates first (CANDIDATES_READY) and verify selection toggle
        prep = await client.post(
            f"/api/v1/ai-clips/videos/{video_id}/run",
            json={
                "desired_clip_count": 3,
                "clip_duration_preset": "15-30",
                "min_highlight_score": 40.0,
                "auto_generate_clips": False,
                "force_cpu": True,
            },
        )
        assert prep.status_code == 202
        batch_id = prep.json()["id"]
        ready = await _poll_batch_until_done(client, batch_id)
        assert ready["status"] == "CANDIDATES_READY"
        assert len(ready["items"]) == 3

        gen = await client.post(f"/api/v1/ai-clips/batches/{batch_id}/generate", json={"force_cpu": True})
        assert gen.status_code == 202
        partial = await _poll_batch_until_done(client, batch_id, timeout_s=90.0)
        assert partial["status"] == "PARTIAL_COMPLETED"
        assert partial["completed_clips_count"] == 2
        assert partial["failed_clips_count"] == 1

        # Record completed clip IDs before retry
        item_before = {i["id"]: i for i in partial["items"]}
        failed_item = next(i for i in partial["items"] if i["status"] == "FAILED")
        completed_clip_ids = {i["clip_id"] for i in partial["items"] if i["status"] == "COMPLETED"}
        calls_before_retry = len(generated_clip_calls)
        assert calls_before_retry == 3

        # Retry incomplete clips only
        retry = await client.post(f"/api/v1/ai-clips/batches/{batch_id}/retry", json={"force_cpu": True})
        assert retry.status_code == 202
        retried = await _poll_batch_until_done(client, batch_id, timeout_s=60.0)
        assert retried["status"] == "COMPLETED"
        assert retried["completed_clips_count"] == 3
        assert retried["failed_clips_count"] == 0

        # Ensure ONLY the 1 failed item ran on retry (1 extra call, not 3) and completed clip IDs preserved
        assert len(generated_clip_calls) == calls_before_retry + 1
        after_completed_ids = {i["clip_id"] for i in retried["items"] if i["status"] == "COMPLETED"}
        assert completed_clip_ids.issubset(after_completed_ids)
        assert next(i for i in retried["items"] if i["id"] == failed_item["id"])["status"] == "COMPLETED"


@pytest.mark.asyncio
async def test_batch_cancellation_and_restart_recovery_preserve_completed_clips(isolated_env, monkeypatch):
    """Tests both mid-batch cancellation preserving completed clips and startup restart recovery."""
    sf = isolated_env["session_factory"]
    storage = isolated_env["storage"]
    video_id = await _seed_ready_transcribed_video(sf, storage, duration_s=55.0)

    import backend.app.services.auto_clips.orchestrator as orch_mod
    real_exec = orch_mod.execute_clip_generation
    cancel_trigger_client_holder = {}
    call_num = 0

    async def _cancel_on_second(*, job_id, clip_id, req_dict, force_cpu=False, timeout_seconds=300.0):
        nonlocal call_num
        call_num += 1
        if call_num == 2:
            # Simulate user clicking Cancel mid-batch
            await orch_mod.cancel_auto_clip_batch(cancel_trigger_client_holder["batch_id"])
            return
        await real_exec(job_id=job_id, clip_id=clip_id, req_dict=req_dict, force_cpu=force_cpu, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(orch_mod, "execute_clip_generation", _cancel_on_second)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        start = await client.post(
            f"/api/v1/ai-clips/videos/{video_id}/run",
            json={
                "desired_clip_count": 3,
                "clip_duration_preset": "15-30",
                "min_highlight_score": 40.0,
                "force_cpu": True,
            },
        )
        assert start.status_code == 202
        batch_id = start.json()["id"]
        cancel_trigger_client_holder["batch_id"] = batch_id

        done = await _poll_batch_until_done(client, batch_id, timeout_s=60.0)
        assert done["status"] == "CANCELLED"
        assert done["completed_clips_count"] == 1
        first_completed = next(i for i in done["items"] if i["status"] == "COMPLETED")
        assert (storage / "clips" / f"{first_completed['clip_id']}.mp4").exists()

    # Now verify restart recovery on a simulated mid-flight GENERATING batch
    async with sf() as db:
        restarted_batch_id = str(uuid.uuid4())
        restarted_job_id = str(uuid.uuid4())
        db.add(
            ProcessingJob(
                id=restarted_job_id, video_id=video_id, job_type="AUTO_CLIP_BATCH",
                status="PROCESSING", progress_percent=70.0, current_step="Generating clip 2/3",
            )
        )
        await db.flush()
        db.add(
            AutoClipBatch(
                id=restarted_batch_id, video_id=video_id, processing_job_id=restarted_job_id,
                status="GENERATING", current_stage="Generating clip 2/3", progress_percent=70.0,
                desired_clip_count=2, completed_clips_count=1, selected_count=2,
            )
        )
        await db.flush()
        db.add(
            AutoClipBatchItem(
                id=str(uuid.uuid4()), batch_id=restarted_batch_id, clip_id=first_completed["clip_id"],
                rank=1, is_selected=True, status="COMPLETED", subtitle_status="GENERATED",
            )
        )
        db.add(
            AutoClipBatchItem(
                id=str(uuid.uuid4()), batch_id=restarted_batch_id,
                rank=2, is_selected=True, status="GENERATING", subtitle_status="PENDING",
            )
        )
        await db.commit()

        summary = await reconcile_interrupted_startup_state(db)
        assert summary["interrupted_batches"] >= 1
        assert summary["recovered_batch_items"] >= 1

        rec_batch = await db.get(AutoClipBatch, restarted_batch_id)
        assert rec_batch.status == "INTERRUPTED"
        rec_items = (
            await db.execute(select(AutoClipBatchItem).where(AutoClipBatchItem.batch_id == restarted_batch_id))
        ).scalars().all()
        by_rank = {i.rank: i for i in rec_items}
        assert by_rank[1].status == "COMPLETED"
        assert by_rank[2].status == "FAILED"
        assert (storage / "clips" / f"{first_completed['clip_id']}.mp4").exists()
