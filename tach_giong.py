"""Offline SFX-only pipeline: Demucs separation + PANNs SED + mask + rebuild."""

from __future__ import annotations

import importlib.util
import logging
import subprocess
import sys
import types
from pathlib import Path
from typing import Callable

import librosa
import numpy as np
import soundfile as sf
import torch
from panns_inference import SoundEventDetection, labels as PANN_LABELS
from scipy.interpolate import interp1d

ProgressCallback = Callable[[str], None]

PANN_CHECKPOINT_NAME = "Cnn14_DecisionLevelMax.pth"
OTHER_STEM_AMBIENT_FLOOR = 0.05

_ORIGINAL_TORCH_LOAD = torch.load


def _safe_torch_load(*args, **kwargs):
    if "weights_only" not in kwargs:
        kwargs["weights_only"] = False
    return _ORIGINAL_TORCH_LOAD(*args, **kwargs)


torch.load = _safe_torch_load

SFX_WHITELIST_KEYWORDS = (
    "laughter",
    "giggle",
    "chuckle",
    "snicker",
    "crying",
    "sob",
    "baby cry",
    "scream",
    "shout",
    "bellow",
    "rain",
    "thunder",
    "wind",
    "vehicle",
    "car",
    "engine",
    "motorcycle",
    "bus",
    "truck",
    "train",
    "footsteps",
    "walk, footsteps",
    "door",
    "knock",
    "slam",
    "drawer",
    "glass",
    "breaking",
    "impact",
    "crash",
    "bang",
    "thump",
    "explosion",
    "fireworks",
    "clap",
    "applause",
    "cheering",
    "crowd",
    "rustle",
    "water",
    "drip",
    "pour",
    "splash",
    "typing",
    "clicking",
    "cupboard",
    "drawer open",
    "drawer close",
    "whoosh",
    "swish",
    "rustling leaves",
    "water tap",
    "stream",
    "traffic",
    "gunshot",
    "yell",
    "whoop",
    "burst",
)

BLACKLIST_KEYWORDS = (
    "speech",
    "male speech",
    "female speech",
    "conversation",
    "narration",
    "babbling",
    "singing",
    "music",
    "musical instrument",
    "song",
    "radio",
    "television",
)


def _emit(callback: ProgressCallback | None, message: str) -> None:
    print(message)
    if callback is not None:
        callback(message)


def _summarize_ffmpeg_output(text: str) -> str:
    if not text:
        return "Khong nhan duoc stderr/stdout tu ffmpeg."

    useful_lines: list[str] = []
    skip_prefixes = (
        "ffmpeg version",
        "built with ",
        "configuration:",
        "libavutil",
        "libavcodec",
        "libavformat",
        "libavdevice",
        "libavfilter",
        "libswscale",
        "libswresample",
        "libpostproc",
        "input #",
        "metadata:",
        "duration:",
        "stream #",
        "major_brand",
        "minor_version",
        "compatible_brands",
        "encoder",
        "handler_name",
    )

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        lowered = line.lower()
        if any(lowered.startswith(prefix) for prefix in skip_prefixes):
            continue
        useful_lines.append(line)

    if not useful_lines:
        useful_lines = [line.strip() for line in text.splitlines() if line.strip()]

    priority_markers = (
        "error",
        "invalid",
        "failed",
        "not found",
        "does not contain",
        "unsupported",
        "cannot",
        "khong",
    )
    prioritized = [line for line in useful_lines if any(marker in line.lower() for marker in priority_markers)]
    selected = prioritized[:3] if prioritized else useful_lines[-3:]
    return " | ".join(selected[:3])


def _run_ffmpeg(command: list[str]) -> None:
    try:
        subprocess.run(command, capture_output=True, check=True)
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.decode("utf-8", errors="ignore").strip() if exc.stderr else ""
        stdout = exc.stdout.decode("utf-8", errors="ignore").strip() if exc.stdout else ""
        detail = _summarize_ffmpeg_output(stderr or stdout or repr(exc))
        raise RuntimeError(f"ffmpeg that bai: {detail}") from exc


