import asyncio
from dataclasses import dataclass
import gc
import inspect
import json
import logging
import math
import os
from pathlib import Path
import re
import time
import uuid
import wave
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal
from backend.app.core.exceptions import (
    AppException,
    ConflictError,
    InsufficientStorageError,
    InvalidFileFormatError,
    NotFoundError,
)
from backend.app.models.audio_asset import AudioAsset
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.transcript import Transcript
from backend.app.models.transcript_segment import TranscriptSegment
from backend.app.models.video import Video
from backend.app.schemas.transcript import ModelOptionInfo
from backend.app.services.subtitles.correction_layer import (
    apply_controlled_corrections,
    merge_split_tech_word_entries,
    normalize_recognized_token,
)
from backend.app.services.subtitles.timing_engine import interpolate_missing_word_timestamps
from backend.app.services.subtitles.transliteration import (
    contains_arabic_script,
    contains_cjk,
    contains_devanagari,
)
from backend.app.services.system import check_cuda_available, get_hardware_telemetry

logger = logging.getLogger("clipsly.transcription")

def _register_nvidia_dll_directories() -> None:
    """Discovers and registers pip-installed nvidia CUDA/cuBLAS/cuDNN DLL directories on Windows."""
    if os.name != "nt":
        return
    try:
        import sys
        # Check both site-packages from sys.path and venv root
        dirs_to_check = []
        for p in sys.path:
            cand = os.path.join(p, "nvidia")
            if os.path.isdir(cand):
                dirs_to_check.append(cand)
        venv_root = os.path.dirname(os.path.dirname(sys.executable))
        dirs_to_check.append(os.path.join(venv_root, "Lib", "site-packages", "nvidia"))
        
        for nvidia_base in dirs_to_check:
            if os.path.exists(nvidia_base):
                for sub in os.listdir(nvidia_base):
                    bin_dir = os.path.join(nvidia_base, sub, "bin")
                    if os.path.isdir(bin_dir):
                        try:
                            os.add_dll_directory(bin_dir)
                        except Exception:
                            pass
                        if bin_dir not in os.environ.get("PATH", ""):
                            os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
    except Exception as e:
        logger.debug("NVIDIA DLL directory registration notice: %s", e)

_register_nvidia_dll_directories()

# Supported Faster-Whisper model catalog with resource specifications
SUPPORTED_MODELS: Dict[str, Dict[str, Any]] = {
    "tiny": {
        "description": "Ultra-lightweight 39M parameter model. Fast transcription, minimal memory usage.",
        "parameters": "39M",
        "vram_required_mb": 500,
        "approx_download_size_mb": 75,
        "recommended_for": "Low-resource environments, fast testing, speech alignment",
        "devices_supported": ["cuda", "cpu"],
    },
    "base": {
        "description": "Standard 74M parameter model. Balanced speed and accuracy under 4GB VRAM.",
        "parameters": "74M",
        "vram_required_mb": 1000,
        "approx_download_size_mb": 145,
        "recommended_for": "Default offline model on RTX 3050 4GB VRAM",
        "devices_supported": ["cuda", "cpu"],
    },
    "small": {
        "description": "Higher-capacity 244M parameter model. Better Hindi/Hinglish acoustic fidelity when cached.",
        "parameters": "244M",
        "vram_required_mb": 2000,
        "approx_download_size_mb": 480,
        "recommended_for": "Mixed Hindi-English speech, technical podcasts (requires ~480MB local storage)",
        "devices_supported": ["cuda", "cpu"],
    },
}


def is_whisper_model_cached(model_name: str, download_root: Optional[Path] = None) -> bool:
    """Checks whether a CTranslate2 Faster-Whisper model snapshot already exists locally."""
    root = Path(download_root or settings.WHISPER_MODELS_DIR)
    snapshots_dir = root / f"models--Systran--faster-whisper-{model_name}" / "snapshots"
    if not snapshots_dir.is_dir():
        return False
    for snap in snapshots_dir.iterdir():
        model_bin = snap / "model.bin"
        if model_bin.is_file() and model_bin.stat().st_size > 0:
            return True
    return False

# Concurrency locks and active job tracking
_transcription_lock = asyncio.Lock()
_active_transcriptions: Set[str] = set()       # Active video IDs
_active_jobs: Dict[str, str] = {}              # job_id -> video_id
_cancelled_jobs: Set[str] = set()              # Set of job IDs flagged for cancellation


