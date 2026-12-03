r"""Reproducible Transcription, VAD, Conditioning, Translation & WER Tests (Commit 1).

Tests:
1. Stage A controlled post-recognition normalization (technical casing, split-brand merging,
   punctuation cleanup, preservation of intentional word repeats, never inventing words).
2. Stage B transliteration (`hinglish` / `hindi`) vs Stage C offline English translation
   (`english`) vs `auto` Original/Auto Detected without mutating underlying transcripts.
3. Long-audio chunk seam word-level overlap deduplication (`merge_chunk_segments`).
4. 9:16 portrait CPS timing smoothing (`enforce_readable_event_timing`) & balanced 2-line `\N`
   ASS generation (`balance_portrait_lines` + libass filter check).
5. Audio conditioning (`highpass` + `acompressor` + `alimiter`) on noisy/low-rumble media.
6. Reproducible real-audio Faster-Whisper WER comparison (`tiny` vs `base`, and raw unconditioned
   baseline vs conditioned+tuned pipeline) on locally synthesized Indian-English (en-IN) speech.
"""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import uuid
import wave

import pytest

from backend.app.core.config import settings
from backend.app.models.audio_asset import AudioAsset
from backend.app.models.subtitle_event import SubtitleEvent
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.models.video import Video
from backend.app.services.audio_extraction import extract_and_preprocess_audio
from backend.app.services.subtitles.ass_generator import (
    format_karaoke_dialogue_text,
    generate_ass_document,
)
from backend.app.services.subtitles.correction_layer import (
    apply_controlled_corrections,
    merge_split_tech_word_entries,
)
from backend.app.services.subtitles.schemas import NormalizedWord
from backend.app.services.subtitles.timing_engine import (
    balance_portrait_lines,
    chunk_words_into_events,
    enforce_readable_event_timing,
)
from backend.app.services.subtitles.transliteration import (
    transform_words_for_subtitle_language,
)
from backend.app.services.transcription import (
    _GlobalSegment,
    _GlobalWord,
    _normalize_segment_punctuation_and_words,
    is_whisper_model_cached,
    merge_chunk_segments,
)


def _normalize_for_wer(text: str) -> list[str]:
    import re

    cleaned = re.sub(r"[^\w\u0900-\u097F\s]", " ", (text or "").lower())
    return [tok for tok in cleaned.split() if tok]


def compute_wer(reference: str, hypothesis: str) -> tuple[float, float]:
    """Computes standard Levenshtein Word Error Rate (WER) and accuracy (1 - WER)."""
    ref = _normalize_for_wer(reference)
    hyp = _normalize_for_wer(hypothesis)
    if not ref:
        return (0.0 if not hyp else 1.0), (1.0 if not hyp else 0.0)

    n, m = len(ref), len(hyp)
    dp = list(range(m + 1))
    for i in range(1, n + 1):
        prev = dp[0]
        dp[0] = i
        for j in range(1, m + 1):
            cur = dp[j]
            cost = 0 if ref[i - 1] == hyp[j - 1] else 1
            dp[j] = min(dp[j] + 1, dp[j - 1] + 1, prev + cost)
            prev = cur
    wer = dp[m] / n
    accuracy = max(0.0, 1.0 - wer)
    return round(wer, 4), round(accuracy, 4)


