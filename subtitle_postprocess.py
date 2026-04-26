from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Sequence


READABLE_WRAP_LINE_LIMIT = 42
READABLE_SEGMENT_SPLIT_CHAR_LIMIT = 80
READABLE_SEGMENT_SPLIT_DURATION_SECONDS = 7.0
READABLE_SEGMENT_MAX_SPLIT_PARTS = 8
TIMING_TUNE_TARGET_GAP_SECONDS = 0.12
TIMING_TUNE_CHARS_PER_SECOND = 16.0
TIMING_TUNE_BASE_PADDING_SECONDS = 0.08
TIMING_TUNE_MIN_DURATION_SECONDS = 0.55
TIMING_TUNE_MAX_DURATION_SECONDS = 4.0
TIMING_TUNE_MAX_SHORT_TEXT_CHARS = 42
TIMING_TUNE_HARD_MIN_GAP_SECONDS = 0.01

SENTENCE_BREAK_RE = re.compile(r"(?<=[.!?;:。！？；：])\s+")
CLAUSE_BREAK_RE = re.compile(r"(?<=[,，、])\s+")
WRAP_PUNCTUATION_RE = re.compile(r"[,:;!?]\s+")
CJK_TEXT_RE = re.compile(r"[\u4e00-\u9fff]")


@dataclass
class ReadabilityResult:
    segments: list[Any]
    split_count: int
    wrapped_count: int


@dataclass
class TimingTuneResult:
    segments: list[Any]
    shortened_count: int
    shifted_count: int


def split_text_units_for_readability(text: str) -> list[str]:
    normalized = re.sub(r"\s+", " ", text).strip()
    if not normalized:
        return []
    sentence_parts = [part.strip() for part in SENTENCE_BREAK_RE.split(normalized) if part.strip()]
    if len(sentence_parts) > 1:
        expanded: list[str] = []
        for sentence in sentence_parts:
            if len(sentence) > READABLE_SEGMENT_SPLIT_CHAR_LIMIT + 20:
                clause_parts = [part.strip() for part in CLAUSE_BREAK_RE.split(sentence) if part.strip()]
                if len(clause_parts) > 1:
                    expanded.extend(clause_parts)
                else:
                    expanded.append(sentence)
            else:
                expanded.append(sentence)
        return expanded

    clause_parts = [part.strip() for part in CLAUSE_BREAK_RE.split(normalized) if part.strip()]
    if len(clause_parts) > 1:
        return clause_parts
    return [normalized]


def wrap_text_for_subtitle(text: str, max_chars: int = READABLE_WRAP_LINE_LIMIT) -> str:
    normalized = re.sub(r"\s+", " ", text).strip()
    if not normalized or len(normalized) <= max_chars + 12:
        return normalized

    midpoint = len(normalized) // 2
    candidates = [match.start() for match in WRAP_PUNCTUATION_RE.finditer(normalized)]
    if not candidates:
        return normalized
    split_at = min(candidates, key=lambda index: abs(index - midpoint))
    left = normalized[:split_at].strip(" ,;:")
    right = normalized[split_at:].strip(" ,;:")
    if not left or not right:
        return normalized
    if len(left) > max_chars or len(right) > max_chars:
        return normalized
    return left + "\n" + right


def build_split_segments(segment: Any, parts: Sequence[str], *, segment_factory: Callable[..., Any]) -> list[Any]:
    if len(parts) <= 1:
        return [segment]
    total_chars = sum(max(1, len(part)) for part in parts)
    current_start = segment.start
    built: list[Any] = []
    duration = max(0.1, segment.end - segment.start)
    for index, part in enumerate(parts, start=1):
        if index == len(parts):
            current_end = segment.end
        else:
            ratio = max(1, len(part)) / total_chars
            current_end = min(segment.end, current_start + duration * ratio)
        built.append(segment_factory(start=current_start, end=current_end, text=part))
        current_start = current_end
    return built


def rebalance_translated_segments_for_readability(
    segments: Sequence[Any],
    *,
    segment_factory: Callable[..., Any],
) -> ReadabilityResult:
    if any(CJK_TEXT_RE.search(getattr(segment, "text", "")) for segment in segments):
        return ReadabilityResult(segments=list(segments), split_count=0, wrapped_count=0)

    updated: list[Any] = []
    split_count = 0
    wrapped_count = 0

    for segment in segments:
        plain_text = re.sub(r"\s+", " ", segment.text.replace("\n", " ")).strip()
        wrapped = wrap_text_for_subtitle(plain_text)
        if wrapped != segment.text:
            wrapped_count += 1
        updated.append(
            segment_factory(
                start=segment.start,
                end=segment.end,
                text=wrapped,
            )
        )

    return ReadabilityResult(
        segments=updated,
        split_count=split_count,
        wrapped_count=wrapped_count,
    )


