from __future__ import annotations

import argparse
import ast
import concurrent.futures
import http.client
import json
import os
import random
import re
import time
import sys
import urllib.error
import urllib.request
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Sequence

from subtitle_postprocess import (
    rebalance_translated_segments_for_readability,
    tune_translated_segments_timing,
)


VIDEO_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".mkv",
    ".avi",
    ".wmv",
    ".flv",
    ".webm",
    ".m4v",
    ".mpeg",
    ".mpg",
}

GLOSSARY_FILE_NAME = "_series_hanviet_glossary.json"
DEFAULT_TRANSLATION_BASE_URL = "https://us-east-1.api.x.ai/v1/chat/completions"
DEFAULT_TRANSLATION_MODEL = "grok-3"
DEFAULT_TRANSLATION_BATCH_SIZE = 30
DEFAULT_TRANSLATION_BATCH_CHAR_LIMIT = 4000
DEFAULT_TRANSLATION_MAX_RETRIES = 12
DEFAULT_TRANSLATION_RETRY_BASE_DELAY = 3
DEFAULT_TRANSLATION_RETRY_MAX_DELAY = 90
DEFAULT_TRANSLATION_REFERENCE_PAIR_LIMIT = 8
DEFAULT_TRANSLATION_REFERENCE_CHAR_LIMIT = 1200
MAX_CONCURRENT_TRANSLATION_WORKERS = 1
TRANSLATION_RESPONSE_FORMAT = {"type": "json_object"}
OUTPUT_MODE_CHOICES = ("auto", "zh_only", "vi_only", "zh_vi")
DEDUP_CONSECUTIVE_GAP_SECONDS = 0.08
DEDUP_DURATION_TOLERANCE_SECONDS = 0.18
DEDUP_MIN_TEXT_KEY_LENGTH = 8
JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)
ENV_LINE_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
CN_NAME_RE = re.compile(r"[0-9\u4e00-\u9fff]{2,4}")
VI_NAME_RE = re.compile(r"\b[A-ZĐ][A-Za-zÀ-ỹđ]+(?:\s+[A-ZĐ][A-Za-zÀ-ỹđ]+){0,2}\b")
ASCII_MULTIWORD_NAME_RE = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2}\b")
CN_INTRO_PATTERNS = [
    re.compile(r"(?:我叫|我是|叫我|你可以叫我|可以叫我)([0-9\u4e00-\u9fff]{1,4})"),
]
VI_INTRO_PATTERNS = [
    re.compile(r"(?:Tôi tên là|Tôi là|Ta là|Mình tên là|Anh có thể gọi tôi là|Cậu có thể gọi tôi là|Bạn có thể gọi tôi là|Cứ gọi tôi là)\s+([A-ZĐ][A-Za-zÀ-ỹđ]+(?:\s+[A-ZĐ][A-Za-zÀ-ỹđ]+){0,2})"),
]
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/135.0.0.0 Safari/537.36"
)
SCRIPT_DIR = Path(__file__).resolve().parent

# Common OCR/name variants seen in this workflow. We normalize these before export
# so downstream translation does not split one character into multiple names.
NAME_NORMALIZATION_RULES = {
    "邱一农": "秋意浓",
    "邱易农": "秋意浓",
    "秋一农": "秋意浓",
    "丘一农": "秋意浓",
    "章景华": "张景华",
}

TARGET_NAME_NORMALIZATION_RULES = {
    "Cừu Dịch Nông": "Thu Ý Nùng",
    "Cừu Dịch Nỗ": "Thu Ý Nùng",
    "Khâu Nhất Nông": "Thu Ý Nùng",
    "Cừu Nhất Nông": "Thu Ý Nùng",
    "Thu Nhất Nông": "Thu Ý Nùng",
    "Chương Cảnh Hoa": "Trương Cảnh Hoa",
}

POST_TRANSLATION_TEXT_REPLACEMENTS = {
    "giải谜": "giải đố",
    "解谜": "giải đố",
    "常识": "thường thức",
    "倒是": "quả là",
    "征用": "trưng dụng",
    "估计": "ước chừng",
    "Sát Vương Giả": "Sát Hoàng Giả",
    # Common mis-translations that are too literal
    "phân tích谜": "giải đố",
    "câu đố giải": "giải đố",
    "\u5916\u7515": "chau trai ben chi/em gai",
    "\u5916\u7515\u5973": "chau gai ben chi/em gai",
    "\u4f84\u5b50": "chau trai ben anh/em trai",
    "\u4f84\u5973": "chau gai ben anh/em trai",
}
SUSPICIOUS_TRANSLATION_FRAGMENTS = {
    "độc hữu": "Cum tu qua sat chu Han - kiem tra lai",
    "nhượng lễ": "Cum tu nghe khong tu nhien - kiem tra lai",
    "đặc biệt đúng là": "Dich qua sat - can viet lai tu nhien hon",
    "đúng là nghĩa đen": "Dich qua sat nghia goc - can viet lai",
    "đúng là ý trên mặt chữ": "Dich qua sat nghia goc - can viet lai",
    "chính xác là": "Co the dich may moc - kiem tra ngu canh",
    "theo nghĩa đen": "Dich qua sat - can viet lai tu nhien hon",
    "nam bắc": "Cum dich nghe sai nghia/khong hop ngu canh - can dich lai sat nghia",
    "bắc nam": "Cum dich nghe sai nghia/khong hop ngu canh - can dich lai sat nghia",
    "món nam bắc": "Cum dich nghe sai nghia/khong hop ngu canh - can dich lai sat nghia",
    "đồ nam bắc": "Cum dich nghe sai nghia/khong hop ngu canh - can dich lai sat nghia",
    "bên ngoại甥": "Con sot han/than toc dich sai - can dich lai",
    "甥 nữ": "Con sot han/than toc dich sai - can dich lai",
    "侄 nữ": "Con sot han/than toc dich sai - can dich lai",
    "bên ngoại sinh nữ": "Than toc dich sai nghia - can dich lai",
    "bên ngoại sinh": "Than toc dich sai nghia - can dich lai",
}
FEMALE_SOURCE_MARKERS = (
    "她", "她们", "女孩", "女生", "少女", "女人", "妻子", "老婆", "夫人", "母亲", "妈妈", "姐姐", "妹妹", "女士", "小姐",
)
MALE_SOURCE_MARKERS = (
    "他", "他们", "男孩", "男生", "少年", "男人", "丈夫", "老公", "父亲", "爸爸", "哥哥", "弟弟", "先生", "少爷", "男士",
)
FEMALE_TARGET_MARKERS = (
    "cô ấy", "chị ấy", "bà ấy", "cô ta", "chị ta", "bà ta", "nàng", "cô bé", "thiếu nữ", "người phụ nữ",
)
MALE_TARGET_MARKERS = (
    "anh ấy", "cậu ấy", "ông ấy", "anh ta", "cậu ta", "ông ta", "hắn", "gã", "cậu bé", "thiếu niên", "người đàn ông",
)
INTRO_SCAN_SEGMENT_LIMIT = 80
INTRO_SCAN_SECONDS_LIMIT = 300.0

# Pre-scan agent: lấy 30 dòng đầu + 30 dòng giữa + 20 dòng cuối để bắt nhân vật xuất hiện muộn
PRESCAN_HEAD_LINES = 30
PRESCAN_MID_LINES = 30
PRESCAN_TAIL_LINES = 20
PRESCAN_MIN_SEGMENTS = 10
PRESCAN_SAMPLE_CHAR_LIMIT = 8000
TIMESTAMP_RE = re.compile(r"\d{2}:\d{2}:\d{2},\d{3}")

# Auto initial-prompt: extract likely Chinese proper nouns from the first N segments
# to feed back to Whisper as initial_prompt (so users don't have to type anything)
AUTO_PROMPT_SEGMENT_LIMIT = 100
AUTO_PROMPT_MAX_TERMS = 60

CN_NAME_STOPWORDS = {
    "自己", "不是", "什么", "时候", "因为", "现在", "已经", "这个", "那个", "一个", "一下",
    "没有", "不会", "知道", "怎么", "这样", "如果", "可以", "东西", "开始", "感觉", "有些",
    "他们", "我们", "你们", "这里", "那里", "然后", "之后", "之前", "第一", "第二", "医院",
    "教室", "房间", "天空", "食物", "消息", "实力", "状态", "对方", "旁观者", "讨论", "精神",
    "病院", "地狱", "游戏", "世界", "角度", "理智", "过程", "欢迎来到", "请各位玩家", "完美通关",
}
VI_NAME_STOPWORDS = {
    "Tôi", "Ta", "Mình", "Ngươi", "Ngài", "Anh", "Chị", "Em", "Bạn", "Người", "Những",
    "Không", "Trong", "Khi", "Nhưng", "Tuy", "Và", "Chỉ", "Cũng", "Đối", "Theo", "Thật",
    "Được", "Chào", "Trời", "Ngoài", "Thông", "Bệnh", "Vườn Nhạc Thần Tuyển", "Hahaha",
}


@dataclass
class SegmentRecord:
    start: float
    end: float
    text: str


class SubtitleError(RuntimeError):
    pass


@dataclass
class QualityCheckResult:
    segments: list[SegmentRecord]
    replacements: dict[tuple[str, str], int]
    glossary: dict[str, str]
    glossary_path: Path | None


@dataclass
class TranslationConfig:
    provider: str
    target_language: str
    api_key: str
    base_url: str
    model: str
    reasoning_effort: str | None
    batch_size: int
    timeout_seconds: int = 150


@dataclass
class TranslationItem:
    index: str
    lines: list[str]


@dataclass
class TranslationReferencePair:
    source_lines: list[str]
    translated_lines: list[str]


@dataclass
class QualityFinding:
    segment_index: int
    reason: str
    text: str


@dataclass
class PostTranslationCheckResult:
    segments: list[SegmentRecord]
    replacements: dict[tuple[str, str], int]
    repaired_indices: list[int]
    findings: list[QualityFinding]


@dataclass
class GlossaryLearningResult:
    glossary: dict[str, str]
    glossary_path: Path
    learned_entries: dict[str, str]
    target_alias_replacements: dict[tuple[str, str], int]
    translated_segments: list[SegmentRecord]


@dataclass
class DeduplicationResult:
    segments: list[SegmentRecord]
    removed_count: int
    reason_counts: dict[str, int]


ProgressCallback = Callable[[str, int, str], None]


def is_cuda_runtime_error(message: str) -> bool:
    lowered = message.lower()
    cuda_markers = (
        "cublas",
        "cudnn",
        "cuda",
        "ctranslate2",
        ".dll is not found",
        "cannot be loaded",
    )
    return any(marker in lowered for marker in cuda_markers)


def is_missing_audio_stream_error(message: str) -> bool:
    lowered = message.lower()
    markers = (
        "output file does not contain any stream",
        "error opening output files: invalid argument",
        "failed to load audio",
        "no audio stream",
    )
    return all(marker in lowered for marker in ("failed to load audio", "output file does not contain any stream")) or any(
        marker in lowered for marker in markers[2:]
    )


def tighten_segment_times_from_words(
    start: float,
    end: float,
    words: Sequence[object] | None,
) -> tuple[float, float]:
    if not words:
        return float(start), float(end)

    valid_starts: list[float] = []
    valid_ends: list[float] = []
    for word in words:
        word_start = getattr(word, "start", None)
        word_end = getattr(word, "end", None)
        if word_start is not None:
            try:
                valid_starts.append(float(word_start))
            except (TypeError, ValueError):
                pass
        if word_end is not None:
            try:
                valid_ends.append(float(word_end))
            except (TypeError, ValueError):
                pass

    if not valid_starts or not valid_ends:
        return float(start), float(end)

    tightened_start = max(0.0, min(valid_starts))
    tightened_end = max(tightened_start + 0.01, max(valid_ends))

    if tightened_start < float(start):
        tightened_start = float(start)
    if tightened_end > float(end):
        tightened_end = float(end)
    if tightened_end <= tightened_start:
        return float(start), float(end)

    return tightened_start, tightened_end


def load_dotenv_config(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}

    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = ENV_LINE_RE.match(line)
        if not match:
            continue
        key, value = match.groups()
        values[key] = value.strip().strip("'\"")

    config: dict[str, str] = {}
    if values.get("XAI_API_KEY"):
        config["api_key"] = values["XAI_API_KEY"]
    if values.get("XAI_MODEL"):
        config["model"] = values["XAI_MODEL"]
    if values.get("XAI_ENDPOINT"):
        config["endpoint"] = values["XAI_ENDPOINT"]
    if values.get("OPENAI_API_KEY"):
        config["openai_api_key"] = values["OPENAI_API_KEY"]
    return config