class WhisperModelManager:
    """Singleton model lifecycle manager for Faster-Whisper inference.
    Enforces ADR-002: Exactly one model loaded in VRAM at a time.
    Provides controlled unloading, automatic CPU fallback, and telemetry measurement.
    """

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._loaded_model: Optional[Any] = None
        self._loaded_key: Optional[Tuple[str, str, str]] = None  # (model_name, device, compute_type)
        self._device_used: str = "cpu"
        self._compute_type_used: str = "int8"

    def get_supported_models(self) -> List[ModelOptionInfo]:
        """Returns metadata specifications and offline cache status for all supported models."""
        return [
            ModelOptionInfo(
                model_name=k,
                description=v["description"],
                parameters=v["parameters"],
                vram_required_mb=v["vram_required_mb"],
                approx_download_size_mb=v.get("approx_download_size_mb"),
                is_cached_locally=is_whisper_model_cached(k),
                recommended_for=v["recommended_for"],
                devices_supported=v["devices_supported"],
            )
            for k, v in SUPPORTED_MODELS.items()
        ]

    def resolve_device_and_compute_type(
        self,
        requested_device: Optional[str] = None,
        requested_compute_type: Optional[str] = None,
    ) -> Tuple[str, str]:
        """Resolves target compute device and quantization type based on hardware capabilities."""
        cuda_ok = check_cuda_available() and not settings.FORCE_CPU_TRANSCRIPTION

        if requested_device:
            device = requested_device.lower().strip()
            if device == "cuda" and not cuda_ok:
                logger.warning("CUDA requested but GPU/CUDA unavailable. Falling back to CPU.")
                device = "cpu"
        else:
            device = "cuda" if cuda_ok else "cpu"

        if requested_compute_type:
            compute_type = requested_compute_type.lower().strip()
        else:
            if device == "cuda":
                compute_type = settings.TRANSCRIPTION_COMPUTE_TYPE or "float16"
            else:
                compute_type = "int8"

        return device, compute_type

    async def get_or_load_model(
        self,
        model_name: str = "base",
        requested_device: Optional[str] = None,
        requested_compute_type: Optional[str] = None,
    ) -> Tuple[Any, str, str]:
        """Loads or reuses the Faster-Whisper model instance without blocking the event loop."""
        async with self._lock:
            if model_name not in SUPPORTED_MODELS:
                raise AppException(
                    status_code=400,
                    detail=f"Unsupported model size '{model_name}'. Choose from: {list(SUPPORTED_MODELS.keys())}.",
                    error_code="UNSUPPORTED_WHISPER_MODEL",
                )

            device, compute_type = self.resolve_device_and_compute_type(
                requested_device, requested_compute_type
            )
            model_key = (model_name, device, compute_type)

            # Reuse currently loaded model if specifications match
            if self._loaded_model is not None and self._loaded_key == model_key:
                logger.info("Reusing cached Faster-Whisper model: %s (%s, %s)", model_name, device, compute_type)
                return self._loaded_model, device, compute_type

            # Unload previous model from VRAM/RAM before loading new one
            if self._loaded_model is not None:
                await self._unload_internal()

            # Record initial memory telemetry
            telemetry_before = get_hardware_telemetry()
            logger.info(
                "Loading Faster-Whisper model '%s' (device=%s, compute_type=%s, VRAM used=%sMB)...",
                model_name, device, compute_type, telemetry_before.gpu_vram_used_mb or "N/A"
            )

            load_start = time.time()
            try:
                # Load model in a separate thread so event loop remains responsive
                model = await asyncio.to_thread(
                    self._create_whisper_model,
                    model_name=model_name,
                    device=device,
                    compute_type=compute_type,
                    download_root=str(settings.WHISPER_MODELS_DIR),
                )
                self._loaded_model = model
                self._loaded_key = model_key
                self._device_used = device
                self._compute_type_used = compute_type

                load_duration = time.time() - load_start
                telemetry_after = get_hardware_telemetry()
                logger.info(
                    "Faster-Whisper model '%s' loaded in %.2fs (device=%s, VRAM used=%sMB)",
                    model_name, load_duration, device, telemetry_after.gpu_vram_used_mb or "N/A"
                )
                return self._loaded_model, device, compute_type

            except Exception as e:
                logger.error("Failed to load Whisper model on %s (%s): %s", device, compute_type, e)
                # If CUDA load failed, attempt automatic CPU fallback
                if device == "cuda":
                    logger.warning("Attempting automatic CPU fallback for model '%s'...", model_name)
                    fallback_device = "cpu"
                    fallback_compute = "int8"
                    try:
                        model = await asyncio.to_thread(
                            self._create_whisper_model,
                            model_name=model_name,
                            device=fallback_device,
                            compute_type=fallback_compute,
                            download_root=str(settings.WHISPER_MODELS_DIR),
                        )
                        self._loaded_model = model
                        self._loaded_key = (model_name, fallback_device, fallback_compute)
                        self._device_used = fallback_device
                        self._compute_type_used = fallback_compute
                        logger.info("Faster-Whisper CPU fallback initialized successfully.")
                        return self._loaded_model, fallback_device, fallback_compute
                    except Exception as fallback_err:
                        logger.error("CPU fallback also failed: %s", fallback_err)
                        raise AppException(
                            status_code=500,
                            detail=f"Faster-Whisper model loading failed on both CUDA and CPU: {fallback_err}",
                            error_code="MODEL_INITIALIZATION_FAILED",
                        )
                raise AppException(
                    status_code=500,
                    detail=f"Failed to initialize Faster-Whisper model: {e}",
                    error_code="MODEL_INITIALIZATION_FAILED",
                )

    def _create_whisper_model(
        self,
        model_name: str,
        device: str,
        compute_type: str,
        download_root: str,
    ) -> Any:
        """Instantiates Faster-Whisper WhisperModel (runs in worker thread)."""
        from faster_whisper import WhisperModel

        local_only = is_whisper_model_cached(model_name, Path(download_root))

        return WhisperModel(
            model_size_or_path=model_name,
            device=device,
            compute_type=compute_type,
            download_root=download_root,
            cpu_threads=4,
            num_workers=1,
            local_files_only=local_only,
        )

    async def unload_model(self, force: bool = False) -> bool:
        """Explicitly unloads loaded model and triggers garbage collection to free VRAM.
        
        Guards against unloading while a transcription pipeline is actively running.
        """
        async with _transcription_lock:
            if _active_transcriptions and not force:
                logger.warning(
                    "Cannot unload Faster-Whisper model while %d transcription(s) are actively running.",
                    len(_active_transcriptions)
                )
                return False
        async with self._lock:
            await self._unload_internal()
            return True

    async def _unload_internal(self) -> None:
        """Internal synchronous model unloader."""
        if self._loaded_model is not None:
            logger.info("Unloading cached Faster-Whisper model '%s'...", self._loaded_key[0] if self._loaded_key else "unknown")
            del self._loaded_model
            self._loaded_model = None
            self._loaded_key = None
            gc.collect()


# Global singleton model manager
model_manager = WhisperModelManager()


@dataclass
class _GlobalWord:
    word: str
    start: float
    end: float
    probability: Optional[float] = 1.0


@dataclass
class _GlobalSegment:
    start: float
    end: float
    text: str
    words: Optional[List[_GlobalWord]] = None
    avg_logprob: Optional[float] = 0.0
    no_speech_prob: Optional[float] = 0.0


