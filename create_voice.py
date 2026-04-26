"""Tạo voice từ SRT bằng Edge-TTS (Phiên bản cực mạnh - Không chồng chéo)"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import shutil
import time
from pathlib import Path
from typing import Callable

ProgressCallback = Callable[[str], None]

# ================== CẤU HÌNH GIỌNG ==================
DEFAULT_VOICE = "vi-VN-NamMinhNeural"   # Nam trầm, hay nhất hiện nay

VOICES = {
    "nam_tram": "vi-VN-NamMinhNeural",
    "nam_tre": "vi-VN-HoangHaiNeural",
    "nu_tre": "vi-VN-HoaiMyNeural",
    "nu_diu": "vi-VN-MaiLanNeural",
}
# ===================================================

def get_python_exe() -> str:
    exe = sys.executable
    if "pythonw.exe" in exe.lower():
        exe = exe.replace("pythonw.exe", "python.exe")
    return exe


def _emit(callback: ProgressCallback | None, msg: str) -> None:
    print(msg)
    if callback is not None:
        callback(msg)


def clean_text(text: str) -> str:
    text = text.strip()
    if len(text) < 10:
        text += " vậy."
    if not text.endswith((".", "!", "?", "…")):
        text += "."
    return text


async def generate_voice(text: str, output_path: str, voice: str) -> bool:
    from edge_tts import Communicate
    for attempt in range(1, 6):
        try:
            communicate = Communicate(text, voice=voice, rate="+0%")
            await communicate.save(output_path)
            if Path(output_path).stat().st_size > 2000:
                return True
        except Exception:
            await asyncio.sleep(0.8 * attempt)
    return False


def create_voice_from_srt(
    srt_path: str | Path,
    *,
    voice_key: str = "nam_tram",
    output_path: str | Path | None = None,
    progress_callback: ProgressCallback | None = None,
) -> Path | None:
    srt_path = Path(srt_path).resolve()
    if not srt_path.is_file():
        _emit(progress_callback, f"Lỗi: File không tồn tại {srt_path}")
        return None

    voice = VOICES.get(voice_key, DEFAULT_VOICE)

    if output_path is None:
        output_path = srt_path.with_suffix(".mp3")
    output_path = Path(output_path)

    _emit(progress_callback, f"Đang dùng giọng: {voice}")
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
            segments.append({
                "start_sec": sum(x * int(t) for x, t in zip([3600, 60, 1, 0.001], start_str.replace(".", ":").split(":"))),
                "text": clean_text(text),
            })

    temp_dir = srt_path.parent / "_voice_temp"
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

            voice_file = temp_dir / f"voice_{i:04d}.mp3"
            success = asyncio.run(generate_voice(seg["text"], str(voice_file), voice))

            if success and voice_file.stat().st_size > 2000:
                audio_pieces.append(voice_file)
                # Lấy thời lượng thực tế
                dur = float(subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", str(voice_file)], capture_output=True, text=True).stdout.strip() or 0)
                current_time += dur
            else:
                _emit(progress_callback, f"    └─ Segment {i+1} fail → im lặng 1s")
                silent = temp_dir / f"silent_{i:04d}.mp3"
                subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc", "-t", "1", str(silent)], capture_output=True, check=True)
                audio_pieces.append(silent)
                current_time += 1.0

            time.sleep(1.8)   # Delay quan trọng để tránh lỗi API

        # Ghép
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
    print("=== EDGE TTS - TẠO VOICE (PHIÊN BẢN CUỐI CÙNG) ===")
    srt = sys.argv[1] if len(sys.argv) > 1 else input("\nNhập đường dẫn file .vi.srt: ").strip()
    create_voice_from_srt(srt)
    input("\nNhấn Enter để thoát...")