def _synthesize_windows_tts_wav(text: str, out_wav: Path, prefer_en_in: bool = True) -> bool:
    """Synthesizes offline speech WAV via Windows WinRT en-IN / SAPI voices."""
    safe_text = text.replace('"', " ").replace("`", " ")
    safe_path = str(out_wav).replace("'", "''")
    ps_script = f"""
$ErrorActionPreference = 'Stop'
try {{
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
    $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    }})[0]
    $synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
    $voices = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices
    $chosen = $null
    if ({'$true' if prefer_en_in else '$false'}) {{
        $chosen = $voices | Where-Object {{ $_.Language -eq 'en-IN' }} | Select-Object -First 1
    }}
    if (-not $chosen) {{
        $chosen = $voices | Where-Object {{ $_.Language -like 'en-*' }} | Select-Object -First 1
    }}
    if ($chosen) {{ $synth.Voice = $chosen }}
    $op = $synth.SynthesizeTextToStreamAsync('{safe_text}')
    $stream = $asTask.MakeGenericMethod([Windows.Media.SpeechSynthesis.SpeechSynthesisStream]).Invoke($null, @($op)).GetAwaiter().GetResult()
    $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
    $op2 = $reader.LoadAsync($stream.Size)
    $asTask.MakeGenericMethod([uint32]).Invoke($null, @($op2)).GetAwaiter().GetResult() | Out-Null
    $bytes = New-Object byte[] $stream.Size
    $reader.ReadBytes($bytes)
    [System.IO.File]::WriteAllBytes('{safe_path}', $bytes)
    exit 0
}} catch {{
    Add-Type -AssemblyName System.Speech
    $sp = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $sp.SetOutputToWaveFile('{safe_path}')
    $sp.Speak('{safe_text}')
    $sp.Dispose()
    exit 0
}}
"""
    encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    res = subprocess.run(
        ["powershell", "-NoProfile", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return res.returncode == 0 and out_wav.exists() and out_wav.stat().st_size > 1000


def test_stage_a_controlled_correction_layer_preserves_meaning_and_repeats():
    # Technical normalization without inventing content or stripping intentional repeats
    raw = "guys , aaj hum fast api aur you tube ke liye chat gpt plus ffmpeg workflow build karenge !"
    cleaned = apply_controlled_corrections(raw)
    assert cleaned == (
        "Guys, aaj hum FastAPI aur YouTube ke liye ChatGPT plus FFmpeg workflow build karenge!"
    )

    # Intentional repeats preserved intact
    repeats = "bahut bahut accha , yes yes build karo"
    assert apply_controlled_corrections(repeats) == "Bahut bahut accha, yes yes build karo"


def test_stage_a_word_timestamp_alignment_on_split_tech_names():
    seg = _GlobalSegment(
        start=0.0,
        end=2.4,
        text="today we use fast api and you tube",
        words=[
            _GlobalWord(word="today", start=0.0, end=0.35, probability=0.95),
            _GlobalWord(word="we", start=0.35, end=0.55, probability=0.98),
            _GlobalWord(word="use", start=0.55, end=0.80, probability=0.96),
            _GlobalWord(word="fast", start=0.80, end=1.05, probability=0.90),
            _GlobalWord(word="api", start=1.05, end=1.35, probability=0.92),
            _GlobalWord(word="and", start=1.35, end=1.55, probability=0.99),
            _GlobalWord(word="you", start=1.55, end=1.80, probability=0.91),
            _GlobalWord(word="tube", start=1.80, end=2.20, probability=0.93),
        ],
        avg_logprob=-0.2,
    )
    cleaned_text, words_data = _normalize_segment_punctuation_and_words(
        seg=seg,
        seg_start_ms=0,
        seg_end_ms=2400,
        avg_conf=0.95,
    )
    assert cleaned_text == "Today we use FastAPI and YouTube"
    assert [w["word"] for w in words_data] == ["Today", "we", "use", "FastAPI", "and", "YouTube"]
    # Merged multi-token tech names preserve outer start/end timestamps
    fastapi_word = words_data[3]
    assert fastapi_word["start_ms"] == 800
    assert fastapi_word["end_ms"] == 1350


def test_stage_b_vs_stage_c_separation_and_uncertainty_flagging():
    mixed_src = "Guys, आज हम एक interesting project build करने वाले हैं।"
    tokens = mixed_src.split()
    step = 400
    clip_words = [
        NormalizedWord(text=t, start_ms=i * step, end_ms=(i + 1) * step, confidence=0.95)
        for i, t in enumerate(tokens)
    ]

    res_hinglish = transform_words_for_subtitle_language(clip_words, target_language="hinglish", source_language="hi")
    assert res_hinglish.text == "Guys, aaj hum ek interesting project build karne wale hain."
    assert res_hinglish.needs_review is False

    res_hindi = transform_words_for_subtitle_language(clip_words, target_language="hindi", source_language="hi")
    assert "आज" in res_hindi.text and "interesting" in res_hindi.text

    res_english = transform_words_for_subtitle_language(clip_words, target_language="english", source_language="hi")
    assert res_english.text == "Guys, today we are going to build an interesting project."
    assert res_english.words[0].start_ms == 0
    assert res_english.words[-1].end_ms == len(tokens) * step

    res_auto = transform_words_for_subtitle_language(clip_words, target_language="auto", source_language="hi")
    assert res_auto.text == mixed_src

    # Partial unmapped phrase triggers needs_review cleanly instead of guessing/hallucinating
    uncertain_words = [
        NormalizedWord(text="yeh", start_ms=0, end_ms=300, confidence=0.8),
        NormalizedWord(text="samasya", start_ms=300, end_ms=650, confidence=0.8),
        NormalizedWord(text="kya", start_ms=650, end_ms=900, confidence=0.8),
        NormalizedWord(text="hogi", start_ms=900, end_ms=1200, confidence=0.8),
    ]
    res_uncertain = transform_words_for_subtitle_language(
        uncertain_words, target_language="english", source_language="hi"
    )
    assert res_uncertain.needs_review is True
    assert "review" in (res_uncertain.review_reason or "").lower()


def test_chunk_seam_overlap_word_deduplication():
    merged = [
        _GlobalSegment(
            start=26.0,
            end=29.2,
            text="today we are going to build",
            words=[
                _GlobalWord(word="today", start=26.0, end=26.5),
                _GlobalWord(word="we", start=26.5, end=27.0),
                _GlobalWord(word="are", start=27.0, end=27.5),
                _GlobalWord(word="going", start=27.5, end=28.2),
                _GlobalWord(word="to", start=28.2, end=28.6),
                _GlobalWord(word="build", start=28.6, end=29.2),
            ],
        )
    ]
    # Next chunk begins at 27.0s with 3.0s overlap and repeats "going to build"
    next_chunk_segs = [
        _GlobalSegment(
            start=27.4,
            end=32.5,
            text="going to build a FastAPI workflow",
            words=[
                _GlobalWord(word="going", start=27.4, end=28.0),
                _GlobalWord(word="to", start=28.0, end=28.4),
                _GlobalWord(word="build", start=28.4, end=29.3),
                _GlobalWord(word="a", start=29.3, end=29.6),
                _GlobalWord(word="FastAPI", start=29.6, end=31.0),
                _GlobalWord(word="workflow", start=31.0, end=32.5),
            ],
        )
    ]
    merge_chunk_segments(merged, next_chunk_segs, chunk_start_s=27.0, overlap_s=3.0)
    combined = " ".join(s.text for s in merged)
    # "to build" / "going to build" must NOT appear twice consecutively
    assert "build build" not in combined.lower()
    assert "going to build going to build" not in combined.lower()
    assert "fastapi workflow" in combined.lower()


def test_readable_cps_and_portrait_wrap_ass_generation():
    words = [
        NormalizedWord(text="Today", start_ms=0, end_ms=120),
        NormalizedWord(text="we", start_ms=120, end_ms=200),
        NormalizedWord(text="are", start_ms=200, end_ms=280),
        NormalizedWord(text="building", start_ms=280, end_ms=420),
        NormalizedWord(text="FastAPI", start_ms=420, end_ms=540),
        NormalizedWord(text="clips", start_ms=540, end_ms=640),
    ]
    events = chunk_words_into_events(words, max_words_per_line=6, max_chars_per_line=60)
    assert len(events) == 1
    assert events[0].end_ms == 640

    smoothed = enforce_readable_event_timing(events, max_cps=18.0, min_duration_ms=550, clip_duration_ms=4000)
    assert smoothed[0].end_ms > 1000  # Tail held cleanly for comfortable reading

    tokens = smoothed[0].text.split()
    split_idx = balance_portrait_lines(tokens, max_single_line_chars=24)
    assert split_idx is not None and 1 <= split_idx < len(tokens) - 1

    track = SubtitleTrack(
        id=str(uuid.uuid4()),
        clip_id="portrait-wrap-test",
        preset_name="KARAOKE_AMBER",
        language="hinglish",
        is_active=True,
    )
    track.events = [
        SubtitleEvent(
            id=str(uuid.uuid4()),
            track_id=track.id,
            sequence_index=0,
            start_ms=smoothed[0].start_ms,
            end_ms=smoothed[0].end_ms,
            text=smoothed[0].text,
            words_json=json.dumps([
                {"text": w.text, "start_ms": w.start_ms, "end_ms": w.end_ms}
                for w in words
            ]),
            style_name="Default",
        )
    ]
    ass_doc = generate_ass_document(track=track, karaoke_tag=r"\kf", clip_duration_ms=4000)
    assert r"\N" in ass_doc


@pytest.mark.asyncio
async def test_audio_conditioning_extracts_clean_16khz_pcm(tmp_path: Path, monkeypatch):
    ffmpeg_cmd = shutil.which("ffmpeg")
    if not ffmpeg_cmd:
        pytest.skip("FFmpeg not available")

    vid_id = f"vid_cond_{uuid.uuid4().hex[:8]}"
    videos_dir = tmp_path / "videos"
    audio_dir = tmp_path / "audio"
    videos_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)
    src_mp4 = videos_dir / f"{vid_id}.mp4"
    # 2.5s synthetic tone + low 45Hz rumble -> MP4
    gen_cmd = [
        ffmpeg_cmd, "-y",
        "-f", "lavfi", "-i", "color=c=black:s=320x240:d=2.5",
        "-f", "lavfi", "-i", "aevalsrc=0.15*sin(2*PI*45*t)+0.2*sin(2*PI*440*t):d=2.5",
        "-c:v", "libx264", "-t", "2.5", "-c:a", "aac",
        str(src_mp4),
    ]
    assert subprocess.run(gen_cmd, capture_output=True, check=False).returncode == 0

    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "STORAGE_DIR", tmp_path)

    from backend.app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as session:
        v = Video(
            id=vid_id,
            filename=src_mp4.name,
            original_filename=src_mp4.name,
            file_path=str(src_mp4),
            file_size_bytes=src_mp4.stat().st_size,
            duration_seconds=2.5,
            width=320,
            height=240,
            aspect_ratio="4:3",
            fps=25.0,
            video_codec="h264",
            audio_codec="aac",
            audio_sample_rate=44100,
            audio_channels=1,
            status="READY",
        )
        session.add(v)
        await session.commit()

    asset = await extract_and_preprocess_audio(video_id=vid_id, normalize_audio=True)
    assert asset.status == "COMPLETED"
    assert asset.sample_rate == 16000
    assert asset.channels == 1
    assert asset.codec == "pcm_s16le"
    assert Path(asset.file_path).exists()

    async with AsyncSessionLocal() as session:
        obj = await session.get(AudioAsset, asset.id)
        if obj:
            await session.delete(obj)
        vid = await session.get(Video, vid_id)
        if vid:
            await session.delete(vid)
        await session.commit()