def plan_audio_chunks(
    total_duration_s: float,
    chunk_duration_s: float,
    overlap_s: float,
) -> List[Tuple[float, float]]:
    """Splits a long duration into overlapping [start_s, end_s] transcription windows."""
    if total_duration_s <= 0.0 or chunk_duration_s <= 0.0:
        return [(0.0, max(0.0, total_duration_s))]
    if total_duration_s <= chunk_duration_s:
        return [(0.0, total_duration_s)]

    clamped_overlap = max(0.0, min(overlap_s, chunk_duration_s * 0.25))
    step = max(1.0, chunk_duration_s - clamped_overlap)
    windows: List[Tuple[float, float]] = []
    start = 0.0
    while start < total_duration_s:
        end = min(total_duration_s, start + chunk_duration_s)
        if windows and (end - start) < max(10.0, clamped_overlap * 2.0):
            prev_s, _ = windows[-1]
            windows[-1] = (prev_s, total_duration_s)
            break
        windows.append((round(start, 3), round(end, 3)))
        if end >= total_duration_s:
            break
        start += step
    return windows


def _extract_wav_chunk_sync(
    src_wav: Path,
    dst_wav: Path,
    start_s: float,
    end_s: float,
) -> float:
    """Streams a PCM WAV slice [start_s, end_s] directly to dst_wav without loading full audio in RAM."""
    with wave.open(str(src_wav), "rb") as reader:
        n_channels = reader.getnchannels()
        sampwidth = reader.getsampwidth()
        framerate = reader.getframerate()
        total_frames = reader.getnframes()

        start_frame = max(0, min(total_frames, int(round(start_s * framerate))))
        end_frame = max(start_frame, min(total_frames, int(round(end_s * framerate))))
        remaining = max(0, end_frame - start_frame)

        reader.setpos(start_frame)
        with wave.open(str(dst_wav), "wb") as writer:
            writer.setnchannels(n_channels)
            writer.setsampwidth(sampwidth)
            writer.setframerate(framerate)
            block_frames = 65536
            frames_written = 0
            while remaining > 0:
                to_read = min(block_frames, remaining)
                data = reader.readframes(to_read)
                if not data:
                    break
                writer.writeframes(data)
                frames_written += to_read
                remaining -= to_read
            return frames_written / float(framerate) if framerate > 0 else 0.0


async def _extract_audio_chunk(
    src_wav: Path,
    dst_wav: Path,
    start_s: float,
    end_s: float,
) -> float:
    """Slices [start_s, end_s] to dst_wav using streaming WAV seek, falling back to FFmpeg if needed."""
    try:
        return await asyncio.to_thread(_extract_wav_chunk_sync, src_wav, dst_wav, start_s, end_s)
    except (wave.Error, EOFError):
        dur_s = max(0.1, end_s - start_s)
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-ss", f"{start_s:.3f}",
            "-t", f"{dur_s:.3f}",
            "-i", str(src_wav),
            "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
            str(dst_wav),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=120.0)
        if proc.returncode != 0:
            raise InvalidFileFormatError(
                f"Failed extracting audio chunk [{start_s:.1f}s-{end_s:.1f}s]: "
                f"{stderr.decode('utf-8', errors='replace').strip()}"
            )
        return dur_s


def _shift_segment_to_global(seg: Any, offset_s: float) -> _GlobalSegment:
    """Shifts a Faster-Whisper segment and its words by offset_s into global timeline seconds."""
    shifted_words: Optional[List[_GlobalWord]] = None
    raw_words = getattr(seg, "words", None)
    if raw_words:
        shifted_words = []
        for w in raw_words:
            w_s = float(getattr(w, "start", 0.0)) + offset_s
            w_e = max(w_s + 0.001, float(getattr(w, "end", w_s)) + offset_s)
            shifted_words.append(
                _GlobalWord(
                    word=str(getattr(w, "word", "")),
                    start=w_s,
                    end=w_e,
                    probability=getattr(w, "probability", 1.0),
                )
            )
    g_start = max(0.0, float(getattr(seg, "start", 0.0)) + offset_s)
    g_end = max(g_start + 0.001, float(getattr(seg, "end", g_start)) + offset_s)
    return _GlobalSegment(
        start=g_start,
        end=g_end,
        text=str(getattr(seg, "text", "") or ""),
        words=shifted_words,
        avg_logprob=getattr(seg, "avg_logprob", 0.0),
        no_speech_prob=getattr(seg, "no_speech_prob", 0.0),
    )


def _token_jaccard(text_a: str, text_b: str) -> float:
    toks_a = set(re.findall(r"\b\w+(?:'\w+)?\b", (text_a or "").lower()))
    toks_b = set(re.findall(r"\b\w+(?:'\w+)?\b", (text_b or "").lower()))
    if not toks_a or not toks_b:
        return 0.0
    return len(toks_a & toks_b) / len(toks_a | toks_b)


def merge_chunk_segments(
    merged: List[_GlobalSegment],
    chunk_segs: List[_GlobalSegment],
    chunk_start_s: float,
    overlap_s: float,
) -> None:
    """Merges chunk_segs (global timeline seconds) into merged while deduplicating seam overlaps."""
    if not chunk_segs:
        return
    if not merged:
        merged.extend(chunk_segs)
        return

    seam_midpoint_s = chunk_start_s + (overlap_s * 0.5)
    for seg in chunk_segs:
        if not seg.text.strip():
            continue
        prev_last = merged[-1]
        seg_mid = (seg.start + seg.end) * 0.5

        # Drop seam duplicate if covered by preceding chunk in overlap window
        if seg.end <= prev_last.end + 0.15:
            continue
        if seg.start < prev_last.end and seg_mid <= seam_midpoint_s:
            if _token_jaccard(seg.text, prev_last.text) >= 0.35 or prev_last.end - seg.start >= 0.5:
                continue

        # Enforce strictly non-overlapping monotonic boundaries across chunk seam
        if seg.start < prev_last.end:
            new_start = prev_last.end
            if seg.words:
                kept_words = [w for w in seg.words if w.end > new_start + 0.01]
                for w in kept_words:
                    if w.start < new_start:
                        w.start = new_start
                if not kept_words:
                    continue
                seg.words = kept_words
                seg.text = "".join(w.word for w in kept_words).strip() or seg.text
                seg.start = kept_words[0].start
            else:
                seg.start = new_start

            if seg.end <= seg.start + 0.02 or not seg.text.strip():
                continue

        # Token-level seam suffix/prefix deduplication near chunk boundary
        if seg.start <= chunk_start_s + overlap_s + 0.35 and (seg.start - prev_last.end) <= 1.5:
            prev_toks = [
                re.sub(r"[^\w\u0900-\u097F]+", "", t.lower())
                for t in (prev_last.text or "").split()
            ]
            prev_toks = [t for t in prev_toks if t]
            if seg.words and len(seg.words) >= 2 and prev_toks:
                cur_toks = [
                    re.sub(r"[^\w\u0900-\u097F]+", "", (w.word or "").strip().lower())
                    for w in seg.words
                ]
                max_k = min(4, len(prev_toks), len(cur_toks) - 1)
                overlap_k = 0
                for k in range(max_k, 0, -1):
                    if prev_toks[-k:] == cur_toks[:k]:
                        overlap_k = k
                        break
                if overlap_k > 0:
                    kept_words = seg.words[overlap_k:]
                    if kept_words:
                        seg.words = kept_words
                        seg.text = " ".join((w.word or "").strip() for w in kept_words if (w.word or "").strip()).strip()
                        seg.start = max(prev_last.end, kept_words[0].start)

        merged.append(seg)