def _patch_diffq_bitpack_fallback() -> None:
    if "diffq.bitpack" in sys.modules:
        return

    diffq_spec = importlib.util.find_spec("diffq")
    if diffq_spec is None or not diffq_spec.submodule_search_locations:
        return

    diffq_dir = Path(next(iter(diffq_spec.submodule_search_locations)))
    torch_pack_path = diffq_dir / "torch_pack.py"
    if not torch_pack_path.exists():
        return

    torch_pack_spec = importlib.util.spec_from_file_location("_diffq_torch_pack_fallback", torch_pack_path)
    if torch_pack_spec is None or torch_pack_spec.loader is None:
        return

    torch_pack_module = importlib.util.module_from_spec(torch_pack_spec)
    torch_pack_spec.loader.exec_module(torch_pack_module)

    bitpack_module = types.ModuleType("diffq.bitpack")
    bitpack_module.pack = torch_pack_module.pack
    bitpack_module.unpack = torch_pack_module.unpack
    sys.modules["diffq.bitpack"] = bitpack_module


def _run_audio_separator_inprocess(
    video_path: Path,
    *,
    output_dir: Path,
    models_dir: Path,
    progress_callback: ProgressCallback | None = None,
) -> None:
    try:
        _patch_diffq_bitpack_fallback()
        try:
            from audio_separator.separator import Separator
        except Exception:
            from audio_separator import Separator  # type: ignore
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Khong import duoc audio_separator Python package: {exc}") from exc

    _emit(progress_callback, "Tang 1/3 - Dang tach stem bang Demucs...")
    try:
        separator = Separator(
            log_level=logging.ERROR,
            model_file_dir=str(models_dir),
            output_dir=str(output_dir),
            output_format="WAV",
            use_autocast=False,
            use_soundfile=False,
        )
        model_candidates = (
            "htdemucs_6s.yaml",
            "htdemucs_ft.yaml",
            "htdemucs.yaml",
        )
        load_errors: list[str] = []
        loaded_model: str | None = None
        for model_name in model_candidates:
            try:
                separator.load_model(model_name)
                loaded_model = model_name
                _emit(progress_callback, f"Dang dung model Demucs: {model_name}")
                break
            except Exception as model_exc:  # noqa: BLE001
                load_errors.append(f"{model_name}: {model_exc}")
        if loaded_model is None:
            raise RuntimeError("Khong tai duoc model Demucs: " + " | ".join(load_errors))
        separator.separate(str(video_path))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Demucs that bai: {exc}") from exc


def _find_generated_stem(output_dir: Path, base: str, stem_name: str) -> Path | None:
    exact_matches = sorted(output_dir.glob(f"{base}_({stem_name})_*.wav"))
    if exact_matches:
        return exact_matches[0]
    fallback_matches = sorted(output_dir.glob(f"{base}*({stem_name})*.wav"))
    return fallback_matches[0] if fallback_matches else None


def _get_panns_checkpoint_path(models_dir: Path) -> Path | None:
    candidates = [
        models_dir / PANN_CHECKPOINT_NAME,
        Path(__file__).parent / PANN_CHECKPOINT_NAME,
        Path.home() / "panns_data" / PANN_CHECKPOINT_NAME,
    ]
    for candidate in candidates:
        if candidate.exists() and candidate.stat().st_size > 300_000_000:
            return candidate
    return None


def _describe_missing_panns_checkpoint(models_dir: Path) -> str:
    places = [
        str(models_dir / PANN_CHECKPOINT_NAME),
        str(Path(__file__).parent / PANN_CHECKPOINT_NAME),
        str(Path.home() / "panns_data" / PANN_CHECKPOINT_NAME),
    ]
    return (
        "Thieu checkpoint PANNs "
        f"{PANN_CHECKPOINT_NAME}. Wheel da cai chua du; can them file model .pth. "
        "Dat file vao mot trong cac vi tri: " + " | ".join(places)
    )