def emit_progress(
    callback: ProgressCallback | None,
    stage: str,
    percent: int,
    message: str,
) -> None:
    if callback is not None:
        callback(stage, max(0, min(100, int(percent))), message)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate subtitles automatically for video files."
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        default=["."],
        help="Video files or folders. Default: current folder.",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Scan folders recursively.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Folder to store subtitle files. Default: next to each video.",
    )
    parser.add_argument(
        "--formats",
        nargs="+",
        default=["srt"],
        choices=["srt", "vtt", "txt", "json"],
        help="Subtitle/output formats to generate.",
    )
    parser.add_argument(
        "--backend",
        default="auto",
        choices=["auto", "faster-whisper", "whisper"],
        help="Speech-to-text backend.",
    )
    parser.add_argument(
        "--model",
        default="small",
        help="Model name, for example: tiny, base, small, medium, large-v3.",
    )
    parser.add_argument(
        "--language",
        help="Language code such as vi, en, ja. Leave empty for auto-detect.",
    )
    parser.add_argument(
        "--task",
        default="transcribe",
        choices=["transcribe", "translate"],
        help="Transcribe spoken language or translate to English.",
    )
    parser.add_argument(
        "--device",
        default="auto",
        help="Device for inference, such as auto, cpu, cuda.",
    )
    parser.add_argument(
        "--compute-type",
        default="int8",
        help="Compute type for faster-whisper, such as int8, float16, float32.",
    )
    parser.add_argument(
        "--beam-size",
        type=int,
        default=5,
        help="Beam size used during decoding.",
    )
    parser.add_argument(
        "--vad-filter",
        action="store_true",
        help="Enable silence filtering when supported.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing subtitle files.",
    )
    parser.add_argument(
        "--translate-to",
        help="Translate subtitle text to a target language code, for example: vi.",
    )
    parser.add_argument(
        "--output-mode",
        default="auto",
        choices=OUTPUT_MODE_CHOICES,
        help="Output mode: auto, zh_only, vi_only, or zh_vi.",
    )
    parser.add_argument(
        "--translation-provider",
        default="xai",
        choices=["xai", "openai"],
        help="Translation provider used after transcription.",
    )
    parser.add_argument(
        "--translation-api-key",
        help="API key for the translation provider. Defaults to OPENAI_API_KEY.",
    )
    parser.add_argument(
        "--translation-base-url",
        default=DEFAULT_TRANSLATION_BASE_URL,
        help="Base URL for the translation API.",
    )
    parser.add_argument(
        "--translation-model",
        default=DEFAULT_TRANSLATION_MODEL,
        help="Model name for subtitle translation.",
    )
    parser.add_argument(
        "--translation-reasoning-effort",
        default="off",
        choices=["off", "low", "high"],
        help="Reasoning effort for supported xAI models such as grok-3-mini.",
    )
    parser.add_argument(
        "--translation-batch-size",
        type=int,
        default=DEFAULT_TRANSLATION_BATCH_SIZE,
        help="How many subtitle segments to send in one translation request.",
    )
    parser.add_argument(
        "--auto-learn-glossary",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Automatically learn and lock recurring character names into the per-series glossary.",
    )
    return parser


def is_video_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS


def get_output_mode(args: argparse.Namespace) -> str:
    mode = str(getattr(args, "output_mode", "auto") or "auto").strip().lower()
    return mode if mode in OUTPUT_MODE_CHOICES else "auto"


def should_translate_output(args: argparse.Namespace) -> bool:
    return get_output_mode(args) != "zh_only" and bool(getattr(args, "translate_to", None))


def should_write_source_output(args: argparse.Namespace, input_path: Path) -> bool:
    mode = get_output_mode(args)
    if mode in {"zh_only", "zh_vi"}:
        return True
    if mode == "vi_only":
        return False
    return is_video_file(input_path)


def is_input_srt_file(path: Path) -> bool:
    if not path.is_file() or path.suffix.lower() != ".srt":
        return False
    return not path.name.lower().endswith(".vi.srt")


def discover_media_files(inputs: Sequence[str], recursive: bool) -> List[Path]:
    found: list[Path] = []
    seen: set[Path] = set()

    for raw_value in inputs:
        path = Path(raw_value).expanduser().resolve()
        if path.is_file():
            if not (is_video_file(path) or is_input_srt_file(path)):
                print(f"[skip] Not a supported video/SRT file: {path}")
                continue
            if path not in seen:
                seen.add(path)
                found.append(path)
            continue

        if path.is_dir():
            pattern = "**/*" if recursive else "*"
            for candidate in path.glob(pattern):
                if not (is_video_file(candidate) or is_input_srt_file(candidate)):
                    continue
                candidate = candidate.resolve()
                if candidate not in seen:
                    seen.add(candidate)
                    found.append(candidate)
            continue

        print(f"[skip] Path not found: {path}")

    return sorted(found)


def parse_timestamp(value: str) -> float:
    main, milliseconds = value.strip().split(",", 1)
    hours, minutes, seconds = [int(part) for part in main.split(":")]
    return hours * 3600 + minutes * 60 + seconds + (int(milliseconds) / 1000.0)


def parse_srt_segments(path: Path) -> list[SegmentRecord]:
    text = path.read_text(encoding="utf-8-sig")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    blocks = [block for block in normalized.split("\n\n") if block.strip()]
    segments: list[SegmentRecord] = []
    for block in blocks:
        lines = [line for line in block.split("\n") if line.strip() != ""]
        if len(lines) < 3:
            continue
        timestamp_line = lines[1].strip()
        if " --> " not in timestamp_line:
            continue
        start_text, end_text = [part.strip() for part in timestamp_line.split(" --> ", 1)]
        text_lines = lines[2:]
        segments.append(
            SegmentRecord(
                start=parse_timestamp(start_text),
                end=parse_timestamp(end_text),
                text="\n".join(text_lines).strip(),
            )
        )
    return segments


def build_dedup_key(text: str) -> str:
    compact = re.sub(r"\s+", "", text.strip().lower())
    return re.sub(r"[^\w\u00C0-\u024F\u1E00-\u1EFF\u4e00-\u9fff]+", "", compact)


def deduplicate_repetitive_segments(
    segments: Sequence[SegmentRecord],
) -> DeduplicationResult:
    deduped: list[SegmentRecord] = []
    removed_count = 0
    reason_counts: dict[str, int] = {}

    for segment in segments:
        text = segment.text.strip()
        key = build_dedup_key(text)
        reason: str | None = None

        if deduped:
            previous = deduped[-1]
            previous_key = build_dedup_key(previous.text)
            previous_duration = max(0.0, float(previous.end) - float(previous.start))
            current_duration = max(0.0, float(segment.end) - float(segment.start))
            gap = max(0.0, float(segment.start) - float(previous.end))
            start_distance = abs(float(segment.start) - float(previous.start))
            if (
                key
                and key == previous_key
                and len(key) >= DEDUP_MIN_TEXT_KEY_LENGTH
                and gap <= DEDUP_CONSECUTIVE_GAP_SECONDS
                and start_distance <= DEDUP_CONSECUTIVE_GAP_SECONDS
                and abs(current_duration - previous_duration) <= DEDUP_DURATION_TOLERANCE_SECONDS
            ):
                reason = "lap lien tiep"

        if reason is not None:
            removed_count += 1
            reason_counts[reason] = reason_counts.get(reason, 0) + 1
            continue

        deduped.append(segment)

    return DeduplicationResult(
        segments=deduped,
        removed_count=removed_count,
        reason_counts=reason_counts,
    )


