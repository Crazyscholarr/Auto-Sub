# 🎬 Crazyscholar @ SUB

Pipeline tự động chuyển đổi phụ đề phim tiếng Trung → tiếng Việt, sử dụng **Grok-3** + **faster-whisper**. Kèm công cụ tách giọng **Demucs v4** và tạo voice **Edge TTS**.

```
Video (.mp4/.mkv/...)  ──►  .zh.srt  ──►  .vi.srt
File .zh.srt           ──────────────►  .vi.srt
```

---

## ⚡ Tính năng chính

| Tính năng | Chi tiết |
| **Demucs v4 (Meta)** | Tách riêng giọng nói và nhạc nền với chất lượng cao nhất hiện nay (HTDemucs) |
| **Edge TTS** | Lồng tiếng tự động từ file `.vi.srt` bằng giọng AI Microsoft (Nam trầm, nữ trẻ...) |
| **Dịch song song** | 2 batch chạy đồng thời (`ThreadPoolExecutor`) giảm ~40% thời gian |
| **Pre-scan thông minh** | Grok-3 tự quét 80 dòng (đầu + giữa + cuối) để phát hiện tên nhân vật trước khi dịch |
| **Smart Retry** | Exponential backoff + jitter + đọc `Retry-After` header — ổn định với 503/429 |
| **Hậu kiểm tự động** | Phát hiện chữ Hán sót, tên riêng lệch, pinyin chưa dịch → tự dịch lại |
| **Glossary tự học** | Tự nhận diện tên nhân vật qua nhiều tập và lưu vào `_series_hanviet_glossary.json` |
| **GPU CUDA** | Ưu tiên RTX 3060 / CUDA float16 cho faster-whisper |

---

## 🚀 Cách dùng

### 1. Khởi chạy

```
run_gui.bat
```

### 2. Trong GUI

1. **Chọn input**: video, file `.zh.srt`, hoặc thư mục
2. **Điền xAI Key** nếu chưa lưu
3. **Bấm `Bắt Đầu`** — pipeline chạy 3 bước tự động:

```
Bước 1 │ Whisper nghe video → .zh.srt (CUDA float16)
Bước 2 │ Grok-3 quét tên nhân vật, vật phẩm, thuật ngữ
Bước 3 │ Grok-3 dịch song song → .vi.srt + hậu kiểm
```

### 3. Output

```
tên_file.zh.srt   ← Phụ đề tiếng Trung (từ Whisper)
tên_file.vi.srt   ← Phụ đề tiếng Việt (đã dịch + hậu kiểm)
```

---

## ⚙️ Cấu hình

### Mặc định

| Tham số | Giá trị |
|---|---|
| Model dịch | `grok-3` |
| Endpoint | `https://us-east-1.api.x.ai/v1/chat/completions` |
| Batch size | 30 segment/batch |
| Concurrent workers | 2 |
| Whisper model | `large-v3` |
| Whisper device | CUDA float16 (auto-detect) |
| Timeout | 180s |
| Max retries | 12 (exponential backoff) |

### Cách đổi cấu hình

**Cách 1** — Trực tiếp trong GUI (tự lưu vào `gui_settings.json`)

**Cách 2** — Tạo file `.env` cùng thư mục:

```env
XAI_API_KEY=xai-xxxxxxxxxxxx
XAI_MODEL=grok-3
XAI_ENDPOINT=https://us-east-1.api.x.ai/v1/chat/completions
```

---

## 🏗️ Quy trình bên trong