def _load_other_audio(other_stem: Path) -> tuple[np.ndarray, int]:
    audio, sample_rate = sf.read(str(other_stem))
    if audio.ndim > 1:
        audio = np.mean(audio, axis=1)
    audio = audio.astype(np.float32)
    if sample_rate != 32000:
        audio = librosa.resample(audio, orig_sr=sample_rate, target_sr=32000).astype(np.float32)
        sample_rate = 32000
    peak = max(float(np.max(np.abs(audio))), 1e-6)
    if peak > 1.0:
        audio = np.clip(audio / peak, -1.0, 1.0)
    return audio, sample_rate


def _build_label_indices(keywords: tuple[str, ...]) -> np.ndarray:
    matched: list[int] = []
    lowered_labels = [label.lower() for label in PANN_LABELS]
    for idx, label in enumerate(lowered_labels):
        if any(keyword in label for keyword in keywords):
            matched.append(idx)
    return np.array(sorted(set(matched)), dtype=np.int32)


def _ensure_batch_audio(audio: np.ndarray) -> np.ndarray:
    if audio.ndim == 1:
        return audio[None, :]
    return audio


def _build_sfx_mask(framewise_output: np.ndarray, whitelist_idx: np.ndarray, blacklist_idx: np.ndarray) -> np.ndarray:
    whitelist_scores = np.max(framewise_output[:, whitelist_idx], axis=1) if len(whitelist_idx) else np.zeros(len(framewise_output), dtype=np.float32)
    blacklist_scores = np.max(framewise_output[:, blacklist_idx], axis=1) if len(blacklist_idx) else np.zeros(len(framewise_output), dtype=np.float32)

    mask = np.full(len(framewise_output), 0.12, dtype=np.float32)
    weak_keep = whitelist_scores >= 0.06
    mixed_keep = whitelist_scores >= 0.12
    strong_keep = whitelist_scores >= 0.22
    clean_keep = strong_keep & (whitelist_scores > blacklist_scores * 0.95)
    black_heavy = (blacklist_scores >= 0.30) & (blacklist_scores > whitelist_scores * 1.35)

    mask[weak_keep] = 0.30
    mask[mixed_keep] = 0.62
    mask[strong_keep] = 0.82
    mask[clean_keep] = 1.0
    mask[black_heavy & ~weak_keep] = 0.05
    mask[black_heavy & mixed_keep] = np.maximum(mask[black_heavy & mixed_keep], 0.42)
    return mask


