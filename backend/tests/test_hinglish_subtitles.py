"""Tests for Clipsly V1.2 Hinglish & Multilingual Subtitle Engine."""

import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import uuid
import wave
from unittest.mock import patch

from httpx import AsyncClient
import pytest
from sqlalchemy import delete

from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal
from backend.app.models.audio_asset import AudioAsset
from backend.app.models.clip import Clip
from backend.app.models.export_job import ExportJob
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.models.transcript import Transcript
from backend.app.models.transcript_segment import TranscriptSegment
from backend.app.models.video import Video
from backend.app.services.subtitles.ass_generator import generate_ass_document
from backend.app.services.subtitles.burn_service import (
    build_ffmpeg_burn_in_command,
    select_burn_in_encoder,
    validate_burned_export_output,
)
from backend.app.services.subtitles.font_manager import font_manager
from backend.app.services.subtitles.schemas import NormalizedWord, SubtitleGenerateRequest
from backend.app.services.subtitles.sync_service import create_subtitle_track_for_clip
from backend.app.services.subtitles.transliteration import (
    SUBTITLE_LANGUAGE_AUTO,
    SUBTITLE_LANGUAGE_ENGLISH,
    SUBTITLE_LANGUAGE_HINDI,
    SUBTITLE_LANGUAGE_HINGLISH,
    transform_words_for_subtitle_language,
    transliterate_devanagari_to_hinglish,
)
from backend.app.services.transcription import model_manager, transcribe_audio_pipeline


class _MockWord:
    def __init__(self, word: str, start: float, end: float, probability: float = 0.96):
        self.word = word
        self.start = start
        self.end = end
        self.probability = probability


class _MockSeg:
    def __init__(self, start: float, end: float, text: str, words=None, avg_logprob: float = -0.15):
        self.start = start
        self.end = end
        self.text = text
        self.words = words
        self.avg_logprob = avg_logprob
        self.no_speech_prob = 0.01


class _MockInfo:
    def __init__(self, language: str, language_probability: float, duration: float = 10.0):
        self.language = language
        self.language_probability = language_probability
        self.duration = duration


def _make_wav(path: Path, duration_s: float = 4.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 16000
    n_frames = int(sr * duration_s)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * n_frames)


def _make_clip_mp4(path: Path, duration_s: float = 6.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=black:s=1080x1920:r=30:d={duration_s}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=48000:d={duration_s}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
    )


def test_hinglish_transliteration_examples_and_english_preservation():
    """Verifies exact prompt examples: natural Roman Hindi + preserved English words + G2P schwa rules."""
    # Example 1: Mixed Devanagari + English code-switching
    out1, flag1, _ = transliterate_devanagari_to_hinglish(
        "Guys, आज हम एक interesting project build करने वाले हैं।"
    )
    assert out1 == "Guys, aaj hum ek interesting project build karne wale hain."
    assert flag1 is False

    # Example 2: Pure Devanagari including English loanwords spoken in Hindi
    out2, flag2, _ = transliterate_devanagari_to_hinglish(
        "इस प्रोजेक्ट में हम आर्टिफिशियल इंटेलिजेंस यूज़ करेंगे।"
    )
    assert out2 == "is project mein hum artificial intelligence use karenge."
    assert flag2 is False

    # Example 3: Pure English remains completely untouched
    out3, flag3, _ = transliterate_devanagari_to_hinglish(
        "Today we are going to build an AI application."
    )
    assert out3 == "Today we are going to build an AI application."
    assert flag3 is False

    # Example 4: General Devanagari unseen word uses schwa deletion cleanly
    out4, flag4, _ = transliterate_devanagari_to_hinglish("चमकदार तारा")
    assert out4 == "chamakdaar taara"
    assert flag4 is False