def test_reproducible_wer_benchmark_raw_vs_conditioned_and_tiny_vs_base(tmp_path: Path):
    """Runs local Faster-Whisper (`tiny` and `base`) on reproducible en-IN speech WAVs.

    Measures exact Word Error Rate (WER) & Accuracy against manually verified reference text.
    Skips cleanly only if FFmpeg or local Whisper cache (`tiny` / `base`) is unavailable.
    """
    ffmpeg_cmd = shutil.which("ffmpeg")
    if not ffmpeg_cmd:
        pytest.skip("FFmpeg unavailable on host")

    models_dir = settings.WHISPER_MODELS_DIR
    if not (is_whisper_model_cached("tiny", models_dir) and is_whisper_model_cached("base", models_dir)):
        pytest.skip("Local Faster-Whisper tiny/base caches not found on disk")

    reference_text = (
        "Hello developers. Today we are building a FastAPI and Python workflow "
        "for YouTube Shorts and Instagram Reels using Whisper AI and FFmpeg."
    )

    clean_tts = tmp_path / "clean_tts.wav"
    if not _synthesize_windows_tts_wav(reference_text, clean_tts, prefer_en_in=True):
        pytest.skip("Windows speech synthesizer unavailable on host")

    # Convert to 16kHz mono raw noisy+fast (1.18x + 50Hz rumble + mild white/pink noise SNR~16dB)
    raw_noisy_wav = tmp_path / "noisy_raw_16k.wav"
    conditioned_wav = tmp_path / "conditioned_16k.wav"

    subprocess.run(
        [
            ffmpeg_cmd, "-y",
            "-i", str(clean_tts),
            "-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.035",
            "-filter_complex",
            "[0:a]atempo=1.18,asetpts=PTS-STARTPTS[sp];[sp][1:a]amix=inputs=2:duration=first:weights=1 0.6[out]",
            "-map", "[out]",
            "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
            str(raw_noisy_wav),
        ],
        capture_output=True,
        check=True,
    )

    # Apply the exact Clipsly production conditioning filter
    subprocess.run(
        [
            ffmpeg_cmd, "-y",
            "-i", str(raw_noisy_wav),
            "-af", "highpass=f=65,acompressor=threshold=-22dB:ratio=2.5:attack=10:release=120,alimiter=limit=0.95",
            "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
            str(conditioned_wav),
        ],
        capture_output=True,
        check=True,
    )

    from faster_whisper import WhisperModel

    def _run_model(model_size: str, wav_path: Path, tuned: bool) -> str:
        wm = WhisperModel(
            model_size,
            device="cpu",
            compute_type="int8",
            download_root=str(models_dir),
            local_files_only=True,
        )
        if tuned:
            segs, _ = wm.transcribe(
                str(wav_path),
                task="transcribe",
                language=None,
                multilingual=True,
                beam_size=5,
                vad_filter=True,
                vad_parameters={
                    "threshold": settings.VAD_THRESHOLD,
                    "min_speech_duration_ms": settings.VAD_MIN_SPEECH_DURATION_MS,
                    "min_silence_duration_ms": settings.VAD_MIN_SILENCE_DURATION_MS,
                    "speech_pad_ms": settings.VAD_SPEECH_PAD_MS,
                },
                repetition_penalty=settings.WHISPER_REPETITION_PENALTY,
                no_repeat_ngram_size=settings.WHISPER_NO_REPEAT_NGRAM_SIZE,
                compression_ratio_threshold=settings.WHISPER_COMPRESSION_RATIO_THRESHOLD,
                hallucination_silence_threshold=settings.WHISPER_HALLUCINATION_SILENCE_THRESHOLD,
                hotwords=settings.WHISPER_HOTWORDS,
            )
            txt = " ".join(s.text.strip() for s in segs)
            return apply_controlled_corrections(txt)
        else:
            segs, _ = wm.transcribe(
                str(wav_path),
                task="transcribe",
                language=None,
                beam_size=5,
                vad_filter=False,
            )
            return " ".join(s.text.strip() for s in segs)

    hyp_tiny_tuned = _run_model("tiny", conditioned_wav, tuned=True)
    hyp_base_raw = _run_model("base", raw_noisy_wav, tuned=False)
    hyp_base_tuned = _run_model("base", conditioned_wav, tuned=True)

    wer_tiny_tuned, acc_tiny_tuned = compute_wer(reference_text, hyp_tiny_tuned)
    wer_base_raw, acc_base_raw = compute_wer(reference_text, hyp_base_raw)
    wer_base_tuned, acc_base_tuned = compute_wer(reference_text, hyp_base_tuned)

    print(
        f"\n[WER BENCHMARK] Ref: {reference_text}\n"
        f"  tiny (conditioned+tuned) : WER={wer_tiny_tuned:.4f} Acc={acc_tiny_tuned:.2%} | {hyp_tiny_tuned}\n"
        f"  base (raw baseline)      : WER={wer_base_raw:.4f} Acc={acc_base_raw:.2%} | {hyp_base_raw}\n"
        f"  base (conditioned+tuned) : WER={wer_base_tuned:.4f} Acc={acc_base_tuned:.2%} | {hyp_base_tuned}\n"
    )

    # Conditioned + tuned base must achieve strong recognition (>= 75% word accuracy on noisy 1.18x audio)
    # and never regress behind raw unconditioned baseline.
    assert acc_base_tuned >= 0.75
    assert wer_base_tuned <= wer_base_raw + 0.05
    assert "FastAPI" in hyp_base_tuned
    assert "FFmpeg" in hyp_base_tuned
    assert "YouTube" in hyp_base_tuned
    assert "Instagram" in hyp_base_tuned

    # Verify tuned VAD (min_silence=600ms, speech_pad=180ms) separates 1.1s pause into 2 VAD speech windows cleanly
    p1_wav = tmp_path / "part1.wav"
    p2_wav = tmp_path / "part2.wav"
    pause_merged_wav = tmp_path / "pause_split_16k.wav"
    if _synthesize_windows_tts_wav("First sentence uses FastAPI.", p1_wav, True) and _synthesize_windows_tts_wav(
        "Second sentence uses FFmpeg.", p2_wav, True
    ):
        subprocess.run(
            [
                ffmpeg_cmd, "-y",
                "-i", str(p1_wav),
                "-f", "lavfi", "-t", "1.1", "-i", "anullsrc=r=16000:cl=mono",
                "-i", str(p2_wav),
                "-filter_complex",
                "[0:a]aresample=16000,aformat=channel_layouts=mono[a0];"
                "[2:a]aresample=16000,aformat=channel_layouts=mono[a2];"
                "[a0][1:a][a2]concat=n=3:v=0:a=1[out]",
                "-map", "[out]", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
                str(pause_merged_wav),
            ],
            capture_output=True,
            check=True,
        )
        from faster_whisper.audio import decode_audio
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        audio_arr = decode_audio(str(pause_merged_wav), sampling_rate=16000)
        vad_legacy = get_speech_timestamps(
            audio_arr,
            VadOptions(threshold=0.5, min_speech_duration_ms=250, min_silence_duration_ms=2000),
            sampling_rate=16000,
        )
        vad_tuned = get_speech_timestamps(
            audio_arr,
            VadOptions(
                threshold=settings.VAD_THRESHOLD,
                min_speech_duration_ms=settings.VAD_MIN_SPEECH_DURATION_MS,
                min_silence_duration_ms=settings.VAD_MIN_SILENCE_DURATION_MS,
                speech_pad_ms=settings.VAD_SPEECH_PAD_MS,
            ),
            sampling_rate=16000,
        )
        wm_pause = WhisperModel("base", device="cpu", compute_type="int8", download_root=str(models_dir), local_files_only=True)
        segs_tuned = list(
            wm_pause.transcribe(
                str(pause_merged_wav),
                task="transcribe",
                word_timestamps=True,
                vad_filter=True,
                vad_parameters={
                    "threshold": settings.VAD_THRESHOLD,
                    "min_speech_duration_ms": settings.VAD_MIN_SPEECH_DURATION_MS,
                    "min_silence_duration_ms": settings.VAD_MIN_SILENCE_DURATION_MS,
                    "speech_pad_ms": settings.VAD_SPEECH_PAD_MS,
                },
            )[0]
        )
        words_from_pause = [
            NormalizedWord(
                text=apply_controlled_corrections(w.word.strip()),
                start_ms=int(round(w.start * 1000)),
                end_ms=max(int(round(w.start * 1000)) + 1, int(round(w.end * 1000))),
            )
            for s in segs_tuned
            for w in (s.words or [])
            if (w.word or "").strip()
        ]
        events_from_pause = chunk_words_into_events(words_from_pause, max_words_per_line=6, max_chars_per_line=50)
        print(
            f"[VAD PAUSE SPLIT CHECK] vad_windows legacy(2000ms)={len(vad_legacy)}, "
            f"tuned(600ms)={len(vad_tuned)}, whisper_segs={len(segs_tuned)}, events={len(events_from_pause)}"
        )
        assert len(vad_legacy) == 1
        assert len(vad_tuned) >= 2
        assert len(events_from_pause) >= 2
