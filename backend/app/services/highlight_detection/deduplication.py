"""Clipsly Phase 16: Highlight Candidate Deduplication and Overlap Suppression.

Implements greedy Non-Maximum Suppression (NMS) over temporal candidate windows
to eliminate redundant, near-duplicate, or nested highlight segments while
preserving the highest-scoring candidate for each distinct moment.
"""
import re
from typing import Any, List, Set, Tuple
from backend.app.services.highlight_detection.schemas import ScoredCandidate


def calculate_text_similarity(text_a: str, text_b: str) -> float:
    """Calculates normalized word/shingle Jaccard similarity to suppress near-duplicate text clips."""
    tokens_a = re.findall(r"\b\w+(?:'\w+)?\b", (text_a or "").lower())
    tokens_b = re.findall(r"\b\w+(?:'\w+)?\b", (text_b or "").lower())
    if len(tokens_a) < 6 or len(tokens_b) < 6:
        return 0.0

    shingles_a: Set[Tuple[str, ...]] = {
        tuple(tokens_a[i : i + 3]) for i in range(len(tokens_a) - 2)
    }
    shingles_b: Set[Tuple[str, ...]] = {
        tuple(tokens_b[i : i + 3]) for i in range(len(tokens_b) - 2)
    }
    if shingles_a and shingles_b:
        inter_shingles = len(shingles_a & shingles_b)
        union_size = len(shingles_a | shingles_b)
        min_shingles = min(len(shingles_a), len(shingles_b))
        trigram_jaccard = inter_shingles / union_size if union_size > 0 else 0.0
        trigram_containment = inter_shingles / min_shingles if min_shingles >= 6 else 0.0
        trigram_sim = max(trigram_jaccard, trigram_containment)
    else:
        trigram_sim = 0.0

    word_set_a = {t for t in tokens_a if len(t) > 2}
    word_set_b = {t for t in tokens_b if len(t) > 2}
    if word_set_a and word_set_b:
        word_union = len(word_set_a | word_set_b)
        word_sim = len(word_set_a & word_set_b) / word_union if word_union > 0 else 0.0
    else:
        word_sim = 0.0

    return max(trigram_sim, word_sim * 0.9 if word_sim >= 0.85 else trigram_sim)


def calculate_temporal_overlap(
    start_a: int,
    end_a: int,
    start_b: int,
    end_b: int,
) -> float:
    """Calculates temporal overlap ratio between two time intervals in milliseconds.

    Uses Intersection over Minimum Duration (IoM):
        overlap = max(0, min(end_a, end_b) - max(start_a, start_b)) / min(dur_a, dur_b)

    This ensures that if a shorter window is substantially contained within a longer
    window covering the same core thought, the overlap is recognized and suppressed.
    """
    dur_a = end_a - start_a
    dur_b = end_b - start_b

    if dur_a <= 0 or dur_b <= 0:
        return 0.0

    inter_start = max(start_a, start_b)
    inter_end = min(end_a, end_b)
    intersection = max(0, inter_end - inter_start)

    if intersection == 0:
        return 0.0

    min_dur = min(dur_a, dur_b)
    return intersection / min_dur


def calculate_candidate_overlap(
    cand_a: ScoredCandidate,
    cand_b: ScoredCandidate,
) -> float:
    """Calculates temporal overlap between two ScoredCandidate instances."""
    return calculate_temporal_overlap(
        cand_a.start_ms,
        cand_a.end_ms,
        cand_b.start_ms,
        cand_b.end_ms,
    )


def deduplicate_candidates(
    candidates: List[ScoredCandidate],
    overlap_threshold: float = 0.45,
    text_similarity_threshold: float = 0.72,
) -> List[ScoredCandidate]:
    """Applies greedy Non-Maximum Suppression to filter out overlapping or near-duplicate candidates.

    Candidates are first sorted by:
    1. Composite Score (descending)
    2. Hook Score (descending)
    3. Start Time ms (ascending)
    4. Duration ms (ascending)

    Args:
        candidates: List of scored candidate windows.
        overlap_threshold: Maximum allowed temporal overlap ratio before suppression (default 0.45).
        text_similarity_threshold: Maximum normalized text similarity before near-duplicate suppression.

    Returns:
        Deduplicated list of ScoredCandidate instances.
    """
    if not candidates:
        return []

    # Deterministic sort
    sorted_candidates = sorted(
        candidates,
        key=lambda c: (
            -c.composite_score,
            -c.scores.hook_score,
            c.start_ms,
            c.duration_ms,
        ),
    )

    retained: List[ScoredCandidate] = []

    for candidate in sorted_candidates:
        should_keep = True
        for kept in retained:
            overlap = calculate_candidate_overlap(candidate, kept)
            if overlap >= overlap_threshold:
                should_keep = False
                break
            if text_similarity_threshold < 1.0:
                text_sim = calculate_text_similarity(candidate.window.text, kept.window.text)
                if text_sim >= text_similarity_threshold:
                    should_keep = False
                    break

        if should_keep:
            retained.append(candidate)

    return retained
