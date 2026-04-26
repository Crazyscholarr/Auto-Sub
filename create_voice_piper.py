"""Tạo voice từ SRT bằng Piper TTS (Offline + GPU) - ĐÃ FIX pythonw.exe + tải voice"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import shutil
from pathlib import Path
from typing import Callable

ProgressCallback = Callable[[str], None]

DEFAULT_VOICE = "vi_VN-vivos"   # Giọng nam trầm ổn định nhất hiện tại

def _emit(callback: ProgressCallback | None, msg: str) -> None:
    print(msg)
    if callback is not None:
        callback(msg)


def get_python_exe() -> str:
    """Force dùng python.exe thay vì pythonw.exe"""
    exe = sys.executable
    if "pythonw.exe" in exe.lower():
        exe = exe.replace("pythonw.exe", "python.exe")
    return exe


def ensure_piper(callback: ProgressCallback | None = None) -> None:
    try:
        import piper
        import pathvalidate
        _emit(callback, "Piper TTS đã sẵn sàng!")
    except ImportError:
        _emit(callback, "Đang cài Piper TTS...")
        subprocess.check_call([get_python_exe(), "-m", "pip", "install", "piper-tts", "pathvalidate", "--quiet"])
        _emit(callback, "Cài xong Piper TTS!")


def download_voice_model(callback: ProgressCallback | None = None) -> str:
    model_name = DEFAULT_VOICE
    model_dir = Path("piper_voices")
    model_dir.mkdir(exist_ok=True)

    onnx_file = model_dir / f"{model_name}.onnx"

    if onnx_file.exists():
        _emit(callback, f"Đã có giọng {model_name}")
        return str(onnx_file)

    _emit(callback, f"Đang tải giọng {model_name} (lần đầu, có thể mất 1-2 phút)...")

    cmd = [
        get_python_exe(), "-m", "piper",
        "--model", model_name,
        "--download-dir", str(model_dir),
        "--download"
    ]

    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:
        _emit(callback, f"Lỗi tải giọng: {result.stderr.strip()}")
        _emit(callback, "Thử liệt kê các giọng có sẵn...")
        subprocess.run([get_python_exe(), "-m", "piper", "--list-voices"])
        raise SystemExit("Vui lòng chọn giọng khác hoặc thử lại sau.")

    _emit(callback, f"✅ Tải giọng {model_name} thành công!")
    return str(onnx_file)


def timestamp_to_seconds(ts: str) -> float:
    h, m, s_ms = ts.split(":")
    s, ms = s_ms.split(".")
    return int(h)*3600 + int(m)*60 + int(s) + int(ms)/1000.0


def create_voice_from_srt(
    srt_path: str | Path,
    *,
    output_path: str | Path | None = None,
    progress_callback: ProgressCallback | None = None,
) -> Path | None:
    srt_path = Path(srt_path).resolve()
    if not srt_path.is_file():
        _emit(progress_callback, f"Lỗi: File không tồn tại {srt_path}")
        return None

    if output_path is None:
        output_path = srt_path.with_suffix(".piper.mp3")
    output_path = Path(output_path)

    ensure_piper(progress_callback)
    model_path = download_voice_model(progress_callback)

    _emit(progress_callback, f"Đang dùng giọng: {DEFAULT_VOICE} (Piper TTS + GPU)")
    _emit(progress_callback, f"Đang tạo voice cho {srt_path.name}...")

    # Parse SRT
    content = srt_path.read_text(encoding="utf-8-sig")
    blocks = [b.strip() for b in content.split("\n\n") if b.strip()]
    segments = []
    for block in blocks:
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if len(lines) < 3 or " --> " not in lines[1]:
            continue
        start_str, end_str = [x.replace(",", ".") for x in lines[1].split(" --> ")]
        text = " ".join(lines[2:]).strip()
        if text:
            segments.append({"start_sec": timestamp_to_seconds(start_str), "text": text})

    temp_dir = srt_path.parent / "_piper_temp"
    temp_dir.mkdir(exist_ok=True)
    audio_pieces = []
    current_time = 0.0

    try:
        for i, seg in enumerate(segments):
            short_text = seg["text"][:70] + ("..." if len(seg["text"]) > 70 else "")
            _emit(progress_callback, f"[{i+1:3d}/{len(segments)}] {short_text}")

            start_time = max(seg["start_sec"], current_time)
            if start_time > current_time:
                gap = start_time - current_time
                silence = temp_dir / f"silence_{i:04d}.mp3"
                subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", f"anullsrc=r=44100", "-t", str(gap), str(silence)], capture_output=True, check=True)
                audio_pieces.append(silence)
                current_time = start_time

            voice_file = temp_dir / f"voice_{i:04d}.wav"
            cmd = [get_python_exe(), "-m", "piper", "--model", model_path, "--output_file", str(voice_file), "--text", seg["text"]]
            subprocess.run(cmd, capture_output=True, check=True)

            if voice_file.exists() and voice_file.stat().st_size > 1000:
                audio_pieces.append(voice_file)
                dur = float(subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", str(voice_file)], capture_output=True, text=True).stdout.strip() or 0)
                current_time += dur
            else:
                _emit(progress_callback, f"    └─ Segment {i+1} fail → im lặng 1s")
                silent = temp_dir / f"silent_{i:04d}.mp3"
                subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc", "-t", "1", str(silent)], capture_output=True, check=True)
                audio_pieces.append(silent)
                current_time += 1.0

        _emit(progress_callback, "Đang ghép audio theo timing...")
        concat = temp_dir / "concat.txt"
        with open(concat, "w", encoding="utf-8") as f:
            for p in audio_pieces:
                f.write(f"file '{p.resolve()}'\n")

        subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c:a", "libmp3lame", "-b:a", "192k", str(output_path)], capture_output=True, check=True)

        _emit(progress_callback, f"✅ HOÀN TẤT! File voice: {output_path.name}")
        return output_path

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    print("=== PIPER TTS - TẠO VOICE OFFLINE + GPU (ĐÃ FIX) ===")
    srt = sys.argv[1] if len(sys.argv) > 1 else input("\nNhập đường dẫn file .vi.srt: ").strip()
    create_voice_from_srt(srt)
    input("\nNhấn Enter để thoát...")