_SUSPECT_MISDETECTED_LANGS: Set[str] = {
    "zh", "yue", "ja", "ko", "th", "vi", "mn", "my", "km", "lo",
    "ur", "ar", "fa", "nn", "sn", "haw",
}


def _resolve_whisper_transcription_params(
    requested_language: Optional[str],
) -> Tuple[Optional[str], Optional[str], bool]:
    """Maps UI/API language selector into (whisper_language, initial_prompt, allow_hinglish_bias).

    Always intended with explicit `task="transcribe"` (never unintended translation).
    """
    raw = (requested_language or "").strip().lower()
    if not raw or raw in {"auto", "auto_detect", "auto-detect"}:
        return None, None, False
    if raw in {"hinglish", "hi-en", "hi_en", "roman_hindi", "roman-hindi", "roman"}:
        return (
            None,
            "Guys, aaj hum ek interesting AI aur Python FastAPI project build karne wale hain. आज हम AI और software workflow के बारे में बात करेंगे।",
            True,
        )
    if raw in {"hindi", "hi", "devanagari"}:
        return (
            "hi",
            "आज हम इस विषय पर बात करेंगे। कृपया सही विराम चिह्न और स्पष्ट शब्दों का प्रयोग करें।",
            True,
        )
    if raw in {"english", "en"}:
        return (
            "en",
            "Today we are going to build a software application cleanly.",
            False,
        )
    return raw, None, False


def _has_script_or_lang_anomaly(
    det_lang: str,
    det_prob: float,
    window_segs: List[_GlobalSegment],
    explicit_lang: Optional[str],
    allow_hinglish_bias: bool,
) -> bool:
    """Detects CJK / Perso-Arabic / unrelated script hallucinations on unforced auto-detect."""
    if explicit_lang is not None or not window_segs:
        return False

    combined_text = " ".join(s.text for s in window_segs if s.text)
    if not combined_text.strip():
        return False

    if contains_cjk(combined_text) or contains_arabic_script(combined_text):
        return True

    lang_low = (det_lang or "").lower()
    if lang_low in _SUSPECT_MISDETECTED_LANGS and (det_prob < 0.85 or allow_hinglish_bias):
        return True
    if lang_low not in {"en", "hi"} and det_prob < 0.60:
        return True
    return False


def _mean_logprob(segs: List[_GlobalSegment]) -> float:
    vals = [float(s.avg_logprob) for s in segs if getattr(s, "avg_logprob", None) is not None]
    return sum(vals) / len(vals) if vals else -99.0