def test_word_timestamps_never_mutated_and_uncertain_scripts_flagged():
    """Word-level start_ms/end_ms stay locked across language transforms, and CJK/Urdu gets flagged without invention."""
    words = [
        NormalizedWord(text="Guys,", start_ms=100, end_ms=420, confidence=0.98),
        NormalizedWord(text="आज", start_ms=430, end_ms=710, confidence=0.95),
        NormalizedWord(text="हम", start_ms=720, end_ms=980, confidence=0.97),
        NormalizedWord(text="करेंगे।", start_ms=1000, end_ms=1520, confidence=0.94),
    ]

    hinglish_line = transform_words_for_subtitle_language(words, SUBTITLE_LANGUAGE_HINGLISH, source_language="hi")
    assert hinglish_line.text == "Guys, aaj hum karenge."
    assert hinglish_line.original_text == "Guys, आज हम करेंगे।"
    assert hinglish_line.needs_review is False
    assert [(w.start_ms, w.end_ms) for w in hinglish_line.words] == [(100, 420), (430, 710), (720, 980), (1000, 1520)]

    hindi_line = transform_words_for_subtitle_language(hinglish_line.words, SUBTITLE_LANGUAGE_HINDI, source_language="hi")
    assert hindi_line.text == "Guys, आज हम करेंगे."
    assert [(w.start_ms, w.end_ms) for w in hindi_line.words] == [(100, 420), (430, 710), (720, 980), (1000, 1520)]

    # Unexpected Chinese / Arabic / replacement characters must NOT be invented over — preserved + flagged
    noisy_words = [
        NormalizedWord(text="आज", start_ms=0, end_ms=500, confidence=0.9),
        NormalizedWord(text="你好", start_ms=520, end_ms=950, confidence=0.3),
        NormalizedWord(text="پروجیکٹ", start_ms=960, end_ms=1400, confidence=0.4),
    ]
    flagged_line = transform_words_for_subtitle_language(noisy_words, SUBTITLE_LANGUAGE_HINGLISH)
    assert flagged_line.needs_review is True
    assert flagged_line.review_reason is not None
    assert "你好" in flagged_line.text
    assert "پروجیکٹ" in flagged_line.text
    assert [(w.start_ms, w.end_ms) for w in flagged_line.words] == [(0, 500), (520, 950), (960, 1400)]