def estimate_read_duration(text: str) -> float:
    plain = re.sub(r"\s+", " ", text.replace("\n", " ")).strip()
    if not plain:
        return TIMING_TUNE_MIN_DURATION_SECONDS
    chars = len(plain)
    base = TIMING_TUNE_BASE_PADDING_SECONDS + (chars / TIMING_TUNE_CHARS_PER_SECOND)
    return max(
        TIMING_TUNE_MIN_DURATION_SECONDS,
        min(base, TIMING_TUNE_MAX_DURATION_SECONDS),
    )


def tune_translated_segments_timing(
    segments: Sequence[Any],
    *,
    segment_factory: Callable[..., Any],
) -> TimingTuneResult:
    if any(CJK_TEXT_RE.search(getattr(segment, "text", "")) for segment in segments):
        return TimingTuneResult(segments=list(segments), shortened_count=0, shifted_count=0)

    prelim: list[Any] = []
    shortened_count = 0
    shifted_count = 0

    for segment in segments:
        text = segment.text.strip()
        original_start = float(segment.start)
        original_end = float(segment.end)
        original_duration = max(0.1, original_end - original_start)
        desired_duration = estimate_read_duration(text)

        new_start = original_start
        new_end = original_end
        plain_text = re.sub(r"\s+", " ", text.replace("\n", " ")).strip()
        if len(plain_text) <= TIMING_TUNE_MAX_SHORT_TEXT_CHARS and original_duration > desired_duration + 0.4:
            candidate_end = min(original_end, new_start + desired_duration)
            if candidate_end >= new_start + TIMING_TUNE_MIN_DURATION_SECONDS:
                new_end = candidate_end
                if new_end < original_end - 0.05:
                    shortened_count += 1

        if new_end < new_start + TIMING_TUNE_MIN_DURATION_SECONDS:
            new_end = new_start + TIMING_TUNE_MIN_DURATION_SECONDS

        prelim.append(segment_factory(start=new_start, end=new_end, text=segment.text))

    tuned: list[Any] = [segment_factory(start=seg.start, end=seg.end, text=seg.text) for seg in prelim]

    for index in range(1, len(tuned)):
        previous = tuned[index - 1]
        current = tuned[index]

        previous_start = float(previous.start)
        previous_end = float(previous.end)
        current_start = float(current.start)
        current_end = float(current.end)

        previous_min_end = previous_start + TIMING_TUNE_MIN_DURATION_SECONDS
        current_min_end = current_start + TIMING_TUNE_MIN_DURATION_SECONDS

        target_previous_end = min(previous_end, current_start - TIMING_TUNE_TARGET_GAP_SECONDS)
        if target_previous_end >= previous_min_end and target_previous_end < previous_end - 0.05:
            tuned[index - 1] = segment_factory(
                start=previous.start,
                end=target_previous_end,
                text=previous.text,
            )
            previous_end = float(target_previous_end)
            shortened_count += 1

        if previous_end > current_start - TIMING_TUNE_HARD_MIN_GAP_SECONDS:
            hard_previous_end = min(previous_end, current_start - TIMING_TUNE_HARD_MIN_GAP_SECONDS)
            if hard_previous_end >= previous_min_end and hard_previous_end < previous_end - 0.01:
                tuned[index - 1] = segment_factory(
                    start=previous.start,
                    end=hard_previous_end,
                    text=previous.text,
                )
                previous_end = float(hard_previous_end)
                shortened_count += 1

        if previous_end > current_start:
            shifted_start = previous_end
            if shifted_start > current_start + 0.01:
                shifted_count += 1
                current_start = shifted_start
                current_min_end = current_start + TIMING_TUNE_MIN_DURATION_SECONDS
                if current_end < current_min_end:
                    current_end = current_min_end
                tuned[index] = segment_factory(
                    start=current_start,
                    end=current_end,
                    text=current.text,
                )

    return TimingTuneResult(
        segments=tuned,
        shortened_count=shortened_count,
        shifted_count=shifted_count,
    )
