"""Transcript-grounded AI metadata, caption, hashtag, and thumbnail suggestion generator.

Derives titles, Instagram captions, YouTube descriptions, tags, categories, and
thumbnail framing recommendations strictly from persisted clip transcripts,
highlight metadata, and user channel templates—never inventing external facts.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from backend.app.models.clip import Clip
from backend.app.models.highlight import Highlight
from backend.app.models.publishing import DEFAULT_YOUTUBE_DISCLAIMER
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.services.publishing.config_service import enforce_mandatory_disclaimer
from backend.app.services.subtitles.transliteration import contains_devanagari

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "you", "are", "was",
    "were", "have", "has", "had", "not", "but", "what", "when", "where", "which", "how",
    "why", "can", "will", "just", "very", "into", "about", "more", "some", "here", "there",
    "they", "them", "our", "out", "all", "one", "two", "also", "then", "than", "like",
    "guys", "hai", "hain", "hum", "mein", "kar", "karne", "karenge", "wala", "wale", "aaj",
    "ek", "yeh", "woh", "aur", "par", "se", "ko", "ka", "ki", "ke", "mein", "bhi", "toh",
}

_CATEGORY_KEYWORDS: List[tuple[str, str, set[str]]] = [
    ("28", "Science & Technology", {"ai", "code", "coding", "python", "software", "tech", "app", "api", "model", "llm", "project", "build", "developer", "engineering", "algorithm", "gpu"}),
    ("27", "Education", {"learn", "tutorial", "explain", "guide", "lesson", "study", "tip", "tips", "how", "concept", "course", "samjho", "seekho"}),
    ("20", "Gaming", {"game", "gaming", "fps", "stream", "esports", "boss", "level", "rank"}),
    ("10", "Music", {"song", "music", "beat", "melody", "track", "guitar", "piano", "singing"}),
    ("24", "Entertainment", {"funny", "story", "react", "reaction", "podcast", "comedy", "interview"}),
]


def _extract_grounded_keywords(text: str, limit: int = 8) -> List[str]:
    tokens = re.findall(r"[A-Za-z0-9]{3,24}", text or "")
    seen: set[str] = set()
    keywords: List[str] = []
    for raw in tokens:
        low = raw.lower()
        if low in _STOPWORDS or low in seen or low.isdigit():
            continue
        seen.add(low)
        keywords.append(raw)
        if len(keywords) >= limit:
            break
    return keywords


def _infer_youtube_category_id(text: str, fallback_category_id: str = "22") -> str:
    tokens = {tok.lower() for tok in re.findall(r"[A-Za-z0-9]+", text or "")}
    best_cat = fallback_category_id or "22"
    best_hits = 0
    for cat_id, _, words in _CATEGORY_KEYWORDS:
        hits = len(tokens & words)
        if hits > best_hits:
            best_hits = hits
            best_cat = cat_id
    return best_cat


def _clean_sentence(text: str) -> str:
    collapsed = " ".join((text or "").split()).strip()
    return collapsed


def _build_concise_title(hook_or_text: str, fallback_title: str, max_len: int = 92) -> str:
    candidate = _clean_sentence(hook_or_text)
    if not candidate:
        candidate = _clean_sentence(fallback_title) or "AI Highlight Clip"
    # Take first strong sentence/clause
    first_clause = re.split(r"(?<=[.!?।])\s+", candidate)[0].strip()
    title = first_clause or candidate
    if len(title) > max_len:
        cut = title[: max_len - 3].rsplit(" ", 1)[0].strip()
        title = (cut or title[: max_len - 3]).rstrip(" ,.;:-") + "..."
    return title


def _dedupe_hashtags(candidates: List[str], limit: int = 8) -> List[str]:
    seen: set[str] = set()
    result: List[str] = []
    for tag in candidates:
        cleaned = re.sub(r"[^A-Za-z0-9_]", "", tag.lstrip("#"))
        if len(cleaned) < 2:
            continue
        lower = cleaned.lower()
        if lower in seen:
            continue
        seen.add(lower)
        result.append(f"#{cleaned}")
        if len(result) >= limit:
            break
    return result


def generate_social_metadata_for_clip(
    clip: Clip,
    subtitle_track: Optional[SubtitleTrack],
    highlight: Optional[Highlight],
    transcript_excerpt: str,
    description_template: str = "",
    mandatory_disclaimer: str = DEFAULT_YOUTUBE_DISCLAIMER,
    disclaimer_required: bool = True,
    default_category_id: str = "22",
) -> Dict[str, Any]:
    """Generates context-grounded Instagram & YouTube publishing metadata for a clip."""
    language = (subtitle_track.language if subtitle_track and subtitle_track.language else "hinglish").lower()
    event_texts = []
    if subtitle_track and getattr(subtitle_track, "events", None):
        event_texts = [_clean_sentence(e.text) for e in subtitle_track.events if _clean_sentence(e.text)]
    spoken_text = " ".join(event_texts).strip() or _clean_sentence(transcript_excerpt)
    hook_source = ""
    if highlight and highlight.hook_sentence:
        hook_source = _clean_sentence(highlight.hook_sentence)
    elif event_texts:
        hook_source = event_texts[0]
    else:
        hook_source = clip.title

    summary_line = (
        _clean_sentence(highlight.summary)
        if highlight and highlight.summary
        else _build_concise_title(spoken_text, clip.title, max_len=160)
    )

    keywords = _extract_grounded_keywords(f"{clip.title} {hook_source} {spoken_text}", limit=10)
    if not keywords:
        keywords = ["Clipsly", "Highlights", "ShortClip"]

    base_hashtags = [f"#{k}" for k in keywords[:5]]
    lang_hashtags: List[str] = []
    if language == "hinglish":
        lang_hashtags = ["#Hinglish", "#Shorts", "#ReelsIndia"]
    elif language == "hindi" or contains_devanagari(spoken_text):
        lang_hashtags = ["#Hindi", "#Shorts", "#Reels"]
    else:
        lang_hashtags = ["#Shorts", "#Clips", "#Highlights"]

    ig_hashtags = _dedupe_hashtags(base_hashtags + [t for t in lang_hashtags if t != "#Shorts"] + ["#TrendingNow"], limit=8)
    yt_hashtags = _dedupe_hashtags(["#Shorts"] + base_hashtags + lang_hashtags, limit=5)

    # Thumbnail suggestion strictly derived from clip's actual hook & duration
    dur_s = round(max(1.0, (clip.end_ms - clip.start_ms) / 1000.0), 1)
    peak_offset_s = round(min(max(0.5, dur_s * 0.2), max(0.5, dur_s - 0.5)), 1)
    thumb_hook = _build_concise_title(hook_source, clip.title, max_len=38).rstrip(".")
    res_str = f"{clip.width or 1080}x{clip.height or 1920}"
    thumbnail_recommendation = (
        f"Capture frame near +{peak_offset_s}s ({res_str} portrait) with clear speaker expression; "
        f"overlay short high-contrast hook text: \"{thumb_hook}\"."
    )

    # Language-appropriate natural Instagram caption
    title = _build_concise_title(hook_source, clip.title, max_len=92)
    excerpt_snippet = _build_concise_title(spoken_text, summary_line, max_len=180)
    if language == "hinglish":
        cta = "Aapka kya thought hai? Comment mein share karein aur clip save karein!"
        ig_caption = (
            f"{title}\n\n"
            f"{excerpt_snippet}\n\n"
            f"{cta}\n\n"
            f"{' '.join(ig_hashtags)}"
        ).strip()
        yt_cta = "Is topic par poori discussion ke liye comment karein aur subscribe karein."
    elif language == "hindi" or contains_devanagari(spoken_text):
        cta = "इस पर आपके क्या विचार हैं? कमेंट में बताएं और रील सेव करें!"
        ig_caption = (
            f"{title}\n\n"
            f"{excerpt_snippet}\n\n"
            f"{cta}\n\n"
            f"{' '.join(ig_hashtags)}"
        ).strip()
        yt_cta = "पूरे संदर्भ और चर्चा के लिए लाइक व सब्सक्राइब करें।"
    else:
        cta = "What do you take away from this moment? Share your thoughts below and save this clip!"
        ig_caption = (
            f"{title}\n\n"
            f"{excerpt_snippet}\n\n"
            f"{cta}\n\n"
            f"{' '.join(ig_hashtags)}"
        ).strip()
        yt_cta = "Share your perspective in the comments and subscribe for more highlights."

    yt_body = (
        f"{summary_line}\n\n"
        f"{yt_cta}\n\n"
        f"{' '.join(yt_hashtags)}"
    ).strip()

    full_yt_description, resolved_disclaimer, disc_attached = enforce_mandatory_disclaimer(
        description=yt_body,
        template=description_template,
        mandatory_disclaimer=mandatory_disclaimer,
        required=disclaimer_required,
    )

    # YouTube tags capped safely under 450 chars combined
    yt_tags: List[str] = []
    running_len = 0
    for tag in keywords + [t.lstrip("#") for t in yt_hashtags]:
        clean_tag = tag.strip()
        if not clean_tag or clean_tag.lower() in {t.lower() for t in yt_tags}:
            continue
        if running_len + len(clean_tag) + 2 > 420:
            break
        yt_tags.append(clean_tag)
        running_len += len(clean_tag) + 2

    category_id = _infer_youtube_category_id(f"{title} {spoken_text}", fallback_category_id=default_category_id)

    return {
        "language": language,
        "youtube": {
            "title": title,
            "description": full_yt_description,
            "hashtags": yt_hashtags,
            "tags": yt_tags,
            "category_id": category_id,
            "thumbnail_recommendation": thumbnail_recommendation,
            "disclaimer_text": resolved_disclaimer,
            "disclaimer_attached": disc_attached,
        },
        "instagram": {
            "caption": ig_caption,
            "hashtags": ig_hashtags,
            "thumbnail_recommendation": thumbnail_recommendation,
            "disclaimer_text": resolved_disclaimer,
            "disclaimer_attached": bool(resolved_disclaimer and resolved_disclaimer in ig_caption),
        },
    }
