"""Stage C Translation Layer: Structured Offline Hindi & Hinglish -> English Translation.

Executed ONLY when the user explicitly selects 'english' (English Translation) subtitle mode.
Never modifies or overwrites persisted original Transcript / TranscriptSegment truth or word timings.

Design principles:
- Converts Devanagari Hindi into clean intermediate Roman Hindi first so mixed Hinglish & Hindi share one clause pipeline.
- Reorders Hindi Subject-Object-Verb clauses and postpositional phrases into natural English SVO syntax.
- Preserves English technical words, product names, and numbers untouched.
- Never invents missing facts; flags genuinely unmapped non-English tokens with `needs_review=True`.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Dict, List, Optional, Tuple

from backend.app.services.subtitles.schemas import NormalizedWord
from backend.app.services.subtitles.timing_engine import interpolate_missing_word_timestamps
from backend.app.services.subtitles.transliteration import (
    contains_arabic_script,
    contains_cjk,
    contains_devanagari,
    transliterate_devanagari_to_hinglish,
)

# Clause-level idiomatic & syntactic Hinglish -> English rules (longest / most specific first)
_CLAUSE_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    # Common mixed SOV action frames preserving enclosed English/topic verb/object
    (
        re.compile(
            r"\baaj\s+hum\s+ek\s+(?P<obj>[\w\s\-]+?)\s+(?P<eng_verb>build|create|design|test|deploy|train|publish|launch|edit|fix|run|setup)\s+karne\s+wale\s+hain\b",
            re.IGNORECASE,
        ),
        r"today we are going to \g<eng_verb> a \g<obj>",
    ),
    (
        re.compile(
            r"\bhum\s+ek\s+(?P<obj>[\w\s\-]+?)\s+(?P<eng_verb>build|create|design|test|deploy|train|publish|launch|edit|fix|run|setup)\s+karne\s+wale\s+hain\b",
            re.IGNORECASE,
        ),
        r"we are going to \g<eng_verb> a \g<obj>",
    ),
    (
        re.compile(
            r"\bhum\s+(?P<obj>[\w\s\-]+?)\s+(?P<eng_verb>build|create|use|test|deploy|run|check|fix|publish)\s+karenge\b",
            re.IGNORECASE,
        ),
        r"we will \g<eng_verb> \g<obj>",
    ),
    (
        re.compile(
            r"\b(?:is|this)\s+(?P<noun>[\w\-]+)\s+mein\s+hum\s+(?P<obj>[\w\s\-]+?)\s+(?:use|yuuz|istemal|istemaal)\s+karenge\b",
            re.IGNORECASE,
        ),
        r"in this \g<noun> we will use \g<obj>",
    ),
    (
        re.compile(
            r"\b(?:is|this)\s+(?P<noun>[\w\-]+)\s+par\s+aap\s+(?P<obj>[\w\s\-]+?)\s+(?:dekh|samajh|kar)\s+sakte\s+hain\b",
            re.IGNORECASE,
        ),
        r"on this \g<noun> you can see \g<obj>",
    ),
    (re.compile(r"\bis\s+project\s+mein\b", re.IGNORECASE), "in this project"),
    (re.compile(r"\bis\s+video\s+mein\b", re.IGNORECASE), "in this video"),
    (re.compile(r"\bis\s+step\s+mein\b", re.IGNORECASE), "in this step"),
    (re.compile(r"\bis\s+clip\s+mein\b", re.IGNORECASE), "in this clip"),
    (re.compile(r"\baapka\s+kya\s+(?:thought|vichar|khayal)\s+hai\b", re.IGNORECASE), "what do you think"),
    (re.compile(r"\bcomment\s+mein\s+(?:share|batao|bataiye|batayein)\b", re.IGNORECASE), "share in the comments"),
    (re.compile(r"\baur\s+(?:video|clip|reel)\s+(?:save|share)\s+karein\b", re.IGNORECASE), "and save this clip"),
    (re.compile(r"\bkarne\s+wale\s+hain\b", re.IGNORECASE), "are going to do"),
    (re.compile(r"\bkarne\s+wala\s+hai\b", re.IGNORECASE), "is going to do"),
    (re.compile(r"\bkarne\s+wala\s+hoon\b", re.IGNORECASE), "am going to do"),
    (re.compile(r"\bkar\s+sakte\s+hain\b", re.IGNORECASE), "can do"),
    (re.compile(r"\bkar\s+sakta\s+hai\b", re.IGNORECASE), "can do"),
    (re.compile(r"\bkar\s+rahe\s+hain\b", re.IGNORECASE), "are doing"),
    (re.compile(r"\bkar\s+raha\s+hai\b", re.IGNORECASE), "is doing"),
    (re.compile(r"\bbanane\s+wale\s+hain\b", re.IGNORECASE), "are going to build"),
    (re.compile(r"\bbana\s+rahe\s+hain\b", re.IGNORECASE), "are building"),
    (re.compile(r"\bbanayenge\b", re.IGNORECASE), "will build"),
    (re.compile(r"\bseekhenge\b", re.IGNORECASE), "will learn"),
    (re.compile(r"\bsamjhenge\b", re.IGNORECASE), "will understand"),
    (re.compile(r"\bdekhenge\b", re.IGNORECASE), "will see"),
    (re.compile(r"\bdikhayenge\b", re.IGNORECASE), "will show"),
    (re.compile(r"\bbatayenge\b", re.IGNORECASE), "will explain"),
    (re.compile(r"\bchaliye\s+shuru\s+karte\s+hain\b", re.IGNORECASE), "let's get started"),
    (re.compile(r"\bchalo\s+shuru\s+karte\s+hain\b", re.IGNORECASE), "let's get started"),
    (re.compile(r"\bkyunki\s+yeh\b", re.IGNORECASE), "because this"),
    (re.compile(r"\bke\s+baare\s+mein\b", re.IGNORECASE), "about"),
    (re.compile(r"\bke\s+liye\b", re.IGNORECASE), "for"),
    (re.compile(r"\bke\s+saath\b", re.IGNORECASE), "with"),
    (re.compile(r"\bke\s+baad\b", re.IGNORECASE), "after"),
    (re.compile(r"\bse\s+pehle\b", re.IGNORECASE), "before"),
    (re.compile(r"\bnhi\b|\bnahi\b", re.IGNORECASE), "not"),
    (re.compile(r"\bbahut\s+(?:accha|achha|badhiya)\b", re.IGNORECASE), "very good"),
]

_WORD_GLOSSARY: Dict[str, str] = {
    "aaj": "today",
    "kal": "tomorrow",
    "abhi": "right now",
    "ab": "now",
    "pehle": "first",
    "baad": "later",
    "phir": "then",
    "hum": "we",
    "humein": "to us",
    "hamara": "our",
    "hamari": "our",
    "hamare": "our",
    "main": "I",
    "mera": "my",
    "meri": "my",
    "mere": "my",
    "mujhe": "to me",
    "aap": "you",
    "aapka": "your",
    "aapki": "your",
    "aapke": "your",
    "tum": "you",
    "yeh": "this",
    "ye": "this",
    "woh": "that",
    "wo": "that",
    "is": "this",
    "ek": "a",
    "aur": "and",
    "ya": "or",
    "lekin": "but",
    "magar": "but",
    "kyunki": "because",
    "agar": "if",
    "toh": "so",
    "bhi": "also",
    "mein": "in",
    "par": "on",
    "pe": "on",
    "se": "from",
    "ka": "of",
    "ki": "of",
    "ke": "of",
    "ko": "to",
    "saath": "with",
    "bina": "without",
    "liye": "for",
    "isliye": "therefore",
    "kya": "what",
    "kyun": "why",
    "kaise": "how",
    "kab": "when",
    "kahan": "where",
    "kaun": "who",
    "dosto": "friends",
    "dost": "friend",
    "bhai": "brother",
    "yaar": "friend",
    "namaste": "hello",
    "shukriya": "thank you",
    "dhanyavaad": "thank you",
    "chalo": "let's",
    "chaliye": "let's",
    "dekh": "see",
    "dekho": "look",
    "dekhna": "watch",
    "dekha": "saw",
    "kar": "do",
    "karo": "do",
    "karna": "to do",
    "karne": "doing",
    "kiya": "did",
    "karenge": "will do",
    "bata": "tell",
    "batao": "tell",
    "bataya": "explained",
    "batata": "explains",
    "samajh": "understand",
    "samjha": "understood",
    "shuru": "start",
    "khatam": "finish",
    "achha": "good",
    "accha": "good",
    "badhiya": "great",
    "sahi": "correct",
    "galat": "wrong",
    "aasaan": "easy",
    "mushkil": "difficult",
    "bahut": "very",
    "zyada": "more",
    "kam": "less",
    "sab": "all",
    "sabhi": "everyone",
    "kuch": "something",
    "naya": "new",
    "nayi": "new",
    "naye": "new",
    "poora": "complete",
    "poori": "complete",
    "kaam": "work",
    "samay": "time",
    "tareeka": "method",
    "tarah": "like",
    "jankari": "information",
    "jaankari": "information",
    "madad": "help",
    "chalega": "works",
    "chalta": "runs",
    "banata": "builds",
    "milta": "provides",
    "milega": "will get",
    "hoga": "will be",
    "hai": "is",
    "hain": "are",
    "hoon": "am",
    "tha": "was",
    "the": "were",
    "thi": "was",
}

# Known Roman-Hindi grammatical words (if untouched -> flag partial offline translation cleanly)
_KNOWN_HINDI_ROMAN_MARKERS = {
    "aaj", "hum", "mein", "karne", "wale", "hain", "hai", "hoon", "tha", "the",
    "thi", "hoga", "hogi", "honge", "karenge", "karega", "banayenge", "dekhenge",
    "samjhenge", "seekhenge", "kyunki", "isliye", "agar", "lekin", "dosto",
    "chalo", "chaliye", "apna", "apni", "apne", "hamara", "aapka", "iske",
    "ismein", "usmein", "padega", "chahiye", "sakte", "sakta", "sakti",
}


@dataclass
class EnglishTranslationResult:
    text: str
    words: List[NormalizedWord]
    needs_review: bool
    review_reason: Optional[str]


def _capitalize_sentence(text: str) -> str:
    if not text:
        return ""
    res = re.sub(r"\s+([,.?!:;])", r"\1", " ".join(text.split())).strip()
    res = re.sub(r"\ba\s+([aeiouAEIOU]\w*)", r"an \1", res)
    res = re.sub(r"(^|[.!?]\s+)([a-z])", lambda m: m.group(1) + m.group(2).upper(), res)
    return res


def translate_text_to_english(
    source_text: str,
    source_language: Optional[str] = None,
) -> Tuple[str, bool, Optional[str]]:
    """Translates Hindi / Hinglish text into natural English without inventing content."""
    if not source_text or not source_text.strip():
        return (source_text or "").strip(), False, None

    if "\ufffd" in source_text or contains_cjk(source_text) or contains_arabic_script(source_text):
        return (
            source_text.strip(),
            True,
            "Unexpected non-Hindi/non-English script preserved in translation; review manually.",
        )

    # Pure English input passes directly through without distortion
    if (source_language or "").lower() == "en" and not contains_devanagari(source_text):
        return _capitalize_sentence(source_text), False, None

    # First normalize any Devanagari words into canonical Hinglish + preserve English
    hinglish_text, translit_flagged, translit_reason = transliterate_devanagari_to_hinglish(source_text)
    if translit_flagged:
        return source_text.strip(), True, translit_reason

    working = hinglish_text
    for pattern, replacement in _CLAUSE_PATTERNS:
        working = pattern.sub(replacement, working)

    # Swap word-level Hindi function words/verbs cleanly
    translated_tokens: List[str] = []
    untouched_markers: List[str] = []
    for raw_tok in working.split():
        m = re.match(r"^([^\w]*)(.*?)([^\w]*)$", raw_tok)
        if not m:
            translated_tokens.append(raw_tok)
            continue
        lead, core, trail = m.group(1), m.group(2), m.group(3)
        if not core:
            translated_tokens.append(raw_tok)
            continue
        if contains_devanagari(core):
            untouched_markers.append(core)
            translated_tokens.append(raw_tok)
            continue
        low = core.lower()
        mapped = _WORD_GLOSSARY.get(low)
        if mapped:
            if core[0].isupper() and mapped:
                mapped = mapped[0].upper() + mapped[1:]
            translated_tokens.append(f"{lead}{mapped}{trail}")
        else:
            if low in _KNOWN_HINDI_ROMAN_MARKERS:
                untouched_markers.append(core)
            translated_tokens.append(raw_tok)

    result_text = _capitalize_sentence(" ".join(translated_tokens))

    # Avoid awkward leftover Hindi marker if still unmapped
    if untouched_markers:
        return (
            result_text,
            True,
            "Partial offline English translation; review remaining Hindi/Hinglish terms manually.",
        )
    return result_text, False, None


def translate_words_to_english(
    words: List[NormalizedWord],
    source_language: Optional[str] = None,
) -> EnglishTranslationResult:
    """Translates a caption event's words to English while preserving exact [start_ms, end_ms] span."""
    if not words:
        return EnglishTranslationResult(text="", words=[], needs_review=False, review_reason=None)

    original_text = " ".join(w.text for w in words).strip()
    translated_text, needs_review, review_reason = translate_text_to_english(
        original_text,
        source_language=source_language,
    )

    if (source_language or "").lower() == "en" and not contains_devanagari(original_text):
        return EnglishTranslationResult(
            text=translated_text or original_text,
            words=[
                NormalizedWord(
                    text=w.text,
                    start_ms=w.start_ms,
                    end_ms=w.end_ms,
                    confidence=w.confidence,
                )
                for w in words
            ],
            needs_review=needs_review,
            review_reason=review_reason,
        )

    ev_start = words[0].start_ms
    ev_end = max(ev_start + 1, words[-1].end_ms)
    probs = [w.confidence for w in words if w.confidence is not None]
    avg_conf = round(sum(probs) / len(probs), 3) if probs else None

    aligned = interpolate_missing_word_timestamps(
        segment_text=translated_text or original_text,
        start_ms=ev_start,
        end_ms=ev_end,
        confidence=avg_conf,
    )
    return EnglishTranslationResult(
        text=translated_text or original_text,
        words=aligned,
        needs_review=needs_review,
        review_reason=review_reason,
    )