```
┌─ Input ──────────────────────────────────────────────────────┐
│  Video (.mp4/.mkv/...)  hoặc  File .zh.srt                  │
└──────────────────────────┬───────────────────────────────────┘
                           ▼
┌─ Bước 1: Whisper STT ───────────────────────────────────────┐
│  faster-whisper (large-v3, CUDA float16, VAD filter)        │
│  → Xuất .zh.srt + loại trùng lặp                           │
└──────────────────────────┬──────────────────────────────────┘
                           ▼
┌─ Bước 2: Pre-scan Agent ────────────────────────────────────┐
│  Grok-3 quét 80 dòng (30 đầu + 30 giữa + 20 cuối)          │
│  → Phát hiện tên nhân vật, vật phẩm, thuật ngữ             │
│  → Cập nhật glossary tự động                                │
└──────────────────────────┬──────────────────────────────────┘
                           ▼
┌─ Bước 3: Dịch song song ────────────────────────────────────┐
│  Grok-3 (parse chuẩn theo JSON index/lines)                 │
│  30 segment/batch × 2 batch song song                       │
│  → reference_pairs rolling để giữ ngữ cảnh                  │
└──────────────────────────┬──────────────────────────────────┘
                           ▼
┌─ Hậu kiểm ──────────────────────────────────────────────────┐
│  ✓ Chuẩn hóa tên riêng (秋意浓 ↔ Thu Ý Nùng)               │
│  ✓ Phát hiện chữ Hán sót, pinyin chưa dịch                 │
│  ✓ Sửa cụm dịch máy móc (giải谜 → giải đố)                │
│  ✓ Tự dịch lại các dòng đáng ngờ                            │
│  ✓ Tách/xuống dòng subtitle dài cho dễ đọc                  │
└──────────────────────────┬──────────────────────────────────┘
                           ▼
                    .vi.srt ✅
```

---

## 📂 Cấu trúc file

| File | Mô tả |
|---|---|
| `run_gui.bat` | Launcher Windows (tự tìm Python 3.10/3.11) |
| `zh_srt_gui.py` | Giao diện GUI (Tkinter, Neon Pro theme) |
| `auto_subtitle.py` | Core: nhận dạng, dịch, hậu kiểm (~2900 dòng) |
| `gui_settings.json` | Lưu cấu hình GUI (tự tạo) |
| `tach_giong.py` | Tách vocal bằng Demucs v4 (Meta) |
| `create_voice.py` | Lồng tiếng AI từ subtitle (Edge TTS) |
| `_series_hanviet_glossary.json` | Glossary nhân vật tự học (tự tạo theo thư mục) |
| `requirements.txt` | Dependencies |

---

## 📦 Cài đặt

**Yêu cầu**: Python 3.10+ · CUDA Toolkit · cuDNN

```bash
python -m pip install -r requirements.txt
```

> **Lưu ý GPU**: Cần cài [CUDA Toolkit](https://developer.nvidia.com/cuda-toolkit) và copy các file cuDNN (`cudnn_ops_infer64_8.dll`, `cublas64_12.dll`...) vào thư mục Python hoặc PATH.

---

## 📦 Công cụ độc lập

**1. Tách giọng nói (Demucs v4)**
Chạy: `python tach_giong.py`
→ Tự động tách `video.mp4` thành `video_vocal.wav` và `video_nhac_nen.wav`.

**2. Tạo lồng tiếng AI (Edge TTS)**
Chạy: `python create_voice.py`
→ Đọc `file.vi.srt`, sinh audio từng dòng và ghép lại khớp thời gian thực. Hỗ trợ giọng nam trầm, nam trẻ, nữ trẻ... mượt mà.

---

## 🔑 Rate Limits (xAI)

| Metric | Giới hạn |
|---|---|
| Requests per minute | 1.800 RPM |
| Tokens per minute | 10.000.000 TPM |
| Context window | 2.000.000 tokens |
| Input pricing | $2.00 / 1M tokens |
| Cached input | $0.20 / 1M tokens |
| Output pricing | $6.00 / 1M tokens |

---

## 🛡️ Xử lý lỗi

| Lỗi | Cách xử lý |
|---|---|
| **HTTP 503** (Server quá tải) | Exponential backoff: 3s → 6s → 12s → 24s... (max 90s, 12 lần) |
| **HTTP 429** (Rate limit) | Đọc `Retry-After` header + jitter random |
| **HTTP 403/1010** (Cloudflare) | Đổi endpoint sang `us-east-1.api.x.ai` |
| **JSON lỗi** | Retry tối đa 12 lần |
| **CUDA lỗi** | Hiển thị lỗi chi tiết để debug cuDNN/CUDA |
| **Không có audio** | Hướng dẫn dùng file .srt hoặc video có tiếng |