def _normalize_segment_punctuation_and_words(
    seg: _GlobalSegment,
    seg_start_ms: int,
    seg_end_ms: int,
    avg_conf: float,
) -> Tuple[str, List[Dict[str, Any]]]:
    """Normalizes punctuation spacing, technical casing, and strictly monotonic word timings."""
    cleaned_text = apply_controlled_corrections(seg.text or "")
    if not cleaned_text:
        return "", []

    words_data: List[Dict[str, Any]] = []
    text_tokens = cleaned_text.split()

    if seg.words:
        cursor_ms = seg_start_ms
        for w in seg.words:
            w_tok = normalize_recognized_token(w.word or "")
            if not w_tok:
                continue
            raw_s = int(round(w.start * 1000))
            raw_e = int(round(w.end * 1000))
            w_s = max(cursor_ms, min(seg_end_ms - 1, raw_s))
            w_e = max(w_s + 1, min(seg_end_ms, raw_e))
            if w_s < seg_end_ms:
                w_prob = round(float(w.probability), 3) if w.probability is not None else avg_conf
                words_data.append({
                    "word": w_tok,
                    "start_ms": w_s,
                    "end_ms": w_e,
                    "prob": w_prob,
                })
                cursor_ms = w_e

        words_data = merge_split_tech_word_entries(words_data)
        if words_data:
            # Align first word capitalization cleanly to Stage A sentence start
            if text_tokens and words_data[0]["word"].lower() == text_tokens[0].lower():
                words_data[0]["word"] = text_tokens[0]

    # If Whisper dropped all word timestamps or lost words vs segment text, interpolate aligned words
    if not words_data or (len(text_tokens) >= 3 and len(words_data) < max(1, len(text_tokens) // 2)):
        interp = interpolate_missing_word_timestamps(
            segment_text=cleaned_text,
            start_ms=seg_start_ms,
            end_ms=seg_end_ms,
            confidence=avg_conf,
        )
        words_data = [
            {
                "word": iw.text,
                "start_ms": iw.start_ms,
                "end_ms": iw.end_ms,
                "prob": round(float(iw.confidence), 3) if iw.confidence is not None else avg_conf,
            }
            for iw in interp
        ]

    return cleaned_text, words_data


def _build_supported_transcribe_kwargs(
    model: Any,
    base_kwargs: Dict[str, Any],
    optional_kwargs: Dict[str, Any],
) -> Dict[str, Any]:
    """Filters optional Faster-Whisper kwargs against `model.transcribe` signature safely."""
    merged = dict(base_kwargs)
    try:
        sig = inspect.signature(model.transcribe)
        params = sig.parameters
        accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (ValueError, TypeError):
        params = {}
        accepts_var_kw = True

    for key, val in optional_kwargs.items():
        if val is None:
            continue
        if accepts_var_kw or key in params:
            merged[key] = val
    return merged


# ---------------------------------------------------------------------------
# Core Pipeline: transcribe_audio_pipeline
# ---------------------------------------------------------------------------

async def transcribe_audio_pipeline(
    video_id: str,
    job_id: Optional[str] = None,
    model_name: Optional[str] = None,
    device: Optional[str] = None,
    compute_type: Optional[str] = None,
    language: Optional[str] = None,
    vad_filter: Optional[bool] = None,
    word_timestamps: Optional[bool] = None,
    force_retranscribe: bool = False,
    chunk_threshold_seconds: Optional[float] = None,
    chunk_duration_seconds: Optional[float] = None,
    chunk_overlap_seconds: Optional[float] = None,
) -> Transcript:
    """Executes the complete Faster-Whisper speech-to-text pipeline with Silero VAD.

    1. Validates normalized AudioAsset existence and physical file integrity.
    2. Enforces storage directory confinement against path traversal.
    3. Handles duplicate prevention via concurrency locks.
    4. Initializes or updates ProcessingJob state and progress telemetry.
    5. Loads or reuses Faster-Whisper model with cooperative cancellation checks.
    6. Applies Silero VAD options (threshold, min speech/silence duration, padding).
    7. Extracts word-level timestamps and segment probabilities.
    8. Handles silence-only audio honestly (0 segments, empty full text).
    9. Persists Transcript and TranscriptSegment records transactionally.
    10. Marks ProcessingJob COMPLETED and cleans up tracking locks.
    """
    async with _transcription_lock:
        if video_id in _active_transcriptions:
            raise ConflictError(
                f"Transcription is already active or in progress for video '{video_id}'.",
                details={"video_id": video_id},
            )
        _active_transcriptions.add(video_id)
        if job_id:
            _active_jobs[job_id] = video_id

    current_job_id = job_id
    start_time = time.time()

    try:
        # 1. Fetch Video and AudioAsset
        async with AsyncSessionLocal() as session:
            video = await session.get(Video, video_id)
            if not video:
                raise NotFoundError(f"Video with id '{video_id}' was not found.")

            stmt = select(AudioAsset).where(AudioAsset.video_id == video_id)
            res = await session.execute(stmt)
            audio_asset = res.scalar_one_or_none()

            if not audio_asset or audio_asset.status != "COMPLETED":
                raise NotFoundError(
                    f"No completed audio asset found for video '{video_id}'. "
                    "Please extract audio via /api/v1/videos/{video_id}/extract-audio first."
                )

            # Check if active transcript already exists and force_retranscribe is False
            if not force_retranscribe:
                stmt_t = select(Transcript).where(Transcript.video_id == video_id, Transcript.is_active == True)
                res_t = await session.execute(stmt_t)
                existing_transcript = res_t.scalar_one_or_none()
                if existing_transcript:
                    logger.info("Reusing existing active transcript for video %s", video_id)
                    session.expunge(existing_transcript)
                    return existing_transcript

            # Validate physical audio file existence and containment
            audio_path = Path(audio_asset.file_path).resolve()
            if not audio_path.is_relative_to(settings.AUDIO_DIR.resolve()):
                raise AppException(status_code=400, detail="Path traversal security violation on audio asset.")

            if not audio_path.exists():
                raise NotFoundError(f"Physical audio asset file was not found on local disk ({audio_path.name}).")

            # Initialize / update ProcessingJob
            job: Optional[ProcessingJob] = None
            if current_job_id:
                job = await session.get(ProcessingJob, current_job_id)

            if not job:
                job = ProcessingJob(
                    id=str(uuid.uuid4()),
                    video_id=video_id,
                    job_type="TRANSCRIPTION",
                    status="PROCESSING",
                    progress_percent=5.0,
                    current_step="Validating audio asset...",
                    started_at=datetime.now(timezone.utc),
                )
                session.add(job)
                await session.commit()
                await session.refresh(job)
                current_job_id = job.id
            else:
                job.status = "PROCESSING"
                job.progress_percent = 5.0
                job.current_step = "Validating audio asset..."
                job.started_at = datetime.now(timezone.utc)
                await session.commit()
                await session.refresh(job)

        # Check early cancellation
        if current_job_id in _cancelled_jobs:
            logger.info("Job %s was cancelled before model loading.", current_job_id)
            return await _abort_cancelled(current_job_id, video_id)

        # 2. Resolve Model and Parameters
        if model_name and model_name not in SUPPORTED_MODELS:
            raise InvalidFileFormatError(
                f"Unsupported Faster-Whisper model size '{model_name}'. "
                f"Supported options: {list(SUPPORTED_MODELS.keys())}."
            )
        target_model = model_name or settings.TRANSCRIPTION_MODEL

        # Update progress: Model loading
        await _update_job_progress(current_job_id, 15.0, f"Loading Faster-Whisper {target_model} model...")

        # 3. Load or Retrieve Cached Model
        model, actual_device, actual_compute = await model_manager.get_or_load_model(
            model_name=target_model,
            requested_device=device,
            requested_compute_type=compute_type,
        )

        if current_job_id in _cancelled_jobs:
            logger.info("Job %s was cancelled during model loading.", current_job_id)
            return await _abort_cancelled(current_job_id, video_id)

        # 4. Configure Silero VAD Options
        use_vad = vad_filter if vad_filter is not None else settings.VAD_ENABLED
        vad_params = None
        if use_vad:
            vad_params = {
                "threshold": settings.VAD_THRESHOLD,
                "min_speech_duration_ms": settings.VAD_MIN_SPEECH_DURATION_MS,
                "max_speech_duration_s": settings.VAD_MAX_SPEECH_DURATION_S,
                "min_silence_duration_ms": settings.VAD_MIN_SILENCE_DURATION_MS,
                "speech_pad_ms": settings.VAD_SPEECH_PAD_MS,
            }

        use_word_timestamps = word_timestamps if word_timestamps is not None else settings.ENABLE_WORD_TIMESTAMPS
        beam_size = settings.WHISPER_BEAM_SIZE

        # 5. Execute Single-Pass or Streaming Chunked Long-Audio Transcription
        expected_duration = float(audio_asset.duration_seconds or video.duration_seconds or 0.0)
        eff_threshold = (
            float(chunk_threshold_seconds)
            if chunk_threshold_seconds is not None
            else float(settings.LONG_AUDIO_CHUNK_THRESHOLD_SECONDS)
        )
        eff_chunk_dur = (
            float(chunk_duration_seconds)
            if chunk_duration_seconds is not None
            else float(settings.LONG_AUDIO_CHUNK_SECONDS)
        )
        eff_overlap = (
            float(chunk_overlap_seconds)
            if chunk_overlap_seconds is not None
            else float(settings.LONG_AUDIO_CHUNK_OVERLAP_SECONDS)
        )

        raw_segments: List[_GlobalSegment] = []
        raw_req_lang = language if language is not None else settings.DEFAULT_WHISPER_LANGUAGE
        base_whisper_lang, whisper_prompt, allow_hinglish_bias = _resolve_whisper_transcription_params(raw_req_lang)
        detected_language = base_whisper_lang or "en"
        lang_prob = 1.0
        audio_duration = expected_duration
        last_progress_time = time.time()
        last_progress_pct = 20.0

        def _get_next_segment(generator_iter):
            try:
                return next(generator_iter), False
            except StopIteration:
                return None, True

        async def _transcribe_file_window(
            target_wav: Path,
            offset_s: float,
            total_dur_s: float,
            explicit_lang: Optional[str],
        ) -> Tuple[List[_GlobalSegment], str, float, float]:
            nonlocal model, actual_device, actual_compute, last_progress_time, last_progress_pct

            async def _run_inference(forced_lang: Optional[str]) -> Tuple[List[_GlobalSegment], str, float, float]:
                nonlocal last_progress_time, last_progress_pct
                base_kwargs: Dict[str, Any] = {
                    "audio": str(target_wav),
                    "task": "transcribe",
                    "language": forced_lang,
                    "beam_size": beam_size,
                    "word_timestamps": use_word_timestamps,
                    "vad_filter": use_vad,
                    "vad_parameters": vad_params,
                }
                if whisper_prompt:
                    base_kwargs["initial_prompt"] = whisper_prompt

                optional_kwargs: Dict[str, Any] = {
                    "multilingual": forced_lang is None,
                    "repetition_penalty": float(getattr(settings, "WHISPER_REPETITION_PENALTY", 1.12)),
                    "no_repeat_ngram_size": int(getattr(settings, "WHISPER_NO_REPEAT_NGRAM_SIZE", 3)),
                    "compression_ratio_threshold": float(getattr(settings, "WHISPER_COMPRESSION_RATIO_THRESHOLD", 2.2)),
                    "hallucination_silence_threshold": float(getattr(settings, "WHISPER_HALLUCINATION_SILENCE_THRESHOLD", 1.5)),
                    "hotwords": getattr(settings, "WHISPER_HOTWORDS", None) or None,
                    "language_detection_segments": (
                        int(getattr(settings, "WHISPER_LANG_DETECTION_SEGMENTS", 3))
                        if forced_lang is None
                        else None
                    ),
                    "temperature": [0.0, 0.2, 0.4],
                }
                transcribe_kwargs = _build_supported_transcribe_kwargs(model, base_kwargs, optional_kwargs)

                segments_gen, info = await asyncio.to_thread(
                    model.transcribe,
                    **transcribe_kwargs,
                )
                det_lang = getattr(info, "language", None) or forced_lang or "en"
                det_prob = round(float(getattr(info, "language_probability", None) or 1.0), 4)
                chunk_info_dur = float(getattr(info, "duration", None) or 0.0)
                window_segs: List[_GlobalSegment] = []
                seg_iter = iter(segments_gen)
                while True:
                    if current_job_id in _cancelled_jobs:
                        logger.info("Cooperative cancellation triggered for job %s during segment iteration.", current_job_id)
                        await _abort_cancelled(current_job_id, video_id)

                    segment, is_done = await asyncio.to_thread(_get_next_segment, seg_iter)
                    if is_done:
                        break
                    if segment is None:
                        continue

                    g_seg = _shift_segment_to_global(segment, offset_s)
                    window_segs.append(g_seg)

                    if total_dur_s > 0:
                        current_audio_time = min(total_dur_s, g_seg.end)
                        pct = min(90.0, max(20.0, 20.0 + (current_audio_time / total_dur_s) * 70.0))
                        now = time.time()
                        if now - last_progress_time >= 0.5 and pct > last_progress_pct:
                            last_progress_time = now
                            last_progress_pct = pct
                            await _update_job_progress(
                                current_job_id,
                                round(pct, 1),
                                f"Transcribing: {current_audio_time:.0f}s / {total_dur_s:.0f}s ({pct:.0f}%)...",
                            )
                return window_segs, det_lang, det_prob, chunk_info_dur

            async def _run_with_anomaly_guard() -> Tuple[List[_GlobalSegment], str, float, float]:
                window_segs, det_lang, det_prob, chunk_info_dur = await _run_inference(explicit_lang)
                if _has_script_or_lang_anomaly(det_lang, det_prob, window_segs, explicit_lang, allow_hinglish_bias):
                    logger.warning(
                        "Detected anomalous/unrelated transcription language '%s' (prob=%.2f); re-evaluating Hindi/English pass.",
                        det_lang, det_prob,
                    )
                    # Probe Hindi + English cleanly when auto/Hinglish hits suspect misdetected language
                    candidates: List[Tuple[List[_GlobalSegment], str, float, float]] = []
                    probe_langs = ["hi", "en"]
                    for cand_lang in probe_langs:
                        try:
                            cand_res = await _run_inference(cand_lang)
                            cand_txt = " ".join(s.text for s in cand_res[0])
                            if cand_res[0] and not contains_cjk(cand_txt) and not contains_arabic_script(cand_txt):
                                candidates.append(cand_res)
                        except asyncio.CancelledError:
                            raise
                        except Exception as probe_err:
                            logger.debug("Language fallback probe '%s' failed: %s", cand_lang, probe_err)
                    if candidates:
                        best = max(candidates, key=lambda c: _mean_logprob(c[0]))
                        return best[0], best[1], max(best[2], 0.75), best[3] or chunk_info_dur
                return window_segs, det_lang, det_prob, chunk_info_dur

            try:
                return await _run_with_anomaly_guard()
            except asyncio.CancelledError:
                raise
            except Exception as cuda_exc:
                if actual_device == "cuda":
                    logger.warning(
                        "CUDA inference error at offset %.1fs (%s); falling back to CPU int8...",
                        offset_s,
                        cuda_exc,
                    )
                    await model_manager.unload_model(force=True)
                    model, actual_device, actual_compute = await model_manager.get_or_load_model(
                        model_name=target_model,
                        requested_device="cpu",
                        requested_compute_type="int8",
                    )
                    return await _run_with_anomaly_guard()
                raise

        if expected_duration > eff_threshold:
            chunks = plan_audio_chunks(expected_duration, eff_chunk_dur, eff_overlap)
            await _update_job_progress(
                current_job_id,
                20.0,
                f"Transcribing long audio in {len(chunks)} sequential chunks ({target_model}/{actual_device})...",
            )
            logger.info(
                "Long-audio chunked transcription for %s: duration=%.1fs, chunks=%d (chunk=%.0fs, overlap=%.1fs)",
                audio_path.name, expected_duration, len(chunks), eff_chunk_dur, eff_overlap,
            )

            explicit_lang = base_whisper_lang
            lang_votes: Dict[str, float] = {}
            for idx, (chunk_start_s, chunk_end_s) in enumerate(chunks):
                if current_job_id in _cancelled_jobs:
                    await _abort_cancelled(current_job_id, video_id)

                chunk_pct = min(89.0, 20.0 + (idx / max(1, len(chunks))) * 70.0)
                await _update_job_progress(
                    current_job_id,
                    round(chunk_pct, 1),
                    f"Transcribing chunk {idx + 1}/{len(chunks)} ({chunk_start_s:.0f}s-{chunk_end_s:.0f}s)...",
                )

                chunk_wav = (settings.TEMP_DIR / f"temp_tx_chunk_{current_job_id or uuid.uuid4().hex}_{idx}.wav").resolve()
                try:
                    await _extract_audio_chunk(audio_path, chunk_wav, chunk_start_s, chunk_end_s)
                    chunk_segs, chunk_lang, chunk_prob, _ = await _transcribe_file_window(
                        target_wav=chunk_wav,
                        offset_s=chunk_start_s,
                        total_dur_s=expected_duration,
                        explicit_lang=explicit_lang,
                    )
                    if chunk_segs:
                        chunk_txt = " ".join(s.text for s in chunk_segs)
                        if not contains_cjk(chunk_txt) and not contains_arabic_script(chunk_txt):
                            norm_lang = "hi" if chunk_lang == "ur" else chunk_lang
                            lang_votes[norm_lang] = lang_votes.get(norm_lang, 0.0) + max(0.2, chunk_prob)
                            # Keep auto-detect unlocked across code-switched Hinglish chunks so English/Hindi switch naturally;
                            # lock explicit_lang only for monolingual runs after high-confidence consensus
                            if (
                                explicit_lang is None
                                and not allow_hinglish_bias
                                and norm_lang in {"en", "hi"}
                                and chunk_prob >= 0.78
                                and lang_votes[norm_lang] >= 1.5
                            ):
                                explicit_lang = norm_lang
                    merge_chunk_segments(raw_segments, chunk_segs, chunk_start_s, eff_overlap)
                finally:
                    if chunk_wav.exists():
                        try:
                            chunk_wav.unlink()
                        except OSError:
                            pass

            if base_whisper_lang:
                detected_language = base_whisper_lang
            elif lang_votes:
                detected_language = max(lang_votes.items(), key=lambda kv: kv[1])[0]
                if "hi" in lang_votes and "en" in lang_votes:
                    # Preserve 'hi' or 'hi-en'? Keep primary 'hi' so downstream detects Devanagari/mixed context
                    detected_language = "hi" if lang_votes["hi"] >= lang_votes["en"] * 0.5 else "en"
                lang_prob = round(min(1.0, lang_votes[detected_language] / max(1, len(chunks))), 4)
            gc.collect()
        else:
            await _update_job_progress(current_job_id, 20.0, f"Transcribing audio with {target_model} ({actual_device})...")
            raw_segments, detected_language, lang_prob, info_dur = await _transcribe_file_window(
                target_wav=audio_path,
                offset_s=0.0,
                total_dur_s=expected_duration,
                explicit_lang=base_whisper_lang,
            )
            if detected_language == "ur" and any(contains_devanagari(s.text) for s in raw_segments):
                detected_language = "hi"
            if info_dur > 0:
                audio_duration = info_dur

        logger.info(
            "Transcription inference finished for %s: lang=%s (prob=%.2f), duration=%.1fs, segs=%d, vad=%s",
            audio_path.name, detected_language, lang_prob, audio_duration, len(raw_segments), use_vad
        )

        # Check cancellation before persisting
        if current_job_id in _cancelled_jobs:
            return await _abort_cancelled(current_job_id, video_id)

        # 7. Persist Transcript and Segments Transactionally
        await _update_job_progress(current_job_id, 95.0, "Persisting transcript and word alignments...")

        elapsed_time = round(time.time() - start_time, 2)
        transcript_id = str(uuid.uuid4())

        # Construct full plain text and segment entities
        full_text_parts: List[str] = []
        total_word_count = 0
        db_segments: List[TranscriptSegment] = []

        for idx, seg in enumerate(raw_segments):
            start_ms = max(0, int(round(seg.start * 1000)))
            end_ms = max(start_ms + 1, int(round(seg.end * 1000)))
            avg_conf = round(float(math.exp(seg.avg_logprob)), 3) if seg.avg_logprob is not None else 1.0
            avg_conf = max(0.0, min(1.0, avg_conf))
            no_speech = round(float(seg.no_speech_prob), 3) if seg.no_speech_prob is not None else 0.0

            seg_text, words_data = _normalize_segment_punctuation_and_words(
                seg=seg,
                seg_start_ms=start_ms,
                seg_end_ms=end_ms,
                avg_conf=avg_conf,
            )
            if seg_text:
                full_text_parts.append(seg_text)
            total_word_count += len(words_data) if words_data else len(seg_text.split())

            db_segment = TranscriptSegment(
                id=str(uuid.uuid4()),
                transcript_id=transcript_id,
                segment_index=idx,
                start_ms=start_ms,
                end_ms=end_ms,
                text=seg_text,
                words_json=json.dumps(words_data, ensure_ascii=False),
                avg_confidence=avg_conf,
                no_speech_prob=no_speech,
                speaker_id=None,
            )
            db_segments.append(db_segment)

        concatenated_text = " ".join(full_text_parts)

        async with AsyncSessionLocal() as session:
            # Deactivate any previous active transcripts for this video
            stmt_deactivate = (
                update(Transcript)
                .where(Transcript.video_id == video_id, Transcript.is_active == True)
                .values(is_active=False)
            )
            await session.execute(stmt_deactivate)

            # Insert new active transcript
            new_transcript = Transcript(
                id=transcript_id,
                video_id=video_id,
                audio_asset_id=audio_asset.id,
                model_name=target_model,
                compute_type=actual_compute,
                device=actual_device,
                language=detected_language,
                language_probability=lang_prob,
                status="COMPLETED",
                full_text=concatenated_text,
                word_count=total_word_count,
                segment_count=len(db_segments),
                audio_duration_seconds=audio_duration,
                processing_time_seconds=elapsed_time,
                error_message=None,
                is_active=True,
            )
            session.add(new_transcript)

            # Insert all segments
            session.add_all(db_segments)

            # Finalize ProcessingJob
            if current_job_id:
                job_record = await session.get(ProcessingJob, current_job_id)
                if job_record and job_record.status != "CANCELLED":
                    job_record.status = "COMPLETED"
                    job_record.progress_percent = 100.0
                    job_record.current_step = (
                        f"Transcription complete ({len(db_segments)} segments, {total_word_count} words)"
                    )
                    job_record.completed_at = datetime.now(timezone.utc)
                    job_record.error_message = None

            await session.commit()
            await session.refresh(new_transcript)
            session.expunge(new_transcript)

        logger.info(
            "Transcription completed for video %s: transcript_id=%s, %d segments, %d words in %.2fs",
            video_id, transcript_id, len(db_segments), total_word_count, elapsed_time
        )
        return new_transcript

    except Exception as exc:
        logger.error("Transcription pipeline failed for video %s: %s", video_id, exc)
        if current_job_id and current_job_id not in _cancelled_jobs:
            try:
                async with AsyncSessionLocal() as session:
                    failed_job = await session.get(ProcessingJob, current_job_id)
                    if failed_job and failed_job.status != "CANCELLED":
                        failed_job.status = "FAILED"
                        failed_job.error_message = str(exc)
                        failed_job.completed_at = datetime.now(timezone.utc)
                        await session.commit()
            except Exception:
                pass
        raise
    finally:
        async with _transcription_lock:
            _active_transcriptions.discard(video_id)
            if current_job_id:
                _active_jobs.pop(current_job_id, None)
                _cancelled_jobs.discard(current_job_id)


# ---------------------------------------------------------------------------
# Progress & Cancellation Helpers
# ---------------------------------------------------------------------------

async def _update_job_progress(job_id: Optional[str], progress: float, step: str) -> None:
    """Updates progress percent and step string in the processing_jobs table."""
    if not job_id:
        return
    try:
        async with AsyncSessionLocal() as session:
            job = await session.get(ProcessingJob, job_id)
            if job and job.status == "PROCESSING":
                job.progress_percent = progress
                job.current_step = step
                await session.commit()
    except Exception as e:
        logger.debug("Failed to update progress for job %s: %s", job_id, e)


async def _abort_cancelled(job_id: str, video_id: str) -> Any:
    """Handles cooperative cancellation exit, marking job CANCELLED in DB."""
    async with AsyncSessionLocal() as session:
        job = await session.get(ProcessingJob, job_id)
        if job and job.status != "CANCELLED":
            job.status = "CANCELLED"
            job.current_step = "Cancelled by user"
            job.error_message = "Transcription job was cancelled by user."
            job.completed_at = datetime.now(timezone.utc)
            await session.commit()
    raise asyncio.CancelledError(f"Transcription job {job_id} was cancelled by user.")


async def cancel_transcription(job_id: str, db: Optional[AsyncSession] = None) -> bool:
    """Flags an active or queued transcription job for immediate cooperative cancellation."""
    _cancelled_jobs.add(job_id)

    async def _cancel_in_session(s: AsyncSession):
        job = await s.get(ProcessingJob, job_id)
        if not job:
            raise NotFoundError(f"Processing job with id '{job_id}' not found.")

        if job.status in ("COMPLETED", "FAILED", "CANCELLED"):
            raise ConflictError(f"Job '{job_id}' is already in terminal state '{job.status}'.")

        job.status = "CANCELLED"
        job.current_step = "Cancelled by user"
        job.error_message = "Transcription job was cancelled by user."
        job.completed_at = datetime.now(timezone.utc)
        await s.commit()

    if db is not None:
        await _cancel_in_session(db)
    else:
        async with AsyncSessionLocal() as s:
            await _cancel_in_session(s)

    # Discard active video lock
    vid_id = _active_jobs.pop(job_id, None)
    if vid_id:
        async with _transcription_lock:
            _active_transcriptions.discard(vid_id)

    logger.info("Signaled cooperative cancellation for transcription job %s", job_id)
    return True

    logger.info("Transcription job %s marked CANCELLED.", job_id)
    return True