def _smooth_mask(mask: np.ndarray, kernel_size: int = 9) -> np.ndarray:
    kernel_size = max(3, int(kernel_size) | 1)
    kernel = np.hanning(kernel_size).astype(np.float32)
    kernel /= np.sum(kernel)
    padded = np.pad(mask, (kernel_size // 2, kernel_size // 2), mode="edge")
    return np.convolve(padded, kernel, mode="valid").astype(np.float32)


def _summarize_detected_labels(framewise_output: np.ndarray, limit: int = 8) -> str:
    if framewise_output.size == 0:
        return "khong co frame nao"
    mean_scores = np.mean(framewise_output, axis=0)
    top_indices = np.argsort(mean_scores)[::-1]
    picked: list[str] = []
    for idx in top_indices:
        score = float(mean_scores[idx])
        if score < 0.03:
            break
        picked.append(f"{PANN_LABELS[idx]} {score:.2f}")
        if len(picked) >= limit:
            break
    return ", ".join(picked) if picked else "khong co label noi bat"


def _interpolate_mask(mask: np.ndarray, target_samples: int) -> np.ndarray:
    if len(mask) == 0:
        return np.zeros(target_samples, dtype=np.float32)
    x_old = np.linspace(0.0, 1.0, len(mask), dtype=np.float32)
    x_new = np.linspace(0.0, 1.0, target_samples, dtype=np.float32)
    interpolator = interp1d(x_old, mask, kind="linear", bounds_error=False, fill_value=(mask[0], mask[-1]))
    return interpolator(x_new).astype(np.float32)


def _write_sfx_audio(
    audio: np.ndarray,
    mask_interp: np.ndarray,
    sample_rate: int,
    temp_path: Path,
) -> None:
    effective_mask = np.maximum(mask_interp, OTHER_STEM_AMBIENT_FLOOR).astype(np.float32)
    shaped = audio * effective_mask
    peak = max(float(np.max(np.abs(shaped))), 1e-6)
    target_peak = 0.78
    gain = min(1.35, max(0.90, target_peak / peak))
    shaped = np.clip(shaped * gain, -1.0, 1.0)
    sf.write(str(temp_path), shaped, sample_rate)


def _write_fallback_other_audio(audio: np.ndarray, sample_rate: int, temp_path: Path) -> None:
    peak = max(float(np.max(np.abs(audio))), 1e-6)
    target_peak = 0.80
    gain = min(1.25, max(0.92, target_peak / peak))
    shaped = np.clip(audio * gain, -1.0, 1.0)
    sf.write(str(temp_path), shaped, sample_rate)


def _postprocess_sfx_audio(input_path: Path, output_path: Path) -> None:
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),
        "-af",
        "highpass=f=60,lowpass=f=17500,afftdn=nr=6:tn=1,"
        "acompressor=threshold=-26dB:ratio=1.8:attack=6:release=110,"
        "alimiter=limit=0.95",
        "-c:a",
        "pcm_s16le",
        str(output_path),
    ]
    _run_ffmpeg(cmd)


