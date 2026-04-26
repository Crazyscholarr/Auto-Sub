from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from auto_subtitle import SegmentRecord, parse_srt_segments, write_srt


DEFAULT_SPLIT_MINUTES = 20.0


@dataclass
class SplitSubtitleResult:
    source: Path
    outputs: list[Path]
    skipped_reason: str | None = None


def _subtitle_output_parts(path: Path) -> tuple[str, str]:
    lowered = path.name.lower()
    if lowered.endswith(".vi.srt"):
        return path.name[:-7], ".vi.srt"
    if lowered.endswith(".zh.srt"):
        return path.name[:-7], ".zh.srt"
    return path.stem, path.suffix or ".srt"


def discover_split_targets(inputs: Sequence[str], recursive: bool = False) -> list[Path]:
    targets: list[Path] = []
    seen: set[Path] = set()
    pattern = "**/*.vi.srt" if recursive else "*.vi.srt"

    for raw in inputs:
        path = Path(raw).expanduser()
        if path.is_file():
            if path.name.lower().endswith(".vi.srt") and path not in seen:
                targets.append(path)
                seen.add(path)
            continue
        if not path.is_dir():
            continue
        for candidate in sorted(path.glob(pattern)):
            if candidate.is_file() and candidate not in seen:
                targets.append(candidate)
                seen.add(candidate)
    return targets


def split_segments_by_duration(
    segments: Sequence[SegmentRecord],
    *,
    chunk_minutes: float = DEFAULT_SPLIT_MINUTES,
) -> list[list[SegmentRecord]]:
    if not segments:
        return []

    chunk_seconds = max(60.0, float(chunk_minutes) * 60.0)
    chunks: list[list[SegmentRecord]] = []
    current_chunk: list[SegmentRecord] = []
    current_chunk_index: int | None = None

    for segment in segments:
        segment_index = int(max(0.0, segment.start) // chunk_seconds)
        if current_chunk_index is None:
            current_chunk_index = segment_index
        if segment_index != current_chunk_index and current_chunk:
            chunks.append(current_chunk)
            current_chunk = []
            current_chunk_index = segment_index
        current_chunk.append(segment)

    if current_chunk:
        chunks.append(current_chunk)
    return chunks


def _normalize_chunk_segments(
    segments: Sequence[SegmentRecord],
    *,
    chunk_index: int,
    chunk_minutes: float,
) -> list[SegmentRecord]:
    chunk_seconds = max(60.0, float(chunk_minutes) * 60.0)
    offset = chunk_index * chunk_seconds
    normalized: list[SegmentRecord] = []
    for segment in segments:
        start = max(0.0, float(segment.start) - offset)
        end = max(start + 0.05, float(segment.end) - offset)
        normalized.append(SegmentRecord(start=start, end=end, text=segment.text))
    return normalized


def split_subtitle_file(
    source: str | Path,
    *,
    chunk_minutes: float = DEFAULT_SPLIT_MINUTES,
) -> SplitSubtitleResult:
    source_path = Path(source)
    segments = parse_srt_segments(source_path)
    if not segments:
        return SplitSubtitleResult(source=source_path, outputs=[], skipped_reason="Khong co segment nao de chia.")

    total_duration = max(float(segments[-1].end), float(segments[-1].start))
    chunk_seconds = max(60.0, float(chunk_minutes) * 60.0)
    if total_duration <= chunk_seconds:
        return SplitSubtitleResult(
            source=source_path,
            outputs=[],
            skipped_reason=f"File ngan hon {int(chunk_minutes)} phut, khong can chia.",
        )

    chunks = split_segments_by_duration(segments, chunk_minutes=chunk_minutes)
    stem, suffix = _subtitle_output_parts(source_path)
    outputs: list[Path] = []

    for index, chunk in enumerate(chunks, start=1):
        normalized_chunk = _normalize_chunk_segments(
            chunk,
            chunk_index=index - 1,
            chunk_minutes=chunk_minutes,
        )
        destination = source_path.with_name(f"{stem}.part{index:02d}{suffix}")
        write_srt(normalized_chunk, destination)
        outputs.append(destination)

    return SplitSubtitleResult(source=source_path, outputs=outputs, skipped_reason=None)
