"""Stage A Post-Recognition Controlled Normalization Layer for Hindi, Hinglish, and English.

Applies strictly non-inventive cleanup after Whisper ASR decoding:
- Normalizes whitespace and punctuation spacing.
- Normalizes unambiguous technical/product casing (AI, API, Python, FastAPI, FFmpeg, Clipsly, etc.).
- Fixes unambiguous multi-token ASR splits for well-known technical names when context matches.
- Enforces sentence-initial capitalization without forcing artificial capitalization onto mid-sentence Hindi tokens.

Strictly forbidden by design:
- Never invents missing speech.
- Never replaces uncertain spoken words with guesses.
- Never drops genuine intentional word repetitions ("bahut bahut", "yes yes").
- Never translates spoken Hindi words into English during the recognition stage.
"""

from __future__ import annotations

import re
from typing import Dict, List, Tuple

_TECH_CANONICAL_CASING: Dict[str, str] = {
    "ai": "AI",
    "api": "API",
    "apis": "APIs",
    "sdk": "SDK",
    "ui": "UI",
    "ux": "UX",
    "cpu": "CPU",
    "gpu": "GPU",
    "vram": "VRAM",
    "ram": "RAM",
    "cuda": "CUDA",
    "nvenc": "NVENC",
    "ffmpeg": "FFmpeg",
    "ffprobe": "FFprobe",
    "libass": "libass",
    "python": "Python",
    "javascript": "JavaScript",
    "typescript": "TypeScript",
    "react": "React",
    "fastapi": "FastAPI",
    "sqlite": "SQLite",
    "sql": "SQL",
    "json": "JSON",
    "html": "HTML",
    "css": "CSS",
    "oauth": "OAuth",
    "http": "HTTP",
    "https": "HTTPS",
    "url": "URL",
    "urls": "URLs",
    "mp4": "MP4",
    "wav": "WAV",
    "youtube": "YouTube",
    "instagram": "Instagram",
    "reels": "Reels",
    "shorts": "Shorts",
    "chatgpt": "ChatGPT",
    "openai": "OpenAI",
    "gemini": "Gemini",
    "whisper": "Whisper",
    "clipsly": "Clipsly",
    "github": "GitHub",
    "git": "Git",
    "vad": "VAD",
    "hinglish": "Hinglish",
}

# Only unambiguous split forms of well-known tools/products
_UNAMBIGUOUS_MULTIWORD_TECH: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"\byou\s+tube\b", re.IGNORECASE), "YouTube"),
    (re.compile(r"\bfast\s+api\b", re.IGNORECASE), "FastAPI"),
    (re.compile(r"\bchat\s+gpt\b", re.IGNORECASE), "ChatGPT"),
    (re.compile(r"\bopen\s+ai\b", re.IGNORECASE), "OpenAI"),
    (re.compile(r"\bf\s*f\s*m\s*p\s*e\s*g\b", re.IGNORECASE), "FFmpeg"),
    (re.compile(r"\ba\.?\s*i\.?\b(?=\s+(?:project|model|app|tool|system|video|clip|code|coding|feature|workflow)\b)", re.IGNORECASE), "AI"),
    (re.compile(r"\ba\.?\s*p\.?\s*i\.?\b(?=\s+(?:key|call|endpoint|server|upload|route|request|token)\b)", re.IGNORECASE), "API"),
    (re.compile(r"\bfaster\s+whisper\b", re.IGNORECASE), "Faster-Whisper"),
]

_SPLIT_PAIR_TO_TECH: Dict[Tuple[str, str], str] = {
    ("you", "tube"): "YouTube",
    ("fast", "api"): "FastAPI",
    ("chat", "gpt"): "ChatGPT",
    ("open", "ai"): "OpenAI",
    ("faster", "whisper"): "Faster-Whisper",
}

_PUNCT_SPACE_BEFORE = re.compile(r"\s+([,.?!:;।॥])")
_SENTENCE_CAP_RE = re.compile(r"(^|[.!?।॥]\s+)([a-z])")


def normalize_recognized_token(token: str) -> str:
    """Normalizes technical casing and punctuation spacing on a single recognized word token."""
    if not token:
        return token
    cleaned = _PUNCT_SPACE_BEFORE.sub(r"\1", token.strip())
    if not cleaned:
        return ""
    m = re.match(r"^([^\w]*)(.*?)([^\w]*)$", cleaned)
    if not m:
        return cleaned
    lead, core, trail = m.group(1), m.group(2), m.group(3)
    if not core:
        return cleaned
    canonical = _TECH_CANONICAL_CASING.get(core.lower())
    if canonical:
        return f"{lead}{canonical}{trail}"
    return f"{lead}{core}{trail}"


def merge_split_tech_word_entries(words_data: List[dict]) -> List[dict]:
    """Merges unambiguously split multi-token tech names while preserving exact outer timestamps."""
    if not words_data:
        return words_data

    merged: List[dict] = []
    i = 0
    while i < len(words_data):
        curr = dict(words_data[i])
        curr_raw = str(curr.get("word") or "")
        if i + 1 < len(words_data):
            nxt = words_data[i + 1]
            nxt_raw = str(nxt.get("word") or "")
            m1 = re.match(r"^([^\w]*)(.*?)([^\w]*)$", curr_raw)
            m2 = re.match(r"^([^\w]*)(.*?)([^\w]*)$", nxt_raw)
            if m1 and m2 and not m1.group(3) and not m2.group(1):
                pair = (m1.group(2).lower(), m2.group(2).lower())
                repl = _SPLIT_PAIR_TO_TECH.get(pair)
                if repl:
                    combined = f"{m1.group(1)}{repl}{m2.group(3)}"
                    curr["word"] = combined
                    curr["end_ms"] = max(int(curr.get("start_ms", 0)) + 1, int(nxt.get("end_ms", curr.get("end_ms", 1))))
                    p1 = float(curr.get("prob", 1.0))
                    p2 = float(nxt.get("prob", 1.0))
                    curr["prob"] = round(min(p1, p2), 3)
                    merged.append(curr)
                    i += 2
                    continue
        curr["word"] = normalize_recognized_token(curr_raw)
        merged.append(curr)
        i += 1
    return merged


def apply_controlled_corrections(text: str) -> str:
    """Applies controlled post-recognition cleanup without inventing speech or removing repeats."""
    if not text or not text.strip():
        return (text or "").strip()

    out = " ".join(text.split())
    for pat, repl in _UNAMBIGUOUS_MULTIWORD_TECH:
        out = pat.sub(repl, out)

    normalized_tokens = [normalize_recognized_token(tok) for tok in out.split()]
    out = " ".join(tok for tok in normalized_tokens if tok)
    out = _PUNCT_SPACE_BEFORE.sub(r"\1", out)
    # Collapse excess duplicate punctuation marks like ',,' -> ',', preserving '...'
    out = re.sub(r"([,;:])\1+", r"\1", out)
    # Capitalize start of transcript or after terminal punctuation cleanly
    out = _SENTENCE_CAP_RE.sub(lambda match: match.group(1) + match.group(2).upper(), out)
    return out.strip()