def format_timestamp(seconds: float, include_hours: bool = True, srt_style: bool = True) -> str:
    total_milliseconds = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(total_milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, milliseconds = divmod(remainder, 1000)
    separator = "," if srt_style else "."

    if include_hours:
        return f"{hours:02}:{minutes:02}:{secs:02}{separator}{milliseconds:03}"
    return f"{minutes:02}:{secs:02}{separator}{milliseconds:03}"


def write_srt(segments: Sequence[SegmentRecord], destination: Path) -> None:
    lines: list[str] = []
    for index, segment in enumerate(segments, start=1):
        lines.append(str(index))
        lines.append(
            f"{format_timestamp(segment.start)} --> {format_timestamp(segment.end)}"
        )
        lines.append(segment.text.strip())
        lines.append("")
    destination.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")


def write_vtt(segments: Sequence[SegmentRecord], destination: Path) -> None:
    lines = ["WEBVTT", ""]
    for segment in segments:
        lines.append(
            f"{format_timestamp(segment.start, srt_style=False)} --> "
            f"{format_timestamp(segment.end, srt_style=False)}"
        )
        lines.append(segment.text.strip())
        lines.append("")
    destination.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")


def write_txt(segments: Sequence[SegmentRecord], destination: Path) -> None:
    text = "\n".join(segment.text.strip() for segment in segments if segment.text.strip())
    destination.write_text(text + ("\n" if text else ""), encoding="utf-8")


def write_json(
    segments: Sequence[SegmentRecord],
    destination: Path,
    source: Path,
    backend: str,
    model_name: str,
    language: str | None,
    task: str,
) -> None:
    payload = {
        "source": str(source),
        "backend": backend,
        "model": model_name,
        "language": language,
        "task": task,
        "segments": [asdict(segment) for segment in segments],
    }
    destination.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def target_base_path(video_path: Path, output_dir: Path | None) -> Path:
    stem = video_path.stem
    if video_path.suffix.lower() == ".srt" and stem.lower().endswith(".zh"):
        stem = stem[:-3]

    if output_dir is None:
        return video_path.with_name(stem)
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir / stem


def should_run_name_quality_check(language: str | None, task: str) -> bool:
    if task != "transcribe":
        return False
    if not language:
        return False
    lowered = language.lower()
    return lowered == "zh" or lowered.startswith("zh-")


def iter_glossary_candidates(video_path: Path) -> Iterable[Path]:
    current = video_path.parent.resolve()
    seen: set[Path] = set()
    while True:
        candidate = current / GLOSSARY_FILE_NAME
        if candidate not in seen:
            seen.add(candidate)
            yield candidate
        if current.parent == current:
            break
        current = current.parent


def load_series_glossary(video_path: Path) -> tuple[dict[str, str], Path | None]:
    for candidate in iter_glossary_candidates(video_path):
        if not candidate.exists():
            continue
        try:
            data = json.loads(candidate.read_text(encoding="utf-8-sig"))
        except Exception:
            return {}, candidate
        if isinstance(data, dict):
            return {str(key): str(value) for key, value in data.items()}, candidate
        return {}, candidate
    return {}, None


def canonical_glossary_path(video_path: Path, existing_path: Path | None) -> Path:
    if existing_path is not None:
        return existing_path
    return video_path.parent / GLOSSARY_FILE_NAME


def strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFD", text)
    return "".join(char for char in normalized if unicodedata.category(char) != "Mn")


def normalize_name_key(text: str) -> str:
    return re.sub(r"\s+", " ", strip_accents(text).lower()).strip()


# Pinyin pattern to detect untranslated romanized Chinese
PINYIN_SYLLABLE_RE = re.compile(
    r"\b(?:zh|ch|sh|[bpmfdtnlgkhjqxryczs])?(?:a|e|i|o|u|ü|ai|ei|ui|ao|ou|iu|ie|üe|er|an|en|in|un|ün|ang|eng|ing|ong|ia|ua|uo|iao|iou|uai|uei|uan|uen|üan|ün|iang|uang|ueng|iong|uong)(?:ng|n)?(?:h)?[1-4]?\b",
    re.IGNORECASE,
)


def is_likely_cn_name(token: str) -> bool:
    if not token or token in CN_NAME_STOPWORDS:
        return False
    if len(token) < 2 or len(token) > 4:
        return False
    return True


def is_likely_vi_name(token: str) -> bool:
    token = re.sub(r"\s+", " ", token).strip()
    if not token or token in VI_NAME_STOPWORDS:
        return False
    parts = token.split()
    if not parts or len(parts) > 3:
        return False
    if any(len(part) <= 1 for part in parts):
        return False
    return True


def extract_cn_names(text: str) -> list[str]:
    names: list[str] = []
    for token in CN_NAME_RE.findall(text):
        if is_likely_cn_name(token) and token not in names:
            names.append(token)
    return names


def extract_vi_names(text: str) -> list[str]:
    names: list[str] = []
    for token in VI_NAME_RE.findall(text):
        candidate = re.sub(r"\s+", " ", token).strip()
        if is_likely_vi_name(candidate) and candidate not in names:
            names.append(candidate)
    return names


def source_name_distance(left: str, right: str) -> int:
    if len(left) != len(right):
        return max(len(left), len(right))
    return sum(1 for a, b in zip(left, right) if a != b)


def iter_aligned_lines(
    source_segments: Sequence[SegmentRecord],
    translated_segments: Sequence[SegmentRecord],
) -> Iterable[tuple[str, str]]:
    for source_segment, translated_segment in zip(source_segments, translated_segments):
        source_lines = source_segment.text.splitlines() or [source_segment.text]
        translated_lines = translated_segment.text.splitlines() or [translated_segment.text]
        for source_line, translated_line in zip(source_lines, translated_lines):
            yield source_line.strip(), translated_line.strip()


def collect_intro_glossary_pairs(
    source_segments: Sequence[SegmentRecord],
    translated_segments: Sequence[SegmentRecord],
) -> dict[str, str]:
    learned: dict[str, str] = {}
    for segment_index, (source_segment, translated_segment) in enumerate(zip(source_segments, translated_segments), start=1):
        if segment_index > INTRO_SCAN_SEGMENT_LIMIT and source_segment.start > INTRO_SCAN_SECONDS_LIMIT:
            break
        source_lines = source_segment.text.splitlines() or [source_segment.text]
        translated_lines = translated_segment.text.splitlines() or [translated_segment.text]
        for source_line, translated_line in zip(source_lines, translated_lines):
            source_name = None
            translated_name = None
            for pattern in CN_INTRO_PATTERNS:
                match = pattern.search(source_line)
                if match:
                    candidate = match.group(1).strip()
                    if is_likely_cn_name(candidate):
                        source_name = candidate
                        break
            if source_name is None:
                continue
            for pattern in VI_INTRO_PATTERNS:
                match = pattern.search(translated_line)
                if match:
                    candidate = re.sub(r"\s+", " ", match.group(1)).strip()
                    if is_likely_vi_name(candidate):
                        translated_name = candidate
                        break
            if translated_name is not None and source_name not in learned:
                learned[source_name] = translated_name
    return learned


def build_source_alias_glossary(
    source_segments: Sequence[SegmentRecord],
    glossary: dict[str, str],
) -> dict[str, str]:
    """Find OCR/variant spellings of known CN names and map them to the correct target.

    Allows up to 1 character difference for 2-3 char names, and up to 2 for 4-char names.
    """
    learned: dict[str, str] = {}
    if not glossary:
        return learned

    known_items = list(glossary.items())
    for source_segment in source_segments:
        for candidate in extract_cn_names(source_segment.text):
            if candidate in glossary or candidate in learned:
                continue
            for known_source, target_name in known_items:
                if len(candidate) != len(known_source):
                    continue
                distance = source_name_distance(candidate, known_source)
                max_allowed = 2 if len(candidate) >= 4 else 1
                if distance <= max_allowed:
                    learned[candidate] = target_name
                    break
    return learned


def _name_first_word_key(name: str) -> str:
    """Return accent-stripped lowercase first word for fuzzy matching."""
    return normalize_name_key(name.split()[0])


def discover_target_alias_replacements(
    source_segments: Sequence[SegmentRecord],
    translated_segments: Sequence[SegmentRecord],
    glossary: dict[str, str],
) -> dict[str, str]:
    """Find alias translations in output that deviate from the glossary and build a fix map.

    Uses both exact and first-word-normalized matching to be robust against
    accent/capitalization variants.
    """
    target_aliases: dict[str, str] = {}
    # Build normalized key -> canonical name lookup for fast fuzzy comparison
    canonical_key_map: dict[str, str] = {
        normalize_name_key(v): v for v in glossary.values()
    }

    for source_line, translated_line in iter_aligned_lines(source_segments, translated_segments):
        source_names = [name for name in extract_cn_names(source_line) if name in glossary]
        expected_targets = {glossary[name] for name in source_names}
        if len(expected_targets) != 1:
            continue

        expected_target = next(iter(expected_targets))
        expected_key = normalize_name_key(expected_target)
        translated_names = extract_vi_names(translated_line)
        deviations = [
            name for name in translated_names
            if normalize_name_key(name) != expected_key
        ]
        if not deviations:
            continue

        # Exact single deviation
        if len(deviations) == 1:
            alias = deviations[0]
            # Make sure the alias isn't actually a different canonical glossary name
            alias_key = normalize_name_key(alias)
            if alias_key not in canonical_key_map or canonical_key_map[alias_key] == expected_target:
                target_aliases.setdefault(alias, expected_target)
            continue

        # Multiple deviations: try to narrow by first-word match
        expected_first_key = _name_first_word_key(expected_target)
        narrowed = [name for name in deviations if _name_first_word_key(name) == expected_first_key]
        if len(narrowed) == 1:
            alias = narrowed[0]
            alias_key = normalize_name_key(alias)
            if alias_key not in canonical_key_map or canonical_key_map[alias_key] == expected_target:
                target_aliases.setdefault(alias, expected_target)

    return target_aliases


def persist_series_glossary(path: Path, glossary: dict[str, str]) -> None:
    ordered = {source: glossary[source] for source in sorted(glossary)}
    path.write_text(
        json.dumps(ordered, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def learn_series_glossary(
    *,
    video_path: Path,
    source_segments: Sequence[SegmentRecord],
    translated_segments: Sequence[SegmentRecord],
    existing_glossary: dict[str, str],
    existing_glossary_path: Path | None,
) -> GlossaryLearningResult:
    glossary = dict(existing_glossary)
    learned_entries: dict[str, str] = {}

    intro_pairs = collect_intro_glossary_pairs(source_segments, translated_segments)
    for source_name, target_name in intro_pairs.items():
        if source_name not in glossary:
            glossary[source_name] = target_name
            learned_entries[source_name] = target_name

    alias_pairs = build_source_alias_glossary(source_segments, glossary)
    for source_name, target_name in alias_pairs.items():
        if source_name not in glossary:
            glossary[source_name] = target_name
            learned_entries[source_name] = target_name

    target_aliases = discover_target_alias_replacements(source_segments, translated_segments, glossary)
    updated_segments, target_alias_replacements = apply_segment_text_replacements(
        translated_segments,
        target_aliases,
    )

    glossary_path = canonical_glossary_path(video_path, existing_glossary_path)
    if learned_entries or not glossary_path.exists():
        persist_series_glossary(glossary_path, glossary)

    return GlossaryLearningResult(
        glossary=glossary,
        glossary_path=glossary_path,
        learned_entries=learned_entries,
        target_alias_replacements=target_alias_replacements,
        translated_segments=updated_segments,
    )


def normalize_segments_for_export(
    segments: Sequence[SegmentRecord],
    *,
    video_path: Path,
    language: str | None,
    task: str,
) -> QualityCheckResult:
    if not should_run_name_quality_check(language, task):
        return QualityCheckResult(list(segments), {}, {}, None)

    glossary, glossary_path = load_series_glossary(video_path)
    replacements: dict[tuple[str, str], int] = {}
    normalized_segments: list[SegmentRecord] = []

    for segment in segments:
        text = segment.text
        for source, target in NAME_NORMALIZATION_RULES.items():
            count = text.count(source)
            if count:
                text = text.replace(source, target)
                replacements[(source, target)] = replacements.get((source, target), 0) + count
        normalized_segments.append(
            SegmentRecord(start=segment.start, end=segment.end, text=text)
        )

    return QualityCheckResult(normalized_segments, replacements, glossary, glossary_path)


def build_quality_summary(result: QualityCheckResult, glossary: dict[str, str]) -> str | None:
    if not result.replacements:
        return None

    parts: list[str] = []
    for (source, target), count in sorted(result.replacements.items()):
        translated = glossary.get(target)
        if translated:
            parts.append(f"{source}->{target} ({translated}) x{count}")
        else:
            parts.append(f"{source}->{target} x{count}")
    return "; ".join(parts)


def build_translation_config(args: argparse.Namespace) -> TranslationConfig | None:
    target_language = getattr(args, "translate_to", None)
    if not should_translate_output(args) or not target_language:
        return None

    dotenv_config = load_dotenv_config(SCRIPT_DIR / ".env")
    api_key = (
        getattr(args, "translation_api_key", None)
        or dotenv_config.get("api_key", "")
        or os.environ.get("XAI_API_KEY", "")
        or dotenv_config.get("openai_api_key", "")
        or os.environ.get("OPENAI_API_KEY", "")
    ).strip()
    if not api_key:
        raise SubtitleError(
            "Missing translation API key. Set it in the GUI, pass --translation-api-key, "
            "or define XAI_API_KEY / OPENAI_API_KEY."
        )

    configured_model = (
        getattr(args, "translation_model", None)
        or dotenv_config.get("model", "")
        or DEFAULT_TRANSLATION_MODEL
    )
    configured_endpoint = (
        getattr(args, "translation_base_url", None)
        or dotenv_config.get("endpoint", "")
        or DEFAULT_TRANSLATION_BASE_URL
    )
    configured_reasoning_effort = str(
        getattr(args, "translation_reasoning_effort", None) or ""
    ).strip().lower()
    if configured_reasoning_effort in {"", "off", "tat", "none"}:
        configured_reasoning_effort = ""

    model_name = str(configured_model).strip()
    reasoning_effort = configured_reasoning_effort if model_name.startswith("grok-3-mini") else ""

    return TranslationConfig(
        provider=getattr(args, "translation_provider", "xai"),
        target_language=target_language.strip(),
        api_key=api_key,
        base_url=str(configured_endpoint).strip(),
        model=model_name,
        reasoning_effort=reasoning_effort or None,
        batch_size=max(1, int(getattr(args, "translation_batch_size", DEFAULT_TRANSLATION_BATCH_SIZE))),
    )


def chunk_segments(segments: Sequence[SegmentRecord], batch_size: int) -> Iterable[list[SegmentRecord]]:
    batch: list[SegmentRecord] = []
    for segment in segments:
        batch.append(segment)
        if len(batch) >= batch_size:
            yield batch
            batch = []
    if batch:
        yield batch


def estimate_translation_segment_cost(segment: SegmentRecord) -> int:
    return len(segment.text) + (segment.text.count("\n") * 12) + 24


def chunk_translation_segments(
    segments: Sequence[SegmentRecord],
    batch_size: int,
    *,
    max_characters: int = DEFAULT_TRANSLATION_BATCH_CHAR_LIMIT,
) -> Iterable[list[SegmentRecord]]:
    batch: list[SegmentRecord] = []
    current_cost = 0

    for segment in segments:
        segment_cost = estimate_translation_segment_cost(segment)
        exceeds_batch_count = len(batch) >= batch_size
        exceeds_char_budget = batch and current_cost + segment_cost > max_characters
        if exceeds_batch_count or exceeds_char_budget:
            yield batch
            batch = []
            current_cost = 0

        batch.append(segment)
        current_cost += segment_cost

    if batch:
        yield batch


def parse_json_object(text: str) -> dict:
    def try_json(candidate: str) -> dict | None:
        try:
            parsed_obj = json.loads(candidate)
        except json.JSONDecodeError:
            return None
        return parsed_obj if isinstance(parsed_obj, dict) else None

    def sanitize_json(candidate: str) -> str:
        sanitized = candidate.replace("\r", " ").replace("\x00", " ")
        sanitized = re.sub(r"[\x01-\x08\x0b\x0c\x0e-\x1f]", " ", sanitized)
        sanitized = re.sub(r",\s*([}\]])", r"\1", sanitized)
        sanitized = re.sub(r'([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)', r'\1"\2"\3', sanitized)
        return sanitized

    def try_literal_eval(candidate: str) -> dict | None:
        try:
            parsed_obj = ast.literal_eval(candidate)
        except Exception:
            return None
        return parsed_obj if isinstance(parsed_obj, dict) else None

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = text[start : end + 1]
        parsed = try_json(candidate)
        if parsed is not None:
            return parsed

        sanitized = sanitize_json(candidate)
        parsed = try_json(sanitized)
        if parsed is not None:
            return parsed

        parsed = try_literal_eval(sanitized)
        if parsed is not None:
            return parsed

        try:
            json.loads(candidate)
        except json.JSONDecodeError as exc:
            raise SubtitleError(f"Translation response was not valid JSON: {exc}") from exc
    raise SubtitleError("Translation response was not valid JSON.")


def decode_http_json_response(raw: bytes, headers=None) -> dict:
    charsets: list[str] = []
    if headers is not None:
        try:
            charset = headers.get_content_charset()
        except Exception:  # noqa: BLE001
            charset = None
        if charset:
            charsets.append(str(charset).strip())
    charsets.extend(["utf-8", "utf-8-sig"])

    last_error: Exception | None = None
    for charset in charsets:
        try:
            return json.loads(raw.decode(charset))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            last_error = exc

    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        last_error = exc

    raise SubtitleError(f"Translation API response could not be decoded as JSON: {last_error}")


def strip_json_wrapper(raw: str) -> str:
    raw = raw.strip()
    match = JSON_BLOCK_RE.fullmatch(raw)
    if match:
        return match.group(1).strip()
    return raw


def build_glossary_prompt(glossary: dict[str, str]) -> str:
    if not glossary:
        return "(khong co glossary)"
    lines = [f"{source} => {target}" for source, target in sorted(glossary.items())]
    return "\n".join(lines)


def build_prescan_system_prompt() -> str:
    return (
        "Ban la tham tu phan tich kich ban phim cuong tuong/he thong Trung Quoc.\n"
        "Nhiem vu: Doc doan van ban subtitle tieng Trung va tra ve JSON voi cac truong:\n"
        "  - characters: Object map ten Trung -> ten Han-Viet (vi du: \"江三\" -> \"Giang Tam\")\n"
        "  - items: Object map ten vat pham/to chuc/ky thuat -> ban dich giu nguyen (vi du: \"S147\" -> \"S147\")\n"
        "  - pronouns: Object map ten nhan vat -> object { self: 'toi/ta/ta/...', other: 'cau/ngươi/...' }\n"
        "\n"
        "Quy tac:\n"
        "1. Chi liet ke thuc the thuc su xuat hien trong van ban.\n"
        "2. Ten Han-Viet phai ngan gon, tu nhien, de nghe, phu hop phim cuong tuong.\n"
        "3. Tra ve CHI MOT JSON hop le, khong co text ngoai JSON.\n"
        "4. Format:\n"
        "{\n"
        '  "characters": { "\\u6c5f\\u4e09": "Giang Tam" },\n'
        '  "items": { "S147": "S147" },\n'
        '  "pronouns": { "Giang Tam": { "self": "ta", "other": "nguoi" } }\n'
        "}"
    )


def build_auto_initial_prompt_from_segments(
    segments: Sequence["SegmentRecord"],
) -> str:
    """Scan the first AUTO_PROMPT_SEGMENT_LIMIT segments and collect likely Chinese
    proper nouns (2-4 characters, not stopwords) to use as Whisper initial_prompt.

    Returns a comma-joined string of unique candidates, or empty string if none.
    This is used automatically when the user leaves Initial Prompt blank.
    """
    seen: set[str] = set()
    candidates: list[str] = []
    limit = min(AUTO_PROMPT_SEGMENT_LIMIT, len(segments))

    for segment in segments[:limit]:
        for token in CN_NAME_RE.findall(segment.text):
            if is_likely_cn_name(token) and token not in seen:
                seen.add(token)
                candidates.append(token)
                if len(candidates) >= AUTO_PROMPT_MAX_TERMS:
                    break
        if len(candidates) >= AUTO_PROMPT_MAX_TERMS:
            break

    return ", ".join(candidates)


def _build_prescan_sample_text(segments: Sequence[SegmentRecord]) -> str:
    """Lay 30 dong dau + 30 dong giua + 20 dong cuoi subtitle.

    Dong cuoi giup bat nhan vat xuat hien muon trong phim.
    Tong ~80 dong, gioi han PRESCAN_SAMPLE_CHAR_LIMIT ky tu.
    """
    all_lines: list[str] = []
    for seg in segments:
        for line in seg.text.splitlines():
            line = line.strip()
            if line:
                all_lines.append(line)

    head = all_lines[:PRESCAN_HEAD_LINES]
    mid_start = max(PRESCAN_HEAD_LINES, len(all_lines) // 2 - PRESCAN_MID_LINES // 2)
    mid = all_lines[mid_start: mid_start + PRESCAN_MID_LINES]
    tail = all_lines[-PRESCAN_TAIL_LINES:] if len(all_lines) > PRESCAN_HEAD_LINES + PRESCAN_MID_LINES + PRESCAN_TAIL_LINES else []

    # Dedup: don't send same lines twice if file is short
    seen = set(head)
    combined = list(head)
    for line in mid:
        if line not in seen:
            seen.add(line)
            combined.append(line)
    for line in tail:
        if line not in seen:
            seen.add(line)
            combined.append(line)
    return "\n".join(combined)[:PRESCAN_SAMPLE_CHAR_LIMIT]


def _format_prescan_table(
    characters: dict[str, str],
    items_map: dict[str, str],
) -> str:
    """Tao bang hien thi ket qua Pre-scan Grok de in ra log."""
    parts: list[str] = []
    if characters:
        char_str = " | ".join(f"{cn} -> {vi}" for cn, vi in sorted(characters.items()))
        parts.append(f"[NHAN VAT]: {char_str}")
    if items_map:
        item_str = " | ".join(f"{cn} -> {vi}" for cn, vi in sorted(items_map.items()))
        parts.append(f"[VAT PHAM / KY THUAT]: {item_str}")
    if not parts:
        return "[Pre-scan]: Khong tim thay thuc the nao dang ke."
    return "\n".join(parts)


def generate_pre_scan_glossary(
    segments: Sequence[SegmentRecord],
    *,
    config: TranslationConfig,
    existing_glossary: dict[str, str],
    progress_callback: ProgressCallback | None = None,
) -> dict[str, str]:
    """Pre-scan Agent: gui 30+30+20 dong cua subtitle len Grok-4.20 de
    tu dong phat hien ten nhan vat, vat pham, ky thuat truoc khi dich.

    Tiet kiem token: chi gui ~60 dong thay vi toan bo file.
    Returns a merged glossary dict (CN -> VI) combining existing entries with
    newly discovered ones.
    """
    total = len(segments)
    if total < PRESCAN_MIN_SEGMENTS:
        return dict(existing_glossary)

    raw_text = _build_prescan_sample_text(segments)
    if not raw_text:
        return dict(existing_glossary)

    emit_progress(
        progress_callback,
        "prescan",
        86,
        f"[Buoc 2/3] Grok-3 dang quet {PRESCAN_HEAD_LINES}+{PRESCAN_MID_LINES}+{PRESCAN_TAIL_LINES} dong ({total} segment)...",
    )

    payload = {
        "model": config.model,
        "temperature": 0.05,
        "messages": [
            {"role": "system", "content": build_prescan_system_prompt()},
            {
                "role": "user",
                "content": (
                    f"Phan tich doan subtitle sau va tra ve JSON:\n\n{raw_text}"
                ),
            },
        ],
    }

    configured_url = config.base_url.strip()
    if not configured_url.endswith("/chat/completions"):
        configured_url = configured_url.rstrip("/") + "/chat/completions"

    request = urllib.request.Request(
        configured_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": DEFAULT_USER_AGENT,
            "Origin": "https://console.x.ai",
            "Referer": "https://console.x.ai/",
        },
        method="POST",
    )

    merged = dict(existing_glossary)
    try:
        for attempt in range(1, DEFAULT_TRANSLATION_MAX_RETRIES + 1):
            try:
                with urllib.request.urlopen(request, timeout=config.timeout_seconds) as resp:
                    body = decode_http_json_response(resp.read(), resp.headers)
                content = body["choices"][0]["message"]["content"]
                parsed = parse_json_object(strip_json_wrapper(content))

                # Merge characters into glossary
                new_characters: dict[str, str] = {}
                characters = parsed.get("characters", {})
                if isinstance(characters, dict):
                    for cn_name, vi_name in characters.items():
                        cn_name = str(cn_name).strip()
                        vi_name = str(vi_name).strip()
                        if cn_name and vi_name and cn_name not in merged:
                            merged[cn_name] = vi_name
                            new_characters[cn_name] = vi_name

                # Merge items into glossary
                new_items: dict[str, str] = {}
                items_map = parsed.get("items", {})
                if isinstance(items_map, dict):
                    for cn_term, vi_term in items_map.items():
                        cn_term = str(cn_term).strip()
                        vi_term = str(vi_term).strip()
                        if cn_term and vi_term and cn_term not in merged:
                            merged[cn_term] = vi_term
                            new_items[cn_term] = vi_term

                # Emit the pretty table to the log
                table_msg = _format_prescan_table(new_characters, new_items)
                learned_count = len(new_characters) + len(new_items)
                print(f"[prescan] {table_msg}")
                emit_progress(
                    progress_callback,
                    "prescan_table",
                    87,
                    table_msg,
                )
                emit_progress(
                    progress_callback,
                    "prescan_done",
                    87,
                    f"[Buoc 2/3] Pre-scan hoan tat: phat hien {learned_count} thuc the moi.",
                )
                return merged

            except urllib.error.HTTPError as exc:
                if attempt < DEFAULT_TRANSLATION_MAX_RETRIES and should_retry_translation_http_error(exc):
                    wait = calculate_retry_delay(attempt, http_exc=exc)
                    print(f"[warn] Pre-scan API HTTP {exc.code}. Doi {wait:.0f}s (lan {attempt})...")
                    time.sleep(wait)
                    continue
                raise SubtitleError(f"Pre-scan API HTTP {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < DEFAULT_TRANSLATION_MAX_RETRIES:
                    wait = calculate_retry_delay(attempt)
                    print(f"[warn] Pre-scan network error. Doi {wait:.0f}s (lan {attempt})...")
                    time.sleep(wait)
                    continue
                raise SubtitleError(f"Pre-scan API network error: {exc}") from exc

    except Exception as exc:  # noqa: BLE001
        print(f"[warn] Pre-scan agent khong hoat dong, bo qua: {exc}")
        emit_progress(
            progress_callback,
            "prescan_warn",
            87,
            f"[!] Pre-scan gap loi (dung glossary hien tai): {exc}",
        )

    return merged


def build_translation_items(batch: Sequence[SegmentRecord]) -> list[TranslationItem]:
    items: list[TranslationItem] = []
    for index, segment in enumerate(batch, start=1):
        lines = [line.strip() for line in segment.text.splitlines()]
        if not lines:
            lines = [segment.text.strip()]
        items.append(TranslationItem(index=str(index), lines=lines))
    return items


def compact_lines(lines: Sequence[str]) -> list[str]:
    compacted = [re.sub(r"\s+", " ", line).strip() for line in lines]
    return [line for line in compacted if line]


def build_reference_pair(
    source_segment: SegmentRecord,
    translated_lines: Sequence[str],
) -> TranslationReferencePair | None:
    source_lines = compact_lines(source_segment.text.splitlines() or [source_segment.text])
    target_lines = compact_lines(translated_lines)
    if not source_lines or not target_lines:
        return None
    return TranslationReferencePair(source_lines=source_lines, translated_lines=target_lines)


def trim_reference_pairs(
    pairs: Sequence[TranslationReferencePair],
    *,
    max_pairs: int = DEFAULT_TRANSLATION_REFERENCE_PAIR_LIMIT,
    max_characters: int = DEFAULT_TRANSLATION_REFERENCE_CHAR_LIMIT,
) -> list[TranslationReferencePair]:
    kept: list[TranslationReferencePair] = []
    current_cost = 0
    for pair in reversed(list(pairs)):
        pair_cost = (
            sum(len(line) for line in pair.source_lines)
            + sum(len(line) for line in pair.translated_lines)
            + 24
        )
        if kept and (len(kept) >= max_pairs or current_cost + pair_cost > max_characters):
            break
        kept.append(pair)
        current_cost += pair_cost
    kept.reverse()
    return kept


def build_neighbor_reference_pairs(
    source_segments: Sequence[SegmentRecord],
    translated_segments: Sequence[SegmentRecord],
    focus_indices: Sequence[int],
) -> list[TranslationReferencePair]:
    focus_set = set(focus_indices)
    ordered_indices: list[int] = []
    for focus_index in focus_indices:
        for candidate in range(max(1, focus_index - 2), min(len(source_segments), focus_index + 2) + 1):
            if candidate in focus_set:
                continue
            if candidate not in ordered_indices:
                ordered_indices.append(candidate)

    pairs: list[TranslationReferencePair] = []
    for candidate in ordered_indices:
        pair = build_reference_pair(
            source_segments[candidate - 1],
            translated_segments[candidate - 1].text.splitlines() or [translated_segments[candidate - 1].text],
        )
        if pair is not None:
            pairs.append(pair)
    return trim_reference_pairs(pairs)


def load_series_reference_pairs(video_path: Path) -> list[TranslationReferencePair]:
    current_output_name = f"{target_base_path(video_path, None).name}.vi.srt"
    candidate_pairs: list[tuple[float, Path, Path]] = []
    for translated_path in video_path.parent.glob("*.vi.srt"):
        if translated_path.name.lower() == current_output_name.lower():
            continue
        source_name = translated_path.name[:-7] + ".srt"
        source_path = translated_path.with_name(source_name)
        if not source_path.exists():
            continue
        try:
            stamp = translated_path.stat().st_mtime
        except OSError:
            stamp = 0.0
        candidate_pairs.append((stamp, source_path, translated_path))

    reference_pairs: list[TranslationReferencePair] = []
    for _, source_path, translated_path in sorted(candidate_pairs, key=lambda item: item[0], reverse=True)[:2]:
        source_segments = parse_srt_segments(source_path)
        translated_segments = parse_srt_segments(translated_path)
        local_pairs: list[TranslationReferencePair] = []
        for source_segment, translated_segment in zip(source_segments[-6:], translated_segments[-6:]):
            pair = build_reference_pair(
                source_segment,
                translated_segment.text.splitlines() or [translated_segment.text],
            )
            if pair is not None:
                local_pairs.append(pair)
        reference_pairs.extend(local_pairs)
    return trim_reference_pairs(reference_pairs)


def build_translation_system_prompt(target_language: str = "vi") -> str:
    return (
        "Ban la bien dich phu de Trung -> Viet chuyen nghiep.\n"
        "\n"
        "=== RANG BUOC BAT BUOC ===\n"
        "1. Ten nhan vat: neu da co trong existing_glossary, PHAI dung CHINH XAC ten do. Neu chua co, dat ten Han-Viet ngan gon, tu nhien, nhat quan trong toan response.\n"
        "2. Tuyet doi KHONG phien am pinyin. Khong de sot chu Han, pinyin hay ky tu Trung.\n"
        "3. Uu tien SAT NGHIA. Khong them thong tin, khong tu dien giai them, khong kịch tinh hoa, khong viet mau me hon ban goc.\n"
        "4. Neu cau nguon nghe loi/OCR, chi sua toi thieu de cau co nghia; khong tu suy dien xa.\n"
        "5. Van phong tu nhien, de nghe, dung chat phu de phim, nhung khong duoc doi nghia goc.\n"
        "6. Giu nguyen so luong item. Ben trong moi item duoc phep xuong dong lai cho de doc.\n"
        "7. Giu nguyen ngu dieu, sac thai, cach xung ho nhat quan cua tung nhan vat.\n"
        "8. Day la series dai tap: uu tien tinh nhat quan ten va thuat ngu xuyen suot.\n"
        "9. Neu co recent_reference_pairs: noi theo ten, thuat ngu, xung ho da xac lap.\n"
        "10. Giu dung gioi tinh. Neu nguon la 'ta/co ay/nu/girl' thi khong duoc dich thanh 'anh ay/ong ay'. Neu nguon la 'ta/anh ay/nam/boy' thi khong duoc dich thanh 'co ay/ba ay'. Neu nguon mo ho, uu tien cach xung ho trung tinh.\n"
        "11. Neu co review_focus: sua chinh xac cac loi duoc neu, khong lap lai loi cu.\n"
        "12. Neu khong chac, chon cach dich don gian, sat nghia, an toan; khong sang tac them.\n"
        "13. Khong bien cum tu thong thuong thanh thanh ngu/vi von la. Khong duoc tu y dich lech thanh cac cum nghe kieu 'nam bac', 'thien dia', 'giang ho' neu nguon khong co nghia do.\n"
        "14. Uu tien danh tu thong thuong dung nghia den. Vi du do an, vat dung, hanh dong, huong di... thi dich dung vat/hanh dong do, khong my hoa.\n"
        "15. Voi quan he than toc, phai dich dung nghia: 外甥=chau trai ben chi/em gai, 外甥女=chau gai ben chi/em gai, 侄子=chau trai ben anh/em trai, 侄女=chau gai ben anh/em trai. Tuyet doi khong de sot ky tu Han trong cac tu nay.\n"
        "\n"
        "=== OUTPUT ===\n"
        "Tra ve JSON hop le DUY NHAT (khong co text ngoai JSON):\n"
        "{\n"
        '  "items": [\n'
        '    { "index": "1", "lines": ["dong 1", "dong 2"] }\n'
        "  ]\n"
        "}"
    )


def validate_srt_timestamps(segments: Sequence[SegmentRecord]) -> list[int]:
    """Return 1-based indices of segments whose start/end timestamps would
    produce a malformed SRT timestamp string (should never happen with our
    float-based pipeline, but acts as a final safety net)."""
    bad: list[int] = []
    for idx, seg in enumerate(segments, start=1):
        ts_start = format_timestamp(seg.start)
        ts_end = format_timestamp(seg.end)
        if not TIMESTAMP_RE.fullmatch(ts_start) or not TIMESTAMP_RE.fullmatch(ts_end):
            bad.append(idx)
    return bad


def build_translation_user_prompt(
    batch: Sequence[SegmentRecord],
    glossary: dict[str, str],
    *,
    reference_pairs: Sequence[TranslationReferencePair] | None = None,
    review_notes: Sequence[str] | None = None,
) -> str:
    payload = {
        "task": "Dich cac item subtitle sang tieng Viet. Giu dung so item, nhung duoc phep xuong dong lai trong tung item cho de doc va de len video.",
        "translation_priority": [
            "sat nghia truoc",
            "dung ten rieng va thuat ngu",
            "dung xung ho va gioi tinh",
            "khong my hoa, khong tu y doi nghia",
        ],
        "existing_glossary": glossary,
        "items": [
            {"index": item.index, "lines": item.lines}
            for item in build_translation_items(batch)
        ],
    }
    if reference_pairs:
        payload["recent_reference_pairs"] = [
            {
                "source_lines": pair.source_lines,
                "translated_lines": pair.translated_lines,
            }
            for pair in reference_pairs
        ]
    if review_notes:
        payload["review_focus"] = list(review_notes)
    return json.dumps(payload, ensure_ascii=False, indent=2)


def calculate_retry_delay(
    attempt: int,
    *,
    base_delay: float = DEFAULT_TRANSLATION_RETRY_BASE_DELAY,
    max_delay: float = DEFAULT_TRANSLATION_RETRY_MAX_DELAY,
    http_exc: urllib.error.HTTPError | None = None,
) -> float:
    """Exponential backoff with jitter, respecting Retry-After header when present.

    Pattern: base_delay * 2^(attempt-1) + random_jitter(0..base_delay)
    Attempt 1 → ~3-6s, attempt 2 → ~6-9s, attempt 3 → ~12-15s, capped at 90s.
    If the server sends Retry-After, honour that value (+ small jitter).
    """
    # Check Retry-After header from HTTP 429/503 responses
    if http_exc is not None:
        retry_after = None
        try:
            retry_after = http_exc.headers.get("Retry-After")
        except Exception:  # noqa: BLE001
            pass
        if retry_after is not None:
            try:
                server_wait = float(retry_after)
                # Add small jitter so parallel clients don't all retry at once
                return min(max_delay, server_wait + random.uniform(0.5, 2.0))
            except (ValueError, TypeError):
                pass

    delay = base_delay * (2 ** (attempt - 1)) + random.uniform(0, base_delay)
    return min(max_delay, delay)


def should_retry_translation_http_error(exc: urllib.error.HTTPError) -> bool:
    return exc.code in {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524}


def should_retry_translation_network_error(exc: BaseException) -> bool:
    if isinstance(exc, (http.client.RemoteDisconnected, TimeoutError, ConnectionError, OSError)):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, (http.client.RemoteDisconnected, TimeoutError, ConnectionError, OSError)):
            return True
    message = str(exc).lower()
    retry_markers = (
        "remote end closed connection without response",
        "timed out",
        "timeout",
        "connection reset",
        "connection aborted",
        "temporarily unavailable",
        "connection refused",
        "connection was closed",
    )
    return any(marker in message for marker in retry_markers)


def request_translation(
    *,
    config: TranslationConfig,
    glossary: dict[str, str],
    batch: Sequence[SegmentRecord],
    reference_pairs: Sequence[TranslationReferencePair] | None = None,
    review_notes: Sequence[str] | None = None,
    progress_callback: ProgressCallback | None = None,
) -> list[TranslationItem]:
    payload = {
        "model": config.model,
        "temperature": 0.0,
        "response_format": TRANSLATION_RESPONSE_FORMAT,
        "messages": [
            {"role": "system", "content": build_translation_system_prompt(config.target_language)},
            {
                "role": "user",
                "content": build_translation_user_prompt(
                    batch=batch,
                    glossary=glossary,
                    reference_pairs=reference_pairs,
                    review_notes=review_notes,
                ),
            },
        ],
    }
    if config.reasoning_effort:
        payload["reasoning_effort"] = config.reasoning_effort
    configured_url = config.base_url.strip()
    if configured_url.endswith("/chat/completions"):
        url = configured_url
    else:
        url = configured_url.rstrip("/") + "/chat/completions"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": DEFAULT_USER_AGENT,
            "Origin": "https://console.x.ai",
            "Referer": "https://console.x.ai/",
        },
        method="POST",
    )
    last_error: BaseException | None = None
    for attempt in range(1, DEFAULT_TRANSLATION_MAX_RETRIES + 1):
        try:
            with urllib.request.urlopen(request, timeout=config.timeout_seconds) as response:
                body = decode_http_json_response(response.read(), response.headers)
            try:
                content = body["choices"][0]["message"]["content"]
            except Exception as exc:  # noqa: BLE001
                raise SubtitleError("Translation API response was missing message content.") from exc

            parsed = parse_json_object(strip_json_wrapper(content))
            items = parsed.get("items")
            if not isinstance(items, list):
                raise SubtitleError("Translation API JSON did not contain an 'items' list.")
            if len(items) != len(batch):
                raise SubtitleError(
                    f"Translation API returned {len(items)} items for {len(batch)} inputs."
                )

            translated_items: list[TranslationItem] = []
            source_items = build_translation_items(batch)
            for source_item, item in zip(source_items, items):
                if not isinstance(item, dict):
                    raise SubtitleError("Translation item was not an object.")
                index = str(item.get("index", "")).strip()
                lines = item.get("lines")
                if index != source_item.index:
                    raise SubtitleError(
                        f"Translation item order changed (expected {source_item.index}, got {index})."
                    )
                if not isinstance(lines, list):
                    raise SubtitleError(f"Translation item {index} did not contain a valid lines list.")
                normalized_lines = [str(line).strip() for line in lines]
                if not normalized_lines:
                    raise SubtitleError(f"Translation item {index} did not contain any translated lines.")
                if any(not line for line in normalized_lines):
                    raise SubtitleError(f"Translation item {index} contains an empty line.")
                translated_items.append(TranslationItem(index=index, lines=normalized_lines))
            return translated_items
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code == 403 and "1010" in detail:
                raise SubtitleError(
                    "Translation API HTTP 403: error code 1010. "
                    "xAI/Cloudflare dang chan request. Hay doi API Base trong GUI thanh "
                    "'https://us-east-1.api.x.ai/v1/chat/completions' hoac dat XAI_ENDPOINT "
                    "trong file .env ben canh auto_subtitle.py."
                ) from exc
            if attempt < DEFAULT_TRANSLATION_MAX_RETRIES and should_retry_translation_http_error(exc):
                wait_seconds = calculate_retry_delay(attempt, http_exc=exc)
                msg = (
                    "[warn] Translation API HTTP "
                    f"{exc.code}. Doi {wait_seconds:.0f}s roi thu lai (lan {attempt}/{DEFAULT_TRANSLATION_MAX_RETRIES})..."
                )
                print(msg)
                emit_progress(progress_callback, "translation_retry", 90, msg)
                time.sleep(wait_seconds)
                last_error = exc
                continue
            raise SubtitleError(f"Translation API HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, http.client.RemoteDisconnected, TimeoutError, ConnectionError, OSError) as exc:
            if attempt < DEFAULT_TRANSLATION_MAX_RETRIES and should_retry_translation_network_error(exc):
                wait_seconds = calculate_retry_delay(attempt)
                msg = (
                    "[warn] Translation API ngat ket noi. "
                    f"Doi {wait_seconds:.0f}s roi thu lai (lan {attempt}/{DEFAULT_TRANSLATION_MAX_RETRIES})..."
                )
                print(msg)
                emit_progress(progress_callback, "translation_retry", 90, msg)
                time.sleep(wait_seconds)
                last_error = exc
                continue
            raise SubtitleError(f"Translation API network error: {exc}") from exc
        except SubtitleError as exc:
            message = str(exc)
            malformed_markers = (
                "Translation response was not valid JSON",
                "Translation API JSON did not contain an 'items' list.",
                "Translation API returned ",
                "Translation item ",
                "Expecting ',' delimiter",
                "unterminated string",
                "Invalid control character",
            )
            if attempt < DEFAULT_TRANSLATION_MAX_RETRIES and any(marker in message for marker in malformed_markers):
                wait_seconds = calculate_retry_delay(attempt)
                msg = (
                    "[warn] Translation API noi dung loi. "
                    f"Doi {wait_seconds:.0f}s roi thu lai (lan {attempt}/{DEFAULT_TRANSLATION_MAX_RETRIES})..."
                )
                print(msg)
                emit_progress(progress_callback, "translation_retry", 90, msg)
                time.sleep(wait_seconds)
                last_error = exc
                continue
            raise
    raise SubtitleError(str(last_error) if last_error is not None else "Translation API khong tra ve ket qua hop le.")


def _translate_single_batch(
    *,
    config: TranslationConfig,
    glossary: dict[str, str],
    batch: Sequence[SegmentRecord],
    reference_pairs: Sequence[TranslationReferencePair] | None,
    progress_callback: ProgressCallback | None,
) -> list[TranslationItem]:
    """Wrapper cho request_translation, dung voi ThreadPoolExecutor."""
    return request_translation(
        config=config,
        glossary=glossary,
        batch=batch,
        reference_pairs=reference_pairs,
        progress_callback=progress_callback,
    )


def translate_segments(
    segments: Sequence[SegmentRecord],
    *,
    video_path: Path,
    translation_config: TranslationConfig | None,
    glossary: dict[str, str],
    progress_callback: ProgressCallback | None = None,
) -> tuple[list[SegmentRecord], str | None]:
    if translation_config is None:
        return list(segments), None

    translated_segments: list[SegmentRecord] = []
    reference_pairs = load_series_reference_pairs(video_path)
    batches = list(chunk_translation_segments(segments, translation_config.batch_size))
    total_batches = max(1, len(batches))
    workers = min(MAX_CONCURRENT_TRANSLATION_WORKERS, total_batches)

    emit_progress(
        progress_callback,
        "translating",
        88,
        f"Dang dich {total_batches} lo ({len(segments)} segment) voi {workers} luong song song...",
    )

    # ── Concurrent translation: gửi tối đa 2 batch cùng lúc ─────────────────
    # Batch chẵn (0, 2, 4...) và batch lẻ (1, 3, 5...) trong cùng cặp dùng
    # chung reference_pairs từ cặp trước đó. Sau mỗi cặp xong, cập nhật
    # reference_pairs cho cặp tiếp theo.
    batch_idx = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        while batch_idx < total_batches:
            # Lấy tối đa 'workers' batch cho vòng hiện tại
            chunk_end = min(batch_idx + workers, total_batches)
            current_chunk = batches[batch_idx:chunk_end]
            current_ref = list(reference_pairs)  # snapshot for this group

            percent = 88 + int(batch_idx / total_batches * 8)
            emit_progress(
                progress_callback,
                "translating",
                percent,
                f"Dang dich phu de: lo {batch_idx + 1}-{chunk_end}/{total_batches}",
            )

            # Submit all batches in this group concurrently
            futures = [
                executor.submit(
                    _translate_single_batch,
                    config=translation_config,
                    glossary=glossary,
                    batch=batch,
                    reference_pairs=current_ref,
                    progress_callback=progress_callback,
                )
                for batch in current_chunk
            ]

            # Collect results in order
            for future, batch in zip(futures, current_chunk):
                translations = future.result()
                for segment, translated_item in zip(batch, translations):
                    translated_segments.append(
                        SegmentRecord(
                            start=segment.start,
                            end=segment.end,
                            text="\n".join(translated_item.lines),
                        )
                    )
                    pair = build_reference_pair(segment, translated_item.lines)
                    if pair is not None:
                        reference_pairs = trim_reference_pairs([*reference_pairs, pair])

            batch_idx = chunk_end

    emit_progress(
        progress_callback,
        "translated",
        96,
        f"Da dich xong phu de sang {translation_config.target_language}: {video_path.name}",
    )
    return translated_segments, translation_config.target_language


def normalize_translated_segments(
    segments: Sequence[SegmentRecord],
) -> tuple[list[SegmentRecord], dict[tuple[str, str], int]]:
    replacements: dict[tuple[str, str], int] = {}
    normalized: list[SegmentRecord] = []
    for segment in segments:
        text = segment.text
        for source, target in TARGET_NAME_NORMALIZATION_RULES.items():
            count = text.count(source)
            if count:
                text = text.replace(source, target)
                replacements[(source, target)] = replacements.get((source, target), 0) + count
        normalized.append(SegmentRecord(start=segment.start, end=segment.end, text=text))
    return normalized, replacements


def merge_replacement_counts(
    base: dict[tuple[str, str], int],
    extra: dict[tuple[str, str], int],
) -> dict[tuple[str, str], int]:
    merged = dict(base)
    for pair, count in extra.items():
        merged[pair] = merged.get(pair, 0) + count
    return merged


def apply_segment_text_replacements(
    segments: Sequence[SegmentRecord],
    rules: dict[str, str],
) -> tuple[list[SegmentRecord], dict[tuple[str, str], int]]:
    replacements: dict[tuple[str, str], int] = {}
    updated_segments: list[SegmentRecord] = []

    for segment in segments:
        text = segment.text
        for source, target in rules.items():
            count = text.count(source)
            if count:
                text = text.replace(source, target)
                replacements[(source, target)] = replacements.get((source, target), 0) + count
        updated_segments.append(
            SegmentRecord(start=segment.start, end=segment.end, text=text)
        )

    return updated_segments, replacements


# Common pinyin syllable patterns used to detect untranslated pinyin names
_PINYIN_NAME_RE = re.compile(
    r"\b[A-Z][a-z]{1,5}(?:\s+[A-Z][a-z]{1,5}){1,3}\b"
)
# Known-OK English/foreign words that look like pinyin but aren't names
_PINYIN_FALSE_POSITIVE_WORDS = {
    "Tom", "Game", "Ok", "Okay", "Yes", "No", "Hello", "Bye",
}
# Pinyin syllable inventory for stricter validation
_PINYIN_SYLLABLES = frozenset([
    "ba","bo","bi","bu","pa","po","pi","pu","ma","mo","me","mi","mu",
    "fa","fo","fu","da","de","di","du","ta","te","ti","tu","na","ne",
    "ni","nu","la","le","li","lu","lv","ga","ge","gi","gu","ka","ke",
    "ki","ku","ha","he","hi","hu","ji","ju","qi","qu","xi","xu","ya",
    "ye","yi","yo","yu","za","ze","zi","zu","ca","ce","ci","cu","sa",
    "se","si","su","zha","zhe","zhi","zhu","cha","che","chi","chu",
    "sha","she","shi","shu","re","ri","ru","er",
    "bai","ban","bang","bao","bei","ben","beng","bian","biao","bie",
    "bin","bing","cai","can","cang","cao","cen","ceng","chai","chan",
    "chang","chao","chen","cheng","chi","chong","chou","chu","chua",
    "chuai","chuan","chuang","chui","chun","chuo","ci","cong","cou",
    "cui","cun","cuo","dai","dan","dang","dao","dei","den","deng",
    "dia","dian","diao","die","ding","diu","dong","dou","duan","dui",
    "dun","duo","fai","fan","fang","fei","fen","feng","fo","fou","fu",
    "gan","gang","gao","gei","gen","geng","gong","gou","gua","guai",
    "guan","guang","gui","gun","guo","hai","han","hang","hao","hei",
    "hen","heng","hong","hou","hua","huai","huan","huang","hui","hun",
    "huo","jia","jian","jiang","jiao","jie","jin","jing","jiong","jiu",
    "juan","jun","kai","kan","kang","kao","kei","ken","keng","kong",
    "kou","kua","kuai","kuan","kuang","kui","kun","kuo","lai","lan",
    "lang","lao","lei","leng","lian","liang","liao","lie","lin","ling",
    "liu","long","lou","luan","lun","luo","lve","mai","man","mang",
    "mao","mei","men","meng","mian","miao","mie","min","ming","miu",
    "mou","nai","nan","nang","nao","nei","nen","neng","nian","niang",
    "niao","nie","nin","ning","niu","nong","nou","nuan","nuo","nve",
    "pai","pan","pang","pao","pei","pen","peng","pian","piao","pie",
    "pin","ping","pou","qia","qian","qiang","qiao","qie","qin","qing",
    "qiong","qiu","quan","que","qun","ran","rang","rao","ren","reng",
    "rong","rou","ruan","rui","run","ruo","sai","san","sang","sao",
    "sen","seng","sha","shai","shan","shang","shao","shei","shen",
    "sheng","shi","shou","shu","shua","shuai","shuan","shuang","shui",
    "shun","shuo","song","sou","sui","sun","suo","tai","tan","tang",
    "tao","tei","teng","tian","tiao","tie","ting","tong","tou","tuan",
    "tui","tun","tuo","wai","wan","wang","wei","wen","weng","wou",
    "xia","xian","xiang","xiao","xie","xin","xing","xiong","xiu",
    "xuan","xue","xun","yan","yang","yao","yin","ying","yong","you",
    "yuan","yue","yun","zai","zan","zang","zao","zei","zen","zeng",
    "zha","zhai","zhan","zhang","zhao","zhe","zhei","zhen","zheng",
    "zhi","zhong","zhou","zhu","zhua","zhuai","zhuan","zhuang","zhui",
    "zhun","zhuo","zong","zou","zuan","zui","zun","zuo",
])


def _word_is_pinyin_syllable(word: str) -> bool:
    return word.lower() in _PINYIN_SYLLABLES


def _looks_like_pinyin_name(candidate: str) -> bool:
    """Return True if the candidate looks like a multi-syllable pinyin name."""
    parts = candidate.split()
    if len(parts) < 2:
        return False
    return all(_word_is_pinyin_syllable(p) for p in parts)


def find_suspicious_ascii_name(
    text: str,
    glossary: dict[str, str],
) -> str | None:
    allowed_exact = {
        re.sub(r"\s+", " ", value).strip()
        for value in glossary.values()
        if re.fullmatch(r"[A-Za-z]+(?:\s+[A-Za-z]+){0,2}", value)
    }
    allowed_exact.update(_PINYIN_FALSE_POSITIVE_WORDS)
    for match in ASCII_MULTIWORD_NAME_RE.finditer(text):
        candidate = re.sub(r"\s+", " ", match.group(0)).strip()
        if candidate in allowed_exact:
            continue
        # Extra check: only flag if it actually looks like pinyin syllables
        if _looks_like_pinyin_name(candidate):
            return candidate
    return None


def collect_post_translation_findings(
    segments: Sequence[SegmentRecord],
    glossary: dict[str, str],
) -> list[QualityFinding]:
    findings: list[QualityFinding] = []
    # Build a normalized key set of all canonical target names to detect wrong variants
    canonical_target_keys = {
        normalize_name_key(v): v for v in glossary.values()
    }

    for segment_index, segment in enumerate(segments, start=1):
        text = segment.text
        lowered = text.lower()
        flagged = False

        # 1. Leftover CJK characters
        if CJK_RE.search(text):
            findings.append(
                QualityFinding(segment_index=segment_index, reason="Con sot chu Han", text=text)
            )
            flagged = True

        if not flagged:
            # 2. Target name variants that should have been normalized
            for source in TARGET_NAME_NORMALIZATION_RULES:
                if source in text:
                    findings.append(
                        QualityFinding(
                            segment_index=segment_index,
                            reason=f"Ten rieng chua chuan: {source}",
                            text=text,
                        )
                    )
                    flagged = True
                    break

        if not flagged:
            # 3. Known bad replacement patterns still present
            for source in POST_TRANSLATION_TEXT_REPLACEMENTS:
                if source in text:
                    findings.append(
                        QualityFinding(
                            segment_index=segment_index,
                            reason=f"Con sot cum can thay the: {source}",
                            text=text,
                        )
                    )
                    flagged = True
                    break

        if not flagged:
            # 4. Suspicious translation style fragments
            for fragment, reason in SUSPICIOUS_TRANSLATION_FRAGMENTS.items():
                if fragment in lowered:
                    findings.append(
                        QualityFinding(
                            segment_index=segment_index,
                            reason=reason,
                            text=text,
                        )
                    )
                    flagged = True
                    break

        if not flagged:
            # 5. Untranslated pinyin names
            suspicious_ascii_name = find_suspicious_ascii_name(text, glossary)
            if suspicious_ascii_name is not None:
                findings.append(
                    QualityFinding(
                        segment_index=segment_index,
                        reason=f"Con sot ten kieu pinyin/ASCII: {suspicious_ascii_name}",
                        text=text,
                    )
                )

    return findings


def collect_gender_consistency_findings(
    source_segments: Sequence[SegmentRecord],
    translated_segments: Sequence[SegmentRecord],
) -> list[QualityFinding]:
    findings: list[QualityFinding] = []

    for segment_index, (source_segment, translated_segment) in enumerate(
        zip(source_segments, translated_segments),
        start=1,
    ):
        source_text = source_segment.text
        translated_text = translated_segment.text.lower()

        source_is_female = any(marker in source_text for marker in FEMALE_SOURCE_MARKERS)
        source_is_male = any(marker in source_text for marker in MALE_SOURCE_MARKERS)
        has_female_target = any(marker in translated_text for marker in FEMALE_TARGET_MARKERS)
        has_male_target = any(marker in translated_text for marker in MALE_TARGET_MARKERS)

        if source_is_female and has_male_target and not has_female_target:
            findings.append(
                QualityFinding(
                    segment_index=segment_index,
                    reason="Sai gioi tinh: nguon nghieng nu nhung dich thanh nam",
                    text=translated_segment.text,
                )
            )
        elif source_is_male and has_female_target and not has_male_target:
            findings.append(
                QualityFinding(
                    segment_index=segment_index,
                    reason="Sai gioi tinh: nguon nghieng nam nhung dich thanh nu",
                    text=translated_segment.text,
                )
            )

    return findings


def repair_flagged_segments(
    *,
    source_segments: Sequence[SegmentRecord],
    translated_segments: Sequence[SegmentRecord],
    flagged_indices: Sequence[int],
    translation_config: TranslationConfig,
    glossary: dict[str, str],
    progress_callback: ProgressCallback | None,
    video_path: Path,
    finding_reasons: dict[int, list[str]],
) -> dict[int, SegmentRecord]:
    repaired: dict[int, SegmentRecord] = {}
    batch_size = max(1, min(translation_config.batch_size, len(flagged_indices)))
    batches = list(chunk_segments(list(flagged_indices), batch_size))
    total_batches = max(1, len(batches))

    for batch_index, batch_indices in enumerate(batches, start=1):
        emit_progress(
            progress_callback,
            "quality_retry",
            97 + int((batch_index - 1) / total_batches * 2),
            f"Dang tu sua cac dong dang ngo trong {video_path.name}: lo {batch_index}/{total_batches}",
        )
        batch_source = [source_segments[index - 1] for index in batch_indices]
        review_notes = []
        for local_index, original_index in enumerate(batch_indices, start=1):
            reasons = finding_reasons.get(original_index, [])
            if reasons:
                review_notes.append(
                    f"Item {local_index}: " + "; ".join(sorted(dict.fromkeys(reasons)))
                )
        translated_items = request_translation(
            config=translation_config,
            glossary=glossary,
            batch=batch_source,
            reference_pairs=build_neighbor_reference_pairs(
                source_segments,
                translated_segments,
                batch_indices,
            ),
            review_notes=review_notes,
            progress_callback=progress_callback,
        )
        for original_index, source_segment, translated_item in zip(
            batch_indices,
            batch_source,
            translated_items,
        ):
            repaired[original_index] = SegmentRecord(
                start=source_segment.start,
                end=source_segment.end,
                text="\n".join(translated_item.lines),
            )

    return repaired


def run_post_translation_checks(
    *,
    source_segments: Sequence[SegmentRecord],
    translated_segments: Sequence[SegmentRecord],
    translation_config: TranslationConfig | None,
    glossary: dict[str, str],
    progress_callback: ProgressCallback | None,
    video_path: Path,
) -> PostTranslationCheckResult:
    segments, replacements = normalize_translated_segments(translated_segments)
    segments, cleanup_replacements = apply_segment_text_replacements(
        segments, POST_TRANSLATION_TEXT_REPLACEMENTS
    )
    replacements = merge_replacement_counts(replacements, cleanup_replacements)
    findings = collect_post_translation_findings(segments, glossary)
    findings.extend(collect_gender_consistency_findings(source_segments, segments))
    repaired_indices: list[int] = []

    if findings and translation_config is not None:
        flagged_indices = sorted({finding.segment_index for finding in findings})
        finding_reasons: dict[int, list[str]] = {}
        for finding in findings:
            finding_reasons.setdefault(finding.segment_index, []).append(finding.reason)
        repaired_map = repair_flagged_segments(
            source_segments=source_segments,
            translated_segments=segments,
            flagged_indices=flagged_indices,
            translation_config=translation_config,
            glossary=glossary,
            progress_callback=progress_callback,
            video_path=video_path,
            finding_reasons=finding_reasons,
        )
        if repaired_map:
            updated_segments = list(segments)
            for index, repaired_segment in repaired_map.items():
                updated_segments[index - 1] = repaired_segment
            segments, repaired_name_replacements = normalize_translated_segments(updated_segments)
            segments, repaired_cleanup_replacements = apply_segment_text_replacements(
                segments, POST_TRANSLATION_TEXT_REPLACEMENTS
            )
            replacements = merge_replacement_counts(replacements, repaired_name_replacements)
            replacements = merge_replacement_counts(replacements, repaired_cleanup_replacements)
            findings = collect_post_translation_findings(segments, glossary)
            findings.extend(collect_gender_consistency_findings(source_segments, segments))
            repaired_indices = sorted(repaired_map)

    return PostTranslationCheckResult(
        segments=segments,
        replacements=replacements,
        repaired_indices=repaired_indices,
        findings=findings,
    )


def persist_outputs(
    *,
    segments: Sequence[SegmentRecord],
    video_path: Path,
    output_dir: Path | None,
    formats: Sequence[str],
    backend_name: str,
    model_name: str,
    language: str | None,
    task: str,
    overwrite: bool,
    output_stem_suffix: str | None = None,
) -> list[Path]:
    base_path = target_base_path(video_path, output_dir)
    written: list[Path] = []

    for fmt in formats:
        destination_name = base_path.name
        if output_stem_suffix:
            destination_name = f"{destination_name}.{output_stem_suffix}"
        destination = base_path.parent / f"{destination_name}.{fmt}"
        if destination.exists() and not overwrite:
            print(f"[skip] Already exists: {destination}")
            continue

        if fmt == "srt":
            write_srt(segments, destination)
        elif fmt == "vtt":
            write_vtt(segments, destination)
        elif fmt == "txt":
            write_txt(segments, destination)
        elif fmt == "json":
            write_json(
                segments,
                destination,
                video_path,
                backend_name,
                model_name,
                language,
                task,
            )
        else:
            raise SubtitleError(f"Unsupported output format: {fmt}")

        written.append(destination)

    return written


class FasterWhisperBackend:
    name = "faster-whisper"

    def __init__(
        self,
        args: argparse.Namespace,
        progress_callback: ProgressCallback | None = None,
    ):
        # Keep Windows output calmer when Hugging Face cache cannot use symlinks.
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        print("[info] Dang tai model neu day la lan chay dau. Viec nay co the mat vai phut.")
        self.args = args
        self.progress_callback = progress_callback
        emit_progress(
            self.progress_callback,
            "loading_model",
            10,
            "Dang tai model neu day la lan chay dau. Viec nay co the mat vai phut.",
        )

        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise SubtitleError(
                "Missing dependency 'faster-whisper'. Install it with: "
                "python -m pip install faster-whisper"
            ) from exc

        self.whisper_model_cls = WhisperModel
        self.model = self._create_model()
        self.current_device = getattr(self.args, "device", "auto")
        self.current_compute_type = getattr(self.args, "compute_type", "int8")
        print("[info] Model da san sang. Bat dau nhan dang giong noi.")
        emit_progress(
            self.progress_callback,
            "model_ready",
            30,
            "Model da san sang. Bat dau nhan dang giong noi.",
        )

    def _create_model(self):
        # --- RTX 3060 / CUDA-optimised path ---
        # When device is 'auto', try CUDA first with float16 (ideal for RTX GPU).
        # We explicitly DO NOT fall back to CPU so the user can debug missing cuDNN DLLs.
        if self.args.device == "auto":
            try:
                model = self.whisper_model_cls(
                    self.args.model,
                    device="cuda",
                    device_index=0,
                    compute_type="float16",
                )
                self.current_device = "cuda"
                self.current_compute_type = "float16"
                emit_progress(
                    self.progress_callback,
                    "gpu_detected",
                    12,
                    f"[GPU] RTX/CUDA phat hien! Dang chay {self.args.model} voi float16 tren CUDA:0 — toc do toi da.",
                )
                print(f"[info] GPU CUDA detected. Running {self.args.model} @ float16 on cuda:0")
                return model
            except Exception as exc:  # noqa: BLE001
                err_msg = str(exc)
                raise SubtitleError(
                    f"CUDA/cuDNN Error: Khong the chay faster-whisper tren GPU. "
                    f"Loi chi tiet: {err_msg}. "
                    f"Vui long kiem tra lai da cai CUDA Toolkit va cac file cuDNN "
                    f"(cudnn_ops_infer64_8.dll, cublas,...) trong thu muc hoac PATH."
                ) from exc
        else:
            # User explicitly specified a device
            requested_device = self.args.device
            compute = self.args.compute_type
            # If user chose cuda explicitly, prefer float16 unless they specified otherwise
            if requested_device == "cuda" and compute in ("int8", "float32"):
                compute = "float16"
            try:
                model = self.whisper_model_cls(
                    self.args.model,
                    device=requested_device,
                    device_index=0,
                    compute_type=compute,
                )
                self.current_device = requested_device
                self.current_compute_type = compute
                emit_progress(
                    self.progress_callback,
                    "gpu_detected",
                    12,
                    f"[Device] Chay tren {requested_device} voi {compute}.",
                )
                return model
            except Exception as exc:  # noqa: BLE001
                if is_cuda_runtime_error(str(exc)):
                    emit_progress(
                        self.progress_callback,
                        "fallback_cpu",
                        12,
                        "Loi CUDA tu thiet bi chi dinh. Tu dong chuyen sang CPU int8.",
                    )
                    model = self.whisper_model_cls(
                        self.args.model,
                        device="cpu",
                        compute_type="int8",
                    )
                    self.current_device = "cpu"
                    self.current_compute_type = "int8"
                    return model
                raise SubtitleError(str(exc)) from exc

    def _reload_model_for_cpu(self) -> None:
        self.model = self.whisper_model_cls(
            self.args.model,
            device="cpu",
            compute_type="int8",
        )
        self.current_device = "cpu"
        self.current_compute_type = "int8"

    def transcribe(self, video_path: Path) -> tuple[list[SegmentRecord], str | None]:
        device_label = getattr(self, "current_device", "?")
        compute_label = getattr(self, "current_compute_type", "?")
        emit_progress(
            self.progress_callback,
            "transcribing",
            45,
            f"[Buoc 1/3] Whisper dang nghe video ({device_label}/{compute_label}): {video_path.name}",
        )
        transcribe_kwargs = {
            "beam_size": self.args.beam_size,
            "task": self.args.task,
            "vad_filter": self.args.vad_filter,
            # Quality-first defaults: keep sequential context and be conservative
            # when classifying audio as silence so fewer spoken lines are skipped.
            "condition_on_previous_text": True,
            "word_timestamps": True,
            "no_speech_threshold": 0.82,
            "compression_ratio_threshold": 2.8,
        }
        if self.args.language:
            transcribe_kwargs["language"] = self.args.language
        # Initial prompt: steer Whisper toward known proper nouns / vocabulary.
        # This reduces hallucination of character names and domain-specific terms.
        initial_prompt = getattr(self.args, "initial_prompt", "") or ""
        if initial_prompt.strip():
            transcribe_kwargs["initial_prompt"] = initial_prompt.strip()
        # Allow callers to override chunk length (seconds per audio chunk).
        # Smaller chunks = more parallelism on multi-core CPUs; ignored on GPU.
        chunk_length = getattr(self.args, "chunk_length", None)
        if chunk_length:
            transcribe_kwargs["chunk_length"] = int(chunk_length)

        try:
            segments_iterable, info = self.model.transcribe(str(video_path), **transcribe_kwargs)
        except Exception as exc:  # noqa: BLE001
            if is_missing_audio_stream_error(str(exc)):
                raise SubtitleError(
                    f"Video khong co audio stream de nhan dang: {video_path.name}. "
                    "Hay dung file .srt co san, file audio roi, hoac video co tieng."
                ) from exc
            if self.args.device == "auto" and (
                is_cuda_runtime_error(str(exc))
                or self.current_device in {"auto", "cuda"}
                or self.current_compute_type == "float16"
            ):
                print("[warn] Loi CUDA khi dang nhan dang. Thu lai bang CPU.")
                emit_progress(
                    self.progress_callback,
                    "fallback_cpu",
                    48,
                    "Gap loi khi nhan dang bang cau hinh uu tien GPU. Thu lai bang CPU an toan.",
                )
                self._reload_model_for_cpu()
                segments_iterable, info = self.model.transcribe(str(video_path), **transcribe_kwargs)
            else:
                raise
        segments: list[SegmentRecord] = []
        for segment in segments_iterable:
            tightened_start, tightened_end = tighten_segment_times_from_words(
                float(segment.start),
                float(segment.end),
                getattr(segment, "words", None),
            )
            segments.append(
                SegmentRecord(
                    start=tightened_start,
                    end=tightened_end,
                    text=segment.text.strip(),
                )
            )
        emit_progress(
            self.progress_callback,
            "transcribed",
            85,
            f"Da nhan dang xong video: {video_path.name}",
        )
        detected_language = getattr(info, "language", None)
        return segments, detected_language


class WhisperBackend:
    name = "whisper"

    def __init__(
        self,
        args: argparse.Namespace,
        progress_callback: ProgressCallback | None = None,
    ):
        try:
            import whisper
        except ImportError as exc:
            raise SubtitleError(
                "Missing dependency 'openai-whisper'. Install it with: "
                "python -m pip install openai-whisper"
            ) from exc

        self.progress_callback = progress_callback
        emit_progress(
            self.progress_callback,
            "loading_model",
            10,
            "Dang tai model Whisper neu day la lan chay dau.",
        )
        if args.device == "auto":
            self.model = whisper.load_model(args.model)
        else:
            self.model = whisper.load_model(args.model, device=args.device)
        self.args = args
        emit_progress(
            self.progress_callback,
            "model_ready",
            30,
            "Model Whisper da san sang.",
        )

    def transcribe(self, video_path: Path) -> tuple[list[SegmentRecord], str | None]:
        emit_progress(
            self.progress_callback,
            "transcribing",
            45,
            f"Dang nhan dang noi dung video: {video_path.name}",
        )
        transcribe_kwargs = {
            "task": self.args.task,
            "verbose": False,
        }
        if self.args.language:
            transcribe_kwargs["language"] = self.args.language
        # Initial prompt: steer Whisper toward known proper nouns / vocabulary.
        initial_prompt = getattr(self.args, "initial_prompt", "") or ""
        if initial_prompt.strip():
            transcribe_kwargs["initial_prompt"] = initial_prompt.strip()

        try:
            result = self.model.transcribe(str(video_path), **transcribe_kwargs)
        except Exception as exc:  # noqa: BLE001
            if is_missing_audio_stream_error(str(exc)):
                raise SubtitleError(
                    f"Video khong co audio stream de nhan dang: {video_path.name}. "
                    "Hay dung file .srt co san, file audio roi, hoac video co tieng."
                ) from exc
            raise
        segments = [
            SegmentRecord(
                start=float(segment["start"]),
                end=float(segment["end"]),
                text=str(segment["text"]).strip(),
            )
            for segment in result.get("segments", [])
        ]
        emit_progress(
            self.progress_callback,
            "transcribed",
            85,
            f"Da nhan dang xong video: {video_path.name}",
        )
        return segments, result.get("language")


def load_backend(
    args: argparse.Namespace,
    progress_callback: ProgressCallback | None = None,
):
    attempts: list[tuple[str, type]] = []
    if args.backend == "auto":
        # Force faster-whisper only, do not fallback to original whisper
        attempts = [
            ("faster-whisper", FasterWhisperBackend),
        ]
    elif args.backend == "faster-whisper":
        attempts = [("faster-whisper", FasterWhisperBackend)]
    else:
        attempts = [("whisper", WhisperBackend)]

    errors: list[str] = []
    for backend_name, backend_cls in attempts:
        try:
            backend = backend_cls(args, progress_callback=progress_callback)
            print(f"[info] Using backend: {backend_name}")
            emit_progress(
                progress_callback,
                "backend_ready",
                35,
                f"Using backend: {backend_name}",
            )
            return backend
        except SubtitleError as exc:
            errors.append(str(exc))

    raise SubtitleError("\n".join(errors))


def generate_for_files(
    args: argparse.Namespace,
    files: Sequence[Path],
    progress_callback: ProgressCallback | None = None,
) -> int:
    emit_progress(progress_callback, "starting", 5, "Bat dau khoi tao tien trinh tao phu de.")
    translation_config = build_translation_config(args)
    backend = None
    success_count = 0

    for index, input_path in enumerate(files, start=1):
        file_start_percent = 35 + int(((index - 1) / max(1, len(files))) * 50)
        file_done_percent = 35 + int((index / max(1, len(files))) * 55)
        emit_progress(
            progress_callback,
            "file_start",
            file_start_percent,
            f"Dang xu ly file {index}/{len(files)}: {input_path.name}",
        )
        print(f"[{index}/{len(files)}] Processing: {input_path}")
        try:
            if is_video_file(input_path):
                if backend is None:
                    backend = load_backend(args, progress_callback=progress_callback)
                try:
                    segments, detected_language = backend.transcribe(input_path)
                except Exception as exc:  # noqa: BLE001
                    if getattr(backend, "name", "") == "faster-whisper":
                        message = (
                            "faster-whisper van loi sau khi da fallback CPU. "
                            "Thu chuyen sang backend whisper de cuu video."
                        )
                        print("[warn] " + message)
                        emit_progress(
                            progress_callback,
                            "backend_retry",
                            max(file_start_percent, 50),
                            message,
                        )
                        backend = WhisperBackend(args, progress_callback=progress_callback)
                        segments, detected_language = backend.transcribe(input_path)
                    else:
                        raise
                if not segments:
                    print(f"[warn] No speech segments detected: {input_path}")
                    continue
                # If Whisper could not detect language (returned None) but user
                # explicitly specified a language, honour that setting.
                if detected_language is None and args.language:
                    detected_language = args.language
                    print(
                        f"[info] Language not auto-detected; using user-specified language: {args.language}"
                    )
                elif detected_language is None:
                    # Fallback: default to Chinese for this workflow when unspecified
                    detected_language = "zh"
                    print(
                        "[info] Language auto-detection returned None; defaulting to 'zh'."
                    )
            else:
                emit_progress(
                    progress_callback,
                    "loading_srt",
                    max(file_start_percent, 45),
                    f"Dang nap file subtitle goc: {input_path.name}",
                )
                segments = parse_srt_segments(input_path)
                # For SRT input, always treat as Chinese (the only supported source)
                detected_language = args.language or "zh"
                if not segments:
                    print(f"[warn] No subtitle segments detected: {input_path}")
                    continue

            dedup_result = deduplicate_repetitive_segments(segments)
            segments = dedup_result.segments
            if dedup_result.removed_count:
                pre_output_action = "dich" if should_translate_output(args) else "xuat"
                summary = ", ".join(
                    f"{reason} x{count}"
                    for reason, count in sorted(dedup_result.reason_counts.items())
                )
                message = (
                    f"Da don {dedup_result.removed_count} dong lap truoc khi {pre_output_action}"
                    + (f": {summary}" if summary else ".")
                )
                print("[qc] " + message)
                emit_progress(
                    progress_callback,
                    "deduplicate",
                    min(86, max(file_start_percent, 60)),
                    message,
                )

            effective_language = args.language or detected_language
            # Ensure Chinese language triggers name quality check even when
            # the backend returned a dialect code like "yue" or "zh-TW".
            qc_language = effective_language
            if qc_language and qc_language.lower() in {"yue", "zh-tw", "zh-hk", "zh-sg", "zh-hans", "zh-hant"}:
                qc_language = "zh"
            quality_result = normalize_segments_for_export(
                segments,
                video_path=input_path,
                language=qc_language,
                task=args.task,
            )
            quality_summary = build_quality_summary(quality_result, quality_result.glossary)
            if quality_summary:
                message = "Da chuan hoa ten rieng truoc khi xuat: " + quality_summary
                print("[qc] " + message)
                emit_progress(
                    progress_callback,
                    "quality_check",
                    min(90, max(file_start_percent, 88)),
                    message,
                )

            # ── Pre-scan Agent (Buoc 2 tu dong) ─────────────────────────
            # Neu 'auto_learn_glossary' duoc kich hoat, tu dong gui 50-100 dong
            # dau cua .zh.srt len Grok-4.20 de no tu phat hien nhan vat, vat pham
            # va lap bang thuat ngu — khong can nguoi dung nhap tay gi ca.
            active_prescan_glossary = dict(quality_result.glossary)
            if translation_config is not None and getattr(args, "auto_learn_glossary", True):
                emit_progress(
                    progress_callback,
                    "prescan",
                    86,
                    "[Buoc 2/3] Grok-4.20 dang tu quan sat nhan vat va vat pham trong subtitle goc...",
                )
                active_prescan_glossary = generate_pre_scan_glossary(
                    quality_result.segments,
                    config=translation_config,
                    existing_glossary=quality_result.glossary,
                    progress_callback=progress_callback,
                )
                prescan_learned = {
                    k: v
                    for k, v in active_prescan_glossary.items()
                    if k not in quality_result.glossary
                }
                if prescan_learned:
                    prescan_summary = "; ".join(
                        f"{k}->{v}" for k, v in sorted(prescan_learned.items())
                    )
                    message = "[Buoc 2/3] Pre-scan da lap bang thuat ngu: " + prescan_summary
                    print("[prescan] " + message)
                    emit_progress(progress_callback, "prescan_done", 87, message)
                else:
                    emit_progress(
                        progress_callback,
                        "prescan_done",
                        87,
                        "[Buoc 2/3] Pre-scan hoan tat (dung lai glossary hien tai).",
                    )
            elif translation_config is not None:
                # auto_learn_glossary tat: bo qua pre-scan, chi dung glossary co san
                emit_progress(
                    progress_callback,
                    "prescan_skip",
                    87,
                    "Tu hoc glossary bi tat: bo qua Pre-scan, dich truc tiep bang glossary co san.",
                )

            if translation_config is None:
                emit_progress(
                    progress_callback,
                    "source_only",
                    88,
                    f"Output mode dang de chi xuat .zh.srt: {input_path.name}",
                )
            else:
                emit_progress(
                    progress_callback,
                    "translating",
                    88,
                    f"[Buoc 3/3] Bat dau dich subtitle sang tieng Viet: {input_path.name}",
                )
            output_segments, output_language = translate_segments(
                quality_result.segments,
                video_path=input_path,
                translation_config=translation_config,
                glossary=active_prescan_glossary,
                progress_callback=progress_callback,
            )
            post_check_result = run_post_translation_checks(
                source_segments=quality_result.segments,
                translated_segments=output_segments,
                translation_config=translation_config,
                glossary=quality_result.glossary,
                progress_callback=progress_callback,
                video_path=input_path,
            )
            output_segments = post_check_result.segments
            active_glossary = dict(quality_result.glossary)
            if post_check_result.replacements:
                normalized_summary = "; ".join(
                    f"{source}->{target} x{count}"
                    for (source, target), count in sorted(post_check_result.replacements.items())
                )
                message = "Da tu kiem tra va chuan hoa sau khi dich: " + normalized_summary
                print("[qc] " + message)
                emit_progress(
                    progress_callback,
                    "quality_check",
                    97,
                    message,
                )
            if post_check_result.repaired_indices:
                message = (
                    "Da tu dich lai "
                    f"{len(post_check_result.repaired_indices)} dong dang ngo sau khi hau kiem."
                )
                print("[qc] " + message)
                emit_progress(
                    progress_callback,
                    "quality_check",
                    98,
                    message,
                )
            if post_check_result.findings:
                finding_preview = "; ".join(
                    f"#{finding.segment_index}: {finding.reason}"
                    for finding in post_check_result.findings[:5]
                )
                message = (
                    f"Van con {len(post_check_result.findings)} dong can xem lai sau hau kiem: "
                    + finding_preview
                )
                print("[warn] " + message)
                emit_progress(
                    progress_callback,
                    "quality_warning",
                    99,
                    message,
                )
            if translation_config is not None and getattr(args, "auto_learn_glossary", True):
                glossary_learning = learn_series_glossary(
                    video_path=input_path,
                    source_segments=quality_result.segments,
                    translated_segments=output_segments,
                    existing_glossary=quality_result.glossary,
                    existing_glossary_path=quality_result.glossary_path,
                )
                active_glossary = glossary_learning.glossary
                output_segments = glossary_learning.translated_segments
                if glossary_learning.learned_entries:
                    learned_summary = "; ".join(
                        f"{source}->{target}"
                        for source, target in sorted(glossary_learning.learned_entries.items())
                    )
                    message = "Da tu hoc glossary series: " + learned_summary
                    print("[glossary] " + message)
                    emit_progress(
                        progress_callback,
                        "glossary_learn",
                        98,
                        message,
                    )
                if glossary_learning.target_alias_replacements:
                    alias_summary = "; ".join(
                        f"{source}->{target} x{count}"
                        for (source, target), count in sorted(glossary_learning.target_alias_replacements.items())
                    )
                    message = "Da tu sua bien the ten rieng theo glossary: " + alias_summary
                    print("[glossary] " + message)
                    emit_progress(
                        progress_callback,
                        "glossary_fix",
                        99,
                        message,
                    )

            readability_result = rebalance_translated_segments_for_readability(
                output_segments,
                segment_factory=SegmentRecord,
            )
            output_segments = readability_result.segments
            if readability_result.split_count or readability_result.wrapped_count:
                parts: list[str] = []
                if readability_result.split_count:
                    parts.append(f"tach them {readability_result.split_count} block dai")
                if readability_result.wrapped_count:
                    parts.append(f"xuong dong lai {readability_result.wrapped_count} block")
                message = "Da canh chinh subtitle cho de doc: " + ", ".join(parts)
                print("[qc] " + message)
                emit_progress(
                    progress_callback,
                    "readability",
                    99,
                    message,
                )

            # ── Timestamp Validation ─────────────────────────────────────

            timing_tune_result = tune_translated_segments_timing(
                output_segments,
                segment_factory=SegmentRecord,
            )
            output_segments = timing_tune_result.segments
            if timing_tune_result.shortened_count or timing_tune_result.shifted_count:
                parts: list[str] = []
                if timing_tune_result.shortened_count:
                    parts.append(f"rut ngan {timing_tune_result.shortened_count} dong ngan bi treo lau")
                if timing_tune_result.shifted_count:
                    parts.append(f"dich {timing_tune_result.shifted_count} moc bat dau theo nhip doc")
                message = "Da hau tinh chinh timing vi.srt: " + ", ".join(parts)
                print("[qc] " + message)
                emit_progress(
                    progress_callback,
                    "timing_tune",
                    99,
                    message,
                )

            bad_ts = validate_srt_timestamps(output_segments)
            if bad_ts:
                ts_warn = f"Canh bao: {len(bad_ts)} segment co timestamp sai dinh dang: {bad_ts[:5]}"
                print("[warn] " + ts_warn)
                emit_progress(progress_callback, "quality_warning", 99, ts_warn)

            written: list[Path] = []
            # Determine suffixes for output filenames
            # Source (transcribed) subtitle: e.g. video.zh.srt
            # Translated subtitle: e.g. video.vi.srt
            source_lang_suffix = (effective_language or "zh").lower()
            # Normalise dialect codes to base code for file naming
            if source_lang_suffix in {"yue", "zh-tw", "zh-hk", "zh-sg", "zh-hans", "zh-hant"}:
                source_lang_suffix = "zh"
            translated_lang_suffix = (output_language or getattr(args, "translate_to", None) or "vi").lower()

            if should_write_source_output(args, input_path):
                # Write source-language subtitle (e.g. .zh.srt)
                written.extend(
                    persist_outputs(
                        segments=quality_result.segments,
                        video_path=input_path,
                        output_dir=args.output_dir,
                        formats=args.formats,
                        backend_name=backend.name if backend is not None else "video-input",
                        model_name=args.model,
                        language=effective_language,
                        task=args.task,
                        overwrite=args.overwrite,
                        output_stem_suffix=source_lang_suffix,
                    )
                )

            # Write translated subtitle (e.g. .vi.srt) — always
            if should_translate_output(args):
                written.extend(
                    persist_outputs(
                        segments=output_segments,
                        video_path=input_path,
                        output_dir=args.output_dir,
                        formats=args.formats,
                        backend_name=backend.name if backend is not None else "srt-input",
                        model_name=args.model,
                        language=output_language or effective_language,
                        task=args.task,
                        overwrite=args.overwrite,
                        output_stem_suffix=translated_lang_suffix,
                    )
                )
            if written:
                print(
                    "[ok] Created: "
                    + ", ".join(str(path) for path in written)
                )
                emit_progress(
                    progress_callback,
                    "file_done",
                    file_done_percent,
                    "Da tao file: " + ", ".join(str(path) for path in written),
                )
            else:
                print("[info] Nothing written because all outputs already existed.")
                emit_progress(
                    progress_callback,
                    "file_done",
                    file_done_percent,
                    "Khong ghi file moi vi output da ton tai.",
                )
            success_count += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[error] Failed for {input_path}: {exc}", file=sys.stderr)
            emit_progress(
                progress_callback,
                "file_error",
                file_done_percent,
                f"Loi khi xu ly {input_path.name}: {exc}",
            )

    final_percent = 100 if success_count == len(files) else 95
    final_message = (
        f"Hoan tat {success_count}/{len(files)} file."
        if success_count
        else "Khong the tao phu de cho bat ky file nao."
    )
    emit_progress(progress_callback, "finished", final_percent, final_message)
    return success_count


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        files = discover_media_files(args.inputs, args.recursive)
        if not files:
            raise SubtitleError(
                "No supported video files were found. Supported formats: "
                + ", ".join(sorted(VIDEO_EXTENSIONS))
            )

        completed = generate_for_files(args, files)
        if completed == 0:
            return 1

        print(f"[done] Completed {completed}/{len(files)} file(s).")
        return 0
    except SubtitleError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