def separate_sfx_only(
    video_path: str | Path,
    *,
    progress_callback: ProgressCallback | None = None,
    keep_stems: bool = False,
) -> Path | None:
    video_path = Path(video_path).resolve()
    if not video_path.is_file():
        _emit(progress_callback, f"Loi: File khong ton tai: {video_path}")
        return None

    _emit(progress_callback, f"Bat dau pipeline SFX-only 3 tang cho: {video_path.name}")

    output_dir = video_path.parent
    models_dir = Path(__file__).parent / "audio_models"
    models_dir.mkdir(exist_ok=True)

    try:
        _run_audio_separator_inprocess(
            video_path,
            output_dir=output_dir,
            models_dir=models_dir,
            progress_callback=progress_callback,
        )
    except Exception as exc:  # noqa: BLE001
        _emit(progress_callback, f"Loi tach giong: {exc}")
        return None

    base = video_path.stem
    other_stem = _find_generated_stem(output_dir, base, "Other")
    if other_stem is None:
        _emit(progress_callback, "Loi tach giong: Khong tim thay stem Other.")
        return None

    audio, sample_rate = _load_other_audio(other_stem)
    temp_sfx_wav = output_dir / f"{base}_SFX_ONLY.wav"
    final_sfx_wav = output_dir / f"{base}_SFX_FINAL.wav"
    final_video = output_dir / f"{base}_CHI_SFX_AGGRESSIVE.mp4"
    checkpoint_path = _get_panns_checkpoint_path(models_dir)

    if checkpoint_path is None:
        _emit(
            progress_callback,
            "Khong tim thay checkpoint PANNs. Chuyen sang fallback Demucs-only tu stem Other. "
            "Chat luong SFX se kem chon loc hon so voi ban PANNs.",
        )
        try:
            _write_fallback_other_audio(audio, sample_rate, temp_sfx_wav)
            _postprocess_sfx_audio(temp_sfx_wav, final_sfx_wav)
        except Exception as exc:  # noqa: BLE001
            _emit(progress_callback, f"Loi tach giong: Hau xu ly SFX fallback that bai: {exc}")
            return None
    else:
        _emit(progress_callback, "Tang 2/3 - Dang quet PANNs Sound Event Detection...")
        device = "cuda" if torch.cuda.is_available() else "cpu"
        _emit(progress_callback, f"Dang dung device PANNs: {device.upper()}")

        try:
            sed = SoundEventDetection(checkpoint_path=str(checkpoint_path), device=device)
            framewise_output = sed.inference(_ensure_batch_audio(audio))[0]
        except Exception as exc:  # noqa: BLE001
            _emit(progress_callback, f"Loi tach giong: PANNs that bai: {exc}")
            return None

        _emit(progress_callback, "PANNs labels noi bat: " + _summarize_detected_labels(framewise_output))

        whitelist_idx = _build_label_indices(SFX_WHITELIST_KEYWORDS)
        blacklist_idx = _build_label_indices(BLACKLIST_KEYWORDS)
        if len(whitelist_idx) == 0:
            _emit(progress_callback, "Loi tach giong: Khong map duoc whitelist SFX trong AudioSet labels.")
            return None

        mask = _build_sfx_mask(framewise_output, whitelist_idx, blacklist_idx)
        mean_mask = float(np.mean(mask))
        if mean_mask < 0.16:
            _emit(progress_callback, "Mask SFX dang qua manh. Tu dong noi floor de tranh mute sach.")
            mask = np.maximum(mask, 0.22)
        mask = _smooth_mask(mask, kernel_size=13)
        mask_interp = _interpolate_mask(mask, len(audio))
        keep_ratio = float(np.mean(np.maximum(mask_interp, OTHER_STEM_AMBIENT_FLOOR)))

        _emit(progress_callback, f"Tang 3/3 - Dang dung audio theo mask SFX ({keep_ratio:.1%} muc nen stem Other duoc giu)...")
        try:
            _write_sfx_audio(audio, mask_interp, sample_rate, temp_sfx_wav)
            _postprocess_sfx_audio(temp_sfx_wav, final_sfx_wav)
        except Exception as exc:  # noqa: BLE001
            _emit(progress_callback, f"Loi tach giong: Hau xu ly SFX that bai: {exc}")
            return None

    _emit(progress_callback, "Dang ghep SFX-only vao video goc...")
    mux_cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(final_sfx_wav),
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "320k",
        "-ar",
        "48000",
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-shortest",
        str(final_video),
    ]
    try:
        _run_ffmpeg(mux_cmd)
    except Exception as exc:  # noqa: BLE001
        _emit(progress_callback, f"Loi tach giong: {exc}")
        return None

    if not keep_stems:
        temp_files = [
            path
            for path in output_dir.glob(f"{base}*")
            if path.suffix.lower() == ".wav" and (path.name.endswith("_SFX_ONLY.wav") or path.name.endswith("_SFX_FINAL.wav") or "_(" in path.name)
        ]
        for temp_file in temp_files:
            try:
                if temp_file.exists():
                    temp_file.unlink()
            except OSError:
                pass
        _emit(progress_callback, "Da tu don cac stem tam, chi giu lai video cuoi.")

    _emit(progress_callback, "HOAN TAT - SFX-ONLY PIPELINE 3 TANG")
    _emit(progress_callback, f"   File ket qua: {final_video.name}")
    _emit(progress_callback, "   (giu laughter/rain/impact/vehicle/footsteps..., giam manh speech + music)")
    return final_video


def separate_vocals(
    video_path: str | Path,
    *,
    progress_callback: ProgressCallback | None = None,
    keep_stems: bool = False,
) -> Path | None:
    return separate_sfx_only(
        video_path,
        progress_callback=progress_callback,
        keep_stems=keep_stems,
    )


if __name__ == "__main__":
    video = sys.argv[1] if len(sys.argv) > 1 else input("Nhap duong dan video: ").strip()
    separate_sfx_only(video)
    input("\nNhan Enter de thoat...")