@pytest.mark.asyncio
async def test_transcription_cjk_and_urdu_regression_guard_and_long_chunks(tmp_path):
    """Prevents Chinese/Urdu misdetection on Hindi/Hinglish speech and enforces task='transcribe' + chunk consensus."""
    v_id = str(uuid.uuid4())
    wav_path = settings.AUDIO_DIR / f"{v_id}_test.wav"
    _make_wav(wav_path, duration_s=36.0)

    try:
        async with AsyncSessionLocal() as db:
            db.add(
                Video(
                    id=v_id,
                    filename=f"{v_id}.mp4",
                    original_filename="hinglish_podcast.mp4",
                    file_path=str(tmp_path / f"{v_id}.mp4"),
                    file_size_bytes=100000,
                    duration_seconds=36.0,
                    width=1280,
                    height=720,
                    aspect_ratio="16:9",
                    fps=30.0,
                    video_codec="h264",
                    audio_codec="aac",
                    status="READY",
                )
            )
            db.add(
                AudioAsset(
                    id=str(uuid.uuid4()),
                    video_id=v_id,
                    filename=wav_path.name,
                    file_path=str(wav_path),
                    file_size_bytes=wav_path.stat().st_size,
                    sample_rate=16000,
                    channels=1,
                    format="wav",
                    status="COMPLETED",
                    duration_seconds=36.0,
                )
            )
            await db.commit()

        seen_calls = []
        processed_files: list[str] = []
        chunk_phrases = [
            ("आज", "हम", "AI", "प्रोजेक्ट", "करेंगे।"),
            ("Guys,", "इस", "मॉडल", "टेस्ट", "देखो।"),
            ("Now", "every", "subtitle", "works", "cleanly!"),
        ]

        def _smart_mock_transcribe(audio, **kwargs):
            seen_calls.append(kwargs)
            audio_key = Path(audio).name
            if audio_key not in processed_files:
                processed_files.append(audio_key)
            c_idx = processed_files.index(audio_key)
            lang = kwargs.get("language")

            # Simulate Chunk 0 initially hallucinating Chinese (CJK) before fallback recovers Hindi,
            # Chunk 1 returning Hindi+English, and Chunk 2 code-switching cleanly to English!
            if lang is None:
                if c_idx == 0:
                    return (
                        iter([_MockSeg(0.5, 3.0, "你好世界", [_MockWord("你好世界", 0.5, 3.0)], avg_logprob=-1.8)]),
                        _MockInfo("zh", 0.45, 15.0),
                    )
                w = chunk_phrases[min(c_idx, len(chunk_phrases) - 1)]
                return (
                    iter([
                        _MockSeg(
                            3.0,
                            7.0,
                            " ".join(w),
                            [_MockWord(tok, 3.0 + i * 0.7, 3.6 + i * 0.7) for i, tok in enumerate(w)],
                            avg_logprob=-0.16,
                        )
                    ]),
                    _MockInfo("en" if c_idx == 2 else "hi", 0.92, 15.0),
                )
            if lang == "hi":
                return (
                    iter([
                        _MockSeg(
                            1.0,
                            5.0,
                            "आज हम AI प्रोजेक्ट build करेंगे।",
                            [
                                _MockWord("आज", 1.0, 1.5),
                                _MockWord("हम", 1.55, 2.0),
                                _MockWord("AI", 2.05, 2.5),
                                _MockWord("प्रोजेक्ट", 2.55, 3.3),
                                _MockWord("build", 3.35, 4.0),
                                _MockWord("करेंगे।", 4.05, 5.0),
                            ],
                            avg_logprob=-0.18,
                        )
                    ]),
                    _MockInfo("hi", 0.93, 15.0),
                )
            return iter([_MockSeg(0.5, 2.5, "low english", [_MockWord("low", 0.5, 1.5)], avg_logprob=-1.4)]), _MockInfo("en", 0.4, 15.0)

        fake_model = type("FakeWhisper", (), {"transcribe": staticmethod(_smart_mock_transcribe)})()
        with patch.object(model_manager, "get_or_load_model", return_value=(fake_model, "cpu", "int8")):
            tx = await transcribe_audio_pipeline(
                video_id=v_id,
                language="hinglish",
                chunk_threshold_seconds=15.0,
                chunk_duration_seconds=15.0,
                chunk_overlap_seconds=2.0,
            )

        # Must always transcribe (never translate) across all 3 chunks and recover cleanly from CJK hallucination
        assert all(c["task"] == "transcribe" for c in seen_calls)
        assert len(processed_files) == 3
        assert tx.language == "hi"
        assert "你好" not in tx.full_text
        assert "प्रोजेक्ट" in tx.full_text
        assert "Now every subtitle works cleanly!" in tx.full_text

        # Monotonic global timestamps preserved across all chunks
        async with AsyncSessionLocal() as db:
            from sqlalchemy import select
            segs = (
                await db.execute(
                    select(TranscriptSegment).where(TranscriptSegment.transcript_id == tx.id).order_by(TranscriptSegment.segment_index)
                )
            ).scalars().all()
            assert len(segs) == 3
            prev_word_end = -1
            for s in segs:
                words = json.loads(s.words_json)
                for w in words:
                    assert w["start_ms"] >= prev_word_end
                    assert w["end_ms"] > w["start_ms"]
                    assert w["end_ms"] <= s.end_ms
                prev_word_end = words[-1]["end_ms"]
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(ProcessingJob).where(ProcessingJob.video_id == v_id))
            await db.execute(delete(Transcript).where(Transcript.video_id == v_id))
            await db.execute(delete(Video).where(Video.id == v_id))
            await db.commit()
        wav_path.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_subtitle_language_modes_api_edit_and_devanagari_ffmpeg_burn_in(async_client: AsyncClient, tmp_path):
    """End-to-end API verification: Hinglish default, Hindi Devanagari Nirmala UI burn-in, English flag, manual edit."""
    lang_res = await async_client.get("/api/v1/subtitles/languages")
    assert lang_res.status_code == 200
    assert lang_res.json()["default_language"] == "hinglish"

    v_id = str(uuid.uuid4())
    clip_id = str(uuid.uuid4())
    tx_id = str(uuid.uuid4())
    clip_mp4 = settings.CLIPS_DIR / f"{clip_id}.mp4"
    _make_clip_mp4(clip_mp4, duration_s=5.0)
    burned_exports: list[Path] = []

    try:
        async with AsyncSessionLocal() as db:
            db.add(
                Video(
                    id=v_id,
                    filename=f"{v_id}.mp4",
                    original_filename="hindi_demo.mp4",
                    file_path=str(tmp_path / f"{v_id}.mp4"),
                    file_size_bytes=500000,
                    duration_seconds=20.0,
                    width=1080,
                    height=1920,
                    aspect_ratio="9:16",
                    fps=30.0,
                    video_codec="h264",
                    audio_codec="aac",
                    status="READY",
                )
            )
            db.add(
                Transcript(
                    id=tx_id,
                    video_id=v_id,
                    model_name="base",
                    compute_type="float16",
                    device="cuda",
                    language="hi",
                    language_probability=0.95,
                    full_text="Guys, आज हम प्रोजेक्ट build करेंगे।",
                    word_count=6,
                    segment_count=1,
                    status="COMPLETED",
                    is_active=True,
                )
            )
            db.add(
                TranscriptSegment(
                    id=str(uuid.uuid4()),
                    transcript_id=tx_id,
                    segment_index=0,
                    start_ms=400,
                    end_ms=4200,
                    text="Guys, आज हम प्रोजेक्ट build करेंगे।",
                    words_json=json.dumps([
                        {"word": "Guys,", "start_ms": 400, "end_ms": 900, "prob": 0.99},
                        {"word": "आज", "start_ms": 950, "end_ms": 1400, "prob": 0.98},
                        {"word": "हम", "start_ms": 1450, "end_ms": 1900, "prob": 0.97},
                        {"word": "प्रोजेक्ट", "start_ms": 1950, "end_ms": 2700, "prob": 0.96},
                        {"word": "build", "start_ms": 2750, "end_ms": 3300, "prob": 0.99},
                        {"word": "करेंगे।", "start_ms": 3350, "end_ms": 4200, "prob": 0.95},
                    ], ensure_ascii=False),
                )
            )
            db.add(
                Clip(
                    id=clip_id,
                    video_id=v_id,
                    title="Hinglish Clip",
                    start_ms=0,
                    end_ms=5000,
                    duration_ms=5000,
                    aspect_ratio_mode="BLUR_PAD",
                    conversion_mode="BLUR_PAD",
                    status="COMPLETED",
                    output_path=str(clip_mp4),
                    output_filename=clip_mp4.name,
                    width=1080,
                    height=1920,
                    fps=30.0,
                    video_codec="h264",
                    audio_codec="aac",
                )
            )
            await db.commit()

        # 1. Default generate -> Hinglish (Roman Script) with source transcript untouched
        g_default = await async_client.post(f"/api/v1/clips/{clip_id}/subtitles/generate", json={})
        assert g_default.status_code == 201
        d_track = g_default.json()
        assert d_track["language"] == "hinglish"
        assert d_track["source_language"] == "hi"
        assert "aaj hum project build karenge." in " ".join(e["text"] for e in d_track["events"])
        assert d_track["events"][0]["original_text"] is not None

        # Original Transcript in DB stayed intact
        tx_get = (await async_client.get(f"/api/v1/transcripts/{v_id}")).json()
        assert tx_get["full_text"] == "Guys, आज हम प्रोजेक्ट build करेंगे।"

        # 2. Switch to English explicit mode -> non-inventive translation + review flag where uncertain
        g_eng = await async_client.post(
            f"/api/v1/clips/{clip_id}/subtitles/generate",
            json={"preset_name": "BOLD", "language": "english"},
        )
        assert g_eng.status_code == 201
        assert g_eng.json()["language"] == "english"

        # 3. Switch to Hindi (Devanagari) -> script stays Devanagari, font resolves to Nirmala UI for libass
        g_hi = await async_client.post(
            f"/api/v1/clips/{clip_id}/subtitles/generate",
            json={"language": "hindi"},
        )
        assert g_hi.status_code == 201
        hi_track = g_hi.json()
        assert hi_track["language"] == "hindi"
        assert hi_track["preset_name"] == "BOLD"  # Preserved across language switch!
        joined_hi = " ".join(e["text"] for e in hi_track["events"])
        assert "आज" in joined_hi and "प्रोजेक्ट" in joined_hi

        style_cfg = (await async_client.get(f"/api/v1/clips/{clip_id}/subtitles/style")).json()
        assert "Nirmala" in style_cfg["resolved_font"]

        # Real libass burn-in FFmpeg render check with Devanagari matras + conjuncts + Latin 'Guys'/'build'
        ass_text = (await async_client.get(f"/api/v1/clips/{clip_id}/subtitles.ass")).text
        assert "Style: Default,Nirmala" in ass_text
        style_line = next(ln for ln in ass_text.splitlines() if ln.startswith("Style: Default,"))
        # Field index 13 (Spacing) must be 0/0.0 when Devanagari text is present to avoid libass dotted circles
        assert float(style_line.split(",")[13]) == 0.0
        ass_file = settings.TEMP_DIR / f"{clip_id}_devanagari_check.ass"
        ass_file.write_text(ass_text, encoding="utf-8")
        out_mp4 = tmp_path / "burned_devanagari.mp4"
        burned_exports.append(out_mp4)
        _, enc_args = await select_burn_in_encoder(target_fps=30.0, force_cpu=True)
        cmd = build_ffmpeg_burn_in_command(clip_mp4, ass_file, out_mp4, enc_args, "aac")
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=60.0)
        assert proc.returncode == 0, f"Devanagari burn-in failed: {stderr.decode('utf-8', errors='replace')}"
        probe = await validate_burned_export_output(out_mp4, 5.0, 1080, 1920, expect_audio=True)
        assert probe.valid is True
        ass_file.unlink(missing_ok=True)

        # 4. Manual edit preserves aligned word timestamps & original_text while clearing needs_review
        ev0 = hi_track["events"][0]
        orig_timings = [(w["start_ms"], w["end_ms"]) for w in ev0["words"]]
        replaced_words_text = " ".join(
            [w["text"] if idx != 0 else "Dosto," for idx, w in enumerate(ev0["words"])]
        )
        upd = await async_client.put(
            f"/api/v1/clips/{clip_id}/subtitles/events/{ev0['id']}",
            json={"text": replaced_words_text},
        )
        assert upd.status_code == 200
        upd_ev = next(e for e in upd.json()["events"] if e["id"] == ev0["id"])
        assert upd_ev["text"].startswith("Dosto,")
        assert upd_ev["needs_review"] is False
        assert [(w["start_ms"], w["end_ms"]) for w in upd_ev["words"]] == orig_timings
    finally:
        for p in burned_exports:
            p.unlink(missing_ok=True)
        clip_mp4.unlink(missing_ok=True)
        ass_stored = settings.STORAGE_DIR / "subtitles" / f"{clip_id}.ass"
        ass_stored.unlink(missing_ok=True)
        async with AsyncSessionLocal() as db:
            await db.execute(delete(ExportJob).where(ExportJob.video_id == v_id))
            await db.execute(delete(SubtitleTrack).where(SubtitleTrack.clip_id == clip_id))
            await db.execute(delete(Clip).where(Clip.id == clip_id))
            await db.execute(delete(Transcript).where(Transcript.video_id == v_id))
            await db.execute(delete(Video).where(Video.id == v_id))
            await db.commit()
