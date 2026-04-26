from __future__ import annotations

import json
import queue
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from types import SimpleNamespace


class _NullConsoleStream:
    def write(self, _text: str) -> int:
        return 0

    def flush(self) -> None:
        return None

    def isatty(self) -> bool:
        return False


if sys.stdout is None:
    sys.stdout = _NullConsoleStream()
if sys.stderr is None:
    sys.stderr = _NullConsoleStream()

from auto_subtitle import (
    DEFAULT_TRANSLATION_BASE_URL,
    DEFAULT_TRANSLATION_MODEL,
    SubtitleError,
    discover_media_files,
    generate_for_files,
    is_video_file,
)
from subtitle_splitter import DEFAULT_SPLIT_MINUTES, discover_split_targets, split_subtitle_file


APP_TITLE = "Crazyscholar @ SUB"
APP_SUBTITLE = "Video -> .zh.srt + .vi.srt  |  .zh.srt -> .vi.srt  |  3 buoc tu dong: STT → Grok scan → Dich"
SETTINGS_PATH = Path(__file__).with_name("gui_settings.json")
TRANSLATION_MODEL_OPTIONS = ["grok-3", "grok-3-mini", "grok-4-0709", "grok-4-fast-reasoning"]
THINK_MODE_OPTIONS = ["off", "low", "high"]
APP_SUBTITLE = "Video/.zh.srt -> xuat zh.srt, vi.srt, hoac ca hai  |  3 buoc tu dong: STT -> Grok scan -> Dich"
OUTPUT_MODE_OPTIONS = [
    "Mac dinh",
    "Chi zh.srt",
    "Chi vi.srt",
    "zh.srt + vi.srt",
]
OUTPUT_MODE_LABEL_TO_VALUE = {
    "Mac dinh": "auto",
    "Chi zh.srt": "zh_only",
    "Chi vi.srt": "vi_only",
    "zh.srt + vi.srt": "zh_vi",
}
OUTPUT_MODE_VALUE_TO_LABEL = {value: label for label, value in OUTPUT_MODE_LABEL_TO_VALUE.items()}

BG = "#06080f"
SURFACE = "#0e1520"
SURFACE_ALT = "#131e30"
SURFACE_SOFT = "#0a1019"
BORDER = "#1e2f47"
TEXT = "#ddeeff"
MUTED = "#6a87ae"
ACCENT = "#00e5ff"        # Cyan neon — INFO
ACCENT_ALT = "#39ff14"   # Neon green — SUCCESS
SUCCESS = "#39ff14"      # Neon green
WARNING = "#ffd700"      # Gold
ERROR = "#ff2244"        # Bright red
BUTTON_TEXT = "#030810"
ENTRY_BG = "#080d17"
LOG_BG = "#050c14"
LOG_PRESCAN = "#ff00ff"  # Magenta — prescan table highlight


def render_percent_text(percent: int) -> str:
    return f"{max(0, min(100, int(percent)))}%"


class SubtitleGui:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.configure(bg=BG)
        self.root.report_callback_exception = self._handle_gui_exception
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_requested)
        self._configure_window()

        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.worker: threading.Thread | None = None
        self.current_percent = 0
        self.target_percent = 0
        self.processing_animation = False

        self.path_var = tk.StringVar()
        self.selected_inputs: list[str] = []
        self.recursive_var = tk.BooleanVar(value=False)
        self.auto_learn_glossary_var = tk.BooleanVar(value=True)
        self.model_var = tk.StringVar(value="large-v3")
        self.beam_size_var = tk.StringVar(value="5")
        self.vad_filter_var = tk.BooleanVar(value=False)
        self.output_mode_var = tk.StringVar(value="Mac dinh")
        self.initial_prompt_var = tk.StringVar()
        self.translation_model_var = tk.StringVar(value=DEFAULT_TRANSLATION_MODEL)
        self.translation_reasoning_effort_var = tk.StringVar(value="off")
        self.translation_base_url_var = tk.StringVar(value=DEFAULT_TRANSLATION_BASE_URL)
        self.translation_api_key_var = tk.StringVar()
        self.show_api_key_var = tk.BooleanVar(value=False)
        self.tts_voice_var = tk.StringVar(value="nam_tram")
        self.header_var = tk.StringVar()
        self.status_var = tk.StringVar(
            value="Chon video, file .zh.srt, hoac thu muc. Output mode cho phep xuat chi zh.srt, chi vi.srt, hoac ca hai."
        )
        self.progress_text_var = tk.StringVar(value=render_percent_text(0))
        self.ready_chip_var = tk.StringVar(value="READY")
        self._save_settings_after_id: str | None = None
        self._chip_pulse_phase = False

        self.start_button: tk.Button | None = None
        self.file_button: tk.Button | None = None
        self.files_button: tk.Button | None = None
        self.folder_button: tk.Button | None = None
        self.split_button: tk.Button | None = None
        self.api_key_entry: tk.Entry | None = None
        self.status_label: ttk.Label | None = None
        self.chip_label: tk.Label | None = None
        self.log_box: tk.Text | None = None
        self.progress_bar: ttk.Progressbar | None = None

        self._load_settings()
        self._build_styles()
        self._build_layout()
        self._bind_shortcuts()
        self._bind_setting_autosave()
        self._update_clock()
        self._pump_events()
        self._animate_progress()
        self._animate_chip()

    def _handle_gui_exception(self, exc_type, exc_value, exc_traceback) -> None:
        import traceback

        self.processing_animation = False
        self.status_var.set(f"Loi GUI: {exc_value}")
        self._append_log("Loi GUI khong lam tat app:")
        for line in traceback.format_exception(exc_type, exc_value, exc_traceback):
            for part in line.rstrip().splitlines():
                self._append_log(part)
        self._set_chip_state("ERROR")
        self._set_running_state(False)
        self.worker = None

    def _on_close_requested(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            self._append_log("Dang chay job. Neu muon thoat, hay doi job xong hoac dong app thu cong sau.")
            self.status_var.set("App dang xu ly. Khong tu dong tat giua luc dang chay.")
            return
        self.root.destroy()

    def _selected_output_mode(self) -> str:
        return OUTPUT_MODE_LABEL_TO_VALUE.get(self.output_mode_var.get(), "auto")

    def _describe_output_note(self, files: list[Path]) -> str:
        mode = self._selected_output_mode()
        if mode == "zh_only":
            return ".zh.srt"
        if mode == "vi_only":
            return ".vi.srt"
        if mode == "zh_vi":
            return ".zh.srt + .vi.srt"
        return ".zh.srt + .vi.srt" if any(is_video_file(path) for path in files) else ".vi.srt"

    def _compact_log_message(self, message: str) -> str:
        normalized = " ".join(str(message).split())
        if len(normalized) <= 360:
            return normalized
        head = normalized[:220].rstrip()
        tail = normalized[-110:].lstrip()
        omitted = max(0, len(normalized) - len(head) - len(tail))
        return f"{head} ... [rut gon {omitted} ky tu] ... {tail}"

    def _configure_window(self) -> None:
        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()
        width = min(screen_width - 70, max(1080, int(screen_width * 0.76)))
        height = min(screen_height - 28, max(820, int(screen_height * 0.96)))
        x = max(24, (screen_width - width) // 2)
        y = max(8, (screen_height - height) // 2 - 2)
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self.root.minsize(1000, 860)

    def _load_settings(self) -> None:
        if not SETTINGS_PATH.exists():
            return
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except Exception:
            return

        if isinstance(data, dict):
            self.path_var.set(str(data.get("path", "") or ""))
            self.recursive_var.set(bool(data.get("recursive", False)))
            self.auto_learn_glossary_var.set(bool(data.get("auto_learn_glossary", True)))
            self.model_var.set(str(data.get("model", self.model_var.get()) or self.model_var.get()))
            self.beam_size_var.set(str(data.get("beam_size", self.beam_size_var.get()) or self.beam_size_var.get()))
            self.vad_filter_var.set(bool(data.get("vad_filter", True)))
            saved_output_mode = str(data.get("output_mode", "auto") or "auto")
            self.output_mode_var.set(OUTPUT_MODE_VALUE_TO_LABEL.get(saved_output_mode, "Mac dinh"))
            self.initial_prompt_var.set(str(data.get("initial_prompt", "") or ""))
            self.translation_model_var.set(
                str(data.get("translation_model", self.translation_model_var.get()) or self.translation_model_var.get())
            )
            self.translation_reasoning_effort_var.set(
                str(data.get("translation_reasoning_effort", self.translation_reasoning_effort_var.get()) or self.translation_reasoning_effort_var.get())
            )
            self.translation_base_url_var.set(
                str(data.get("translation_base_url", self.translation_base_url_var.get()) or self.translation_base_url_var.get())
            )
            self.translation_api_key_var.set(str(data.get("translation_api_key", "") or ""))
            self.tts_voice_var.set(str(data.get("tts_voice", self.tts_voice_var.get()) or self.tts_voice_var.get()))

    def _save_settings(self) -> None:
        persisted_path = "" if len(self.selected_inputs) > 1 else self.path_var.get().strip()
        payload = {
            "path": persisted_path,
            "recursive": self.recursive_var.get(),
            "auto_learn_glossary": self.auto_learn_glossary_var.get(),
            "model": self.model_var.get().strip(),
            "beam_size": self.beam_size_var.get().strip(),
            "vad_filter": self.vad_filter_var.get(),
            "output_mode": OUTPUT_MODE_LABEL_TO_VALUE.get(self.output_mode_var.get(), "auto"),
            "initial_prompt": self.initial_prompt_var.get().strip(),
            "translation_model": self.translation_model_var.get().strip(),
            "translation_reasoning_effort": self.translation_reasoning_effort_var.get().strip(),
            "translation_base_url": self.translation_base_url_var.get().strip(),
            "translation_api_key": self.translation_api_key_var.get().strip(),
            "tts_voice": self.tts_voice_var.get().strip(),
        }
        SETTINGS_PATH.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def _build_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("App.TFrame", background=BG)
        style.configure("Card.TFrame", background=SURFACE, borderwidth=0)
        style.configure("CardAlt.TFrame", background=SURFACE_ALT, borderwidth=0)
        style.configure("Title.TLabel", background=BG, foreground=TEXT, font=("Segoe UI Semibold", 22))
        style.configure("Subtitle.TLabel", background=BG, foreground=MUTED, font=("Segoe UI", 10))
        style.configure("Chip.TLabel", background=BG, foreground=ACCENT_ALT, font=("Consolas", 10, "bold"))
        style.configure("CardTitle.TLabel", background=SURFACE, foreground=TEXT, font=("Segoe UI Semibold", 13))
        style.configure("CardHint.TLabel", background=SURFACE, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("Body.TLabel", background=SURFACE, foreground=TEXT, font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background=SURFACE, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("Strong.TLabel", background=SURFACE, foreground=ACCENT_ALT, font=("Consolas", 11, "bold"))
        style.configure("Surface.TLabel", background=SURFACE_ALT, foreground=TEXT, font=("Segoe UI", 10))
        style.configure(
            "Sub.Horizontal.TProgressbar",
            troughcolor="#050c14",
            background="#00e5ff",
            bordercolor="#050c14",
            lightcolor="#39ff14",
            darkcolor="#006aff",
            thickness=22,
        )
        style.configure(
            "App.TCombobox",
            fieldbackground=ENTRY_BG,
            background=SURFACE_ALT,
            foreground=TEXT,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            arrowsize=14,
            padding=6,
        )
        style.map(
            "App.TCombobox",
            fieldbackground=[("readonly", ENTRY_BG)],
            foreground=[("readonly", TEXT)],
            selectbackground=[("readonly", ENTRY_BG)],
            selectforeground=[("readonly", TEXT)],
        )
        style.configure(
            "App.TCheckbutton",
            background=SURFACE,
            foreground=TEXT,
            font=("Segoe UI", 10),
            indicatorcolor=SURFACE_ALT,
            indicatordiameter=14,
            padding=2,
        )
        style.map(
            "App.TCheckbutton",
            background=[("active", SURFACE)],
            foreground=[("active", TEXT)],
        )

    def _build_layout(self) -> None:
        outer = ttk.Frame(self.root, style="App.TFrame", padding=10)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)

        self._build_header(outer)

        content = ttk.Frame(outer, style="App.TFrame")
        content.grid(row=1, column=0, sticky="nsew", pady=(10, 0))
        content.columnconfigure(0, weight=7)
        content.columnconfigure(1, weight=5)
        content.rowconfigure(0, weight=0)
        content.rowconfigure(1, weight=0)
        content.rowconfigure(2, weight=28)

        self._build_input_card(content)
        self._build_api_card(content)
        self._build_progress_card(content)
        self._build_log_card(content)

    def _build_header(self, parent: ttk.Frame) -> None:
        header = ttk.Frame(parent, style="App.TFrame")
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)

        title_wrap = ttk.Frame(header, style="App.TFrame")
        title_wrap.grid(row=0, column=0, sticky="w")

        ttk.Label(title_wrap, text=APP_TITLE, style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(title_wrap, text=APP_SUBTITLE, style="Subtitle.TLabel").grid(row=1, column=0, sticky="w", pady=(6, 0))

        right_wrap = ttk.Frame(header, style="App.TFrame")
        right_wrap.grid(row=0, column=1, sticky="e")
        self.chip_label = tk.Label(
            right_wrap,
            textvariable=self.ready_chip_var,
            bg="#123127",
            fg=ACCENT_ALT,
            font=("Consolas", 10, "bold"),
            padx=10,
            pady=4,
        )
        self.chip_label.grid(row=0, column=0, sticky="e")
        ttk.Label(right_wrap, textvariable=self.header_var, style="Subtitle.TLabel").grid(row=1, column=0, sticky="e", pady=(6, 0))

    def _build_card_shell(
        self,
        parent: ttk.Frame,
        *,
        row: int,
        column: int,
        title: str,
        hint: str,
        columnspan: int = 1,
        sticky: str = "nsew",
        pady: tuple[int, int] = (0, 8),
    ) -> ttk.Frame:
        card = ttk.Frame(parent, style="Card.TFrame", padding=8)
        card.grid(row=row, column=column, columnspan=columnspan, sticky=sticky, padx=(0 if column == 0 else 16, 0), pady=pady)
        ttk.Label(card, text=title, style="CardTitle.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(card, text=hint, style="CardHint.TLabel").grid(row=1, column=0, sticky="w", pady=(0, 4))
        return card

    def _build_input_card(self, parent: ttk.Frame) -> None:
        card = self._build_card_shell(
            parent,
            row=0,
            column=0,
            columnspan=2,
            title="Input & Run  —  3 Buoc Tu Dong",
            hint="[1] Whisper tu nghe video ra .zh.srt  •  [2] Grok-3 tu quet ten nhan vat  •  [3] Tu dich ra .vi.srt",
        )
        card.columnconfigure(0, weight=1)
        card.columnconfigure(1, weight=0)
        card.columnconfigure(2, weight=0)
        card.columnconfigure(3, weight=0)
        card.columnconfigure(4, weight=0)
        card.columnconfigure(5, weight=0)
        card.columnconfigure(6, weight=0)
        card.columnconfigure(7, weight=0)
        card.columnconfigure(8, weight=0)
        card.columnconfigure(9, weight=0)

        ttk.Label(card, text="Input", style="Body.TLabel").grid(row=2, column=0, sticky="w")
        path_entry = self._make_entry(card, self.path_var)
        path_entry.grid(row=3, column=0, sticky="ew", pady=(2, 0), ipady=6)

        self.demucs_button = self._make_button(card, "🎵 SFX Aggressive", self.run_demucs, variant="secondary")
        self.demucs_button.grid(row=3, column=1, sticky="ew", padx=(10, 0), pady=(2, 0))

        self.tts_button = self._make_button(card, "🎙️ Voice (Edge)", self.run_tts, variant="secondary")
        self.tts_button.grid(row=3, column=2, sticky="ew", padx=(8, 0), pady=(2, 0))

        self.piper_button = self._make_button(card, "🎙️ Voice (Piper)", self.run_piper, variant="secondary")
        self.piper_button.grid(row=3, column=3, sticky="ew", padx=(8, 0), pady=(2, 0))

        self.file_button = self._make_button(card, "Chon File", self.choose_file, variant="secondary")
        self.file_button.grid(row=3, column=4, sticky="ew", padx=(8, 0), pady=(2, 0))
        self.files_button = self._make_button(card, "Chon Nhieu File", self.choose_files, variant="secondary")
        self.files_button.grid(row=3, column=5, sticky="ew", padx=(8, 0), pady=(2, 0))
        self.split_button = self._make_button(card, "Chia Sub 20P", self.run_split_subtitles, variant="secondary")
        self.split_button.grid(row=3, column=6, sticky="ew", padx=(8, 0), pady=(2, 0))
        self.folder_button = self._make_button(card, "Chon Thu Muc", self.choose_folder, variant="secondary")
        self.folder_button.grid(row=3, column=7, sticky="ew", padx=(8, 0), pady=(2, 0))

        self.start_button = self._make_button(card, "Bat Dau", self.start, variant="primary")
        self.start_button.grid(row=3, column=8, sticky="ew", padx=(10, 0), pady=(2, 0))

        ttk.Label(card, text="Recognition", style="Body.TLabel").grid(row=4, column=0, sticky="w", pady=(6, 0))
        control_wrap = ttk.Frame(card, style="Card.TFrame")
        control_wrap.grid(row=5, column=0, columnspan=4, sticky="w", pady=(2, 0))

        # Whisper model size
        model_box = ttk.Combobox(
            control_wrap,
            textvariable=self.model_var,
            values=["tiny", "base", "small", "medium", "large-v3"],
            state="readonly",
            style="App.TCombobox",
            width=16,
        )
        model_box.pack(side="left")

        # Beam size: lower = faster, higher = more accurate
        ttk.Label(control_wrap, text="Beam", style="Body.TLabel").pack(side="left", padx=(14, 4))
        beam_box = ttk.Combobox(
            control_wrap,
            textvariable=self.beam_size_var,
            values=["1", "2", "3", "4", "5"],
            state="readonly",
            style="App.TCombobox",
            width=4,
        )
        beam_box.pack(side="left")

        ttk.Label(control_wrap, text="Xuat", style="Body.TLabel").pack(side="left", padx=(14, 4))
        output_mode_box = ttk.Combobox(
            control_wrap,
            textvariable=self.output_mode_var,
            values=OUTPUT_MODE_OPTIONS,
            state="readonly",
            style="App.TCombobox",
            width=16,
        )
        output_mode_box.pack(side="left")

        ttk.Checkbutton(
            control_wrap,
            text="Quet thu muc con",
            variable=self.recursive_var,
            style="App.TCheckbutton",
        ).pack(side="left", padx=(14, 0))
        ttk.Checkbutton(
            control_wrap,
            text="Loc im lang (VAD)",
            variable=self.vad_filter_var,
            style="App.TCheckbutton",
        ).pack(side="left", padx=(14, 0))
        ttk.Checkbutton(
            control_wrap,
            text="[Buoc 2] Grok tu quet ten nhan vat (khuyen dung)",
            variable=self.auto_learn_glossary_var,
            style="App.TCheckbutton",
        ).pack(side="left", padx=(14, 0))

        ttk.Label(control_wrap, text="|  TTS Voice", style="Body.TLabel").pack(side="left", padx=(14, 4))
        voice_box = ttk.Combobox(
            control_wrap,
            textvariable=self.tts_voice_var,
            values=["nam_tram", "nam_tre", "nu_tre", "nu_diu", "nu_truong_thanh"],
            state="readonly",
            style="App.TCombobox",
            width=16,
        )
        voice_box.pack(side="left")

        hint_box = ttk.Frame(card, style="CardAlt.TFrame", padding=6)
        hint_box.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(4, 0))
        hint_box.columnconfigure(0, weight=1)
        ttk.Label(
            hint_box,
            text="Beam 1-2: nhanh nhat. Beam 3: can bang. Beam 5: uu tien it sot loi hon. Xuat: Mac dinh / Chi zh.srt / Chi vi.srt / zh.srt + vi.srt. VAD bat len se nhanh hon nhung de sot cau nho.",
            style="Surface.TLabel",
        ).grid(row=0, column=0, sticky="w")

        # ── Initial Prompt for Whisper (tuy chon nang cao) ──────────────────────────────
        ttk.Label(
            card,
            text="Initial Prompt (Whisper)  —  Tuy chon nang cao, co the de trong",
            style="Body.TLabel",
        ).grid(row=7, column=0, sticky="w", pady=(6, 0))
        initial_prompt_entry = self._make_entry(card, self.initial_prompt_var)
        initial_prompt_entry.grid(row=8, column=0, columnspan=4, sticky="ew", pady=(2, 0), ipady=5)

        hint_prompt = ttk.Frame(card, style="CardAlt.TFrame", padding=6)
        hint_prompt.grid(row=9, column=0, columnspan=4, sticky="ew", pady=(4, 0))
        hint_prompt.columnconfigure(0, weight=1)
        ttk.Label(
            hint_prompt,
            text=(
                "[Tuy chon] Neu chua dich series nay lan nao, co the nhap truoc ten nhan vat (vi du: Giang Tam, S147). "
                "Neu DE TRONG: Buoc 2 (Grok tu quet) se tu dong cat nghia thuong ngu va thuat ngu cho ban — khong can nhap tay."
            ),
            style="Surface.TLabel",
            wraplength=900,
            justify="left",
        ).grid(row=0, column=0, sticky="w")

    def _build_api_card(self, parent: ttk.Frame) -> None:
        card = self._build_card_shell(
            parent,
            row=1,
            column=0,
            title="Translation Settings",
            hint="Dung de cau hinh model dich, endpoint, va xAI key.",
        )
        card.columnconfigure(0, weight=1)

        ttk.Label(card, text="Mode Grok", style="Body.TLabel").grid(row=2, column=0, sticky="w")
        model_box = ttk.Combobox(
            card,
            textvariable=self.translation_model_var,
            values=TRANSLATION_MODEL_OPTIONS,
            state="normal",
            style="App.TCombobox",
        )
        model_box.grid(row=3, column=0, sticky="ew", pady=(2, 0), ipady=5)

        ttk.Label(card, text="Think Mode", style="Body.TLabel").grid(row=4, column=0, sticky="w", pady=(4, 0))
        think_box = ttk.Combobox(
            card,
            textvariable=self.translation_reasoning_effort_var,
            values=THINK_MODE_OPTIONS,
            state="readonly",
            style="App.TCombobox",
        )
        think_box.grid(row=5, column=0, sticky="ew", pady=(2, 0), ipady=5)

        ttk.Label(card, text="API Base", style="Body.TLabel").grid(row=6, column=0, sticky="w", pady=(4, 0))
        base_entry = self._make_entry(card, self.translation_base_url_var)
        base_entry.grid(row=7, column=0, sticky="ew", pady=(2, 0), ipady=5)

        foot = ttk.Frame(card, style="CardAlt.TFrame", padding=6)
        foot.grid(row=8, column=0, sticky="ew", pady=(6, 0))
        ttk.Label(
            foot,
            text="Think mode chi ap dung chac chan cho grok-3-mini. grok-3 thi de off la an toan nhat.",
            style="Surface.TLabel",
        ).grid(row=0, column=0, sticky="w")

    def _build_progress_card(self, parent: ttk.Frame) -> None:
        card = self._build_card_shell(
            parent,
            row=1,
            column=1,
            title="Progress",
            hint="Tien trinh xu ly, hau kiem, va ket qua theo thoi gian thuc.",
        )
        card.columnconfigure(0, weight=1)
        card.rowconfigure(4, weight=1)

        info_box = ttk.Frame(card, style="CardAlt.TFrame", padding=8)
        info_box.grid(row=2, column=0, sticky="ew")
        info_box.columnconfigure(0, weight=1)
        ttk.Label(info_box, text="Info", style="Body.TLabel").grid(row=0, column=0, sticky="w")
        self.status_label = ttk.Label(
            info_box,
            textvariable=self.status_var,
            style="Surface.TLabel",
            wraplength=430,
            justify="left",
        )
        self.status_label.grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Label(info_box, textvariable=self.progress_text_var, style="Strong.TLabel").grid(row=0, column=1, rowspan=2, sticky="e")

        self.progress_bar = ttk.Progressbar(
            card,
            style="Sub.Horizontal.TProgressbar",
            orient="horizontal",
            mode="determinate",
            maximum=100,
            value=0,
        )
        self.progress_bar.grid(row=3, column=0, sticky="ew", pady=(8, 0), ipady=6)

        key_card = ttk.Frame(card, style="CardAlt.TFrame", padding=8)
        key_card.grid(row=4, column=0, sticky="sew", pady=(8, 0))
        key_card.columnconfigure(0, weight=1)
        key_row = ttk.Frame(key_card, style="CardAlt.TFrame")
        key_row.grid(row=0, column=0, sticky="ew")
        key_row.columnconfigure(0, weight=1)
        ttk.Label(key_row, text="xAI Key", style="Body.TLabel").grid(row=0, column=0, sticky="w")
        toggle = self._make_button(key_row, "An/Hien", self.toggle_api_key_visibility, variant="ghost")
        toggle.grid(row=0, column=1, sticky="e")

        self.api_key_entry = self._make_entry(key_card, self.translation_api_key_var, show="*")
        self.api_key_entry.grid(row=1, column=0, sticky="ew", pady=(4, 0), ipady=5)

    def _build_log_card(self, parent: ttk.Frame) -> None:
        card = self._build_card_shell(
            parent,
            row=2,
            column=0,
            columnspan=2,
            title="Activity Log",
            hint="Theo doi cac lo subtitle, loi mang, va canh bao hau kiem.",
            sticky="nsew",
            pady=(0, 0),
        )
        card.columnconfigure(0, weight=1)
        card.rowconfigure(2, weight=1)

        log_shell = tk.Frame(card, bg=LOG_BG, highlightthickness=1, highlightbackground=BORDER)
        log_shell.grid(row=2, column=0, sticky="nsew", pady=(8, 0))
        log_shell.grid_columnconfigure(0, weight=1)
        log_shell.grid_rowconfigure(0, weight=1)

        self.log_box = tk.Text(
            log_shell,
            height=38,
            bg=LOG_BG,
            fg="#d8e3f6",
            insertbackground=TEXT,
            relief="flat",
            wrap="word",
            font=("Consolas", 12),
            padx=12,
            pady=12,
            borderwidth=0,
        )
        self.log_box.grid(row=0, column=0, sticky="nsew")
        self.log_box.configure(state="disabled")
        # Neon log colors
        self.log_box.tag_configure("info",    foreground="#00e5ff")                  # Cyan — INFO
        self.log_box.tag_configure("warn",    foreground="#ffd700")                  # Gold — WARNING
        self.log_box.tag_configure("error",   foreground="#ff2244", font=("Consolas", 10, "bold"))  # Red bold — ERROR
        self.log_box.tag_configure("success", foreground="#39ff14")                  # Neon green — SUCCESS
        self.log_box.tag_configure("accent",  foreground="#ffd700")                  # Gold — PROCESSING
        self.log_box.tag_configure("prescan", foreground="#ff00ff", font=("Consolas", 10, "bold"))  # Magenta — NHAN VAT table

        scrollbar = tk.Scrollbar(log_shell, command=self.log_box.yview, bg=SURFACE_ALT, troughcolor=LOG_BG, relief="flat")
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.log_box.configure(yscrollcommand=scrollbar.set)

    def _make_entry(self, parent: tk.Misc, variable: tk.StringVar, *, show: str | None = None) -> tk.Entry:
        return tk.Entry(
            parent,
            textvariable=variable,
            bg=ENTRY_BG,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            font=("Consolas", 11),
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
            borderwidth=0,
            show=show or "",
        )

    def _make_button(self, parent: tk.Misc, text: str, command, *, variant: str) -> tk.Button:
        palette = {
            "primary": {"bg": ACCENT_ALT, "fg": BUTTON_TEXT, "activebackground": "#8ff7d6"},
            "secondary": {"bg": SURFACE_ALT, "fg": TEXT, "activebackground": "#22304a"},
            "ghost": {"bg": SURFACE, "fg": ACCENT, "activebackground": SURFACE_ALT},
        }[variant]
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=palette["bg"],
            fg=palette["fg"],
            activebackground=palette["activebackground"],
            activeforeground=palette["fg"],
            relief="flat",
            borderwidth=0,
            font=("Segoe UI Semibold", 10),
            padx=16,
            pady=10,
            cursor="hand2",
        )

    def _set_running_state(self, running: bool) -> None:
        state = "disabled" if running else "normal"
        for button in (
            self.start_button,
            self.file_button,
            self.files_button,
            self.folder_button,
            self.split_button,
            self.demucs_button,
            self.tts_button,
            self.piper_button,
        ):
            if button is not None:
                button.configure(state=state)

    def _set_chip_state(self, state: str) -> None:
        palette = {
            "READY": ("#123127", ACCENT_ALT),
            "RUNNING": ("#17315a", ACCENT),
            "DONE": ("#143322", SUCCESS),
            "WARNING": ("#3a2d14", WARNING),
            "ERROR": ("#3d1621", ERROR),
        }
        bg, fg = palette.get(state, palette["READY"])
        self.ready_chip_var.set(state)
        if self.chip_label is not None:
            self.chip_label.configure(bg=bg, fg=fg)

    def _animate_chip(self) -> None:
        if self.chip_label is not None and self.ready_chip_var.get() == "RUNNING":
            self._chip_pulse_phase = not self._chip_pulse_phase
            self.chip_label.configure(bg="#1b3d72" if self._chip_pulse_phase else "#17315a")
        self.root.after(500, self._animate_chip)

    def _bind_shortcuts(self) -> None:
        self.root.bind("<Control-o>", lambda _event: self.choose_file())
        self.root.bind("<Control-O>", lambda _event: self.choose_file())
        self.root.bind("<Control-Shift-f>", lambda _event: self.choose_files())
        self.root.bind("<Control-Shift-F>", lambda _event: self.choose_files())
        self.root.bind("<Control-Shift-s>", lambda _event: self.run_split_subtitles())
        self.root.bind("<Control-Shift-S>", lambda _event: self.run_split_subtitles())
        self.root.bind("<Control-Shift-O>", lambda _event: self.choose_folder())
        self.root.bind("<Control-Return>", lambda _event: self.start())

    def _bind_setting_autosave(self) -> None:
        variables = (
            self.path_var,
            self.recursive_var,
            self.auto_learn_glossary_var,
            self.model_var,
            self.beam_size_var,
            self.vad_filter_var,
            self.output_mode_var,
            self.initial_prompt_var,
            self.translation_model_var,
            self.translation_reasoning_effort_var,
            self.translation_base_url_var,
            self.translation_api_key_var,
            self.tts_voice_var,
        )
        for variable in variables:
            variable.trace_add("write", self._schedule_save_settings)

    def _schedule_save_settings(self, *_args) -> None:
        if self._save_settings_after_id is not None:
            self.root.after_cancel(self._save_settings_after_id)
        self._save_settings_after_id = self.root.after(400, self._save_settings_debounced)

    def _save_settings_debounced(self) -> None:
        self._save_settings_after_id = None
        self._save_settings()

    def toggle_api_key_visibility(self) -> None:
        self.show_api_key_var.set(not self.show_api_key_var.get())
        if self.api_key_entry is not None:
            self.api_key_entry.configure(show="" if self.show_api_key_var.get() else "*")

    def _update_clock(self) -> None:
        now = datetime.now()
        self.header_var.set(now.strftime("%H:%M  |  %A, %d/%m/%Y"))
        self.root.after(1000, self._update_clock)

    def _pump_events(self) -> None:
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "progress":
                    stage, percent, message = payload
                    self.target_percent = int(percent)
                    self.status_var.set(message)
                    self._append_log(message)
                    self.processing_animation = stage in {"transcribing", "file_start", "translating", "quality_retry", "prescan"}
                    if stage in {"starting", "scan_done", "file_start", "transcribing", "translating", "quality_retry", "prescan", "prescan_table"}:
                        self._set_chip_state("RUNNING")
                    elif stage in {"quality_warning", "file_error"}:
                        self._set_chip_state("WARNING")
                    if stage == "finished":
                        self.processing_animation = False
                        self.target_percent = 100
                        self.current_percent = min(self.current_percent, 100)
                        self._set_progress(100)
                    elif stage == "file_error":
                        self.processing_animation = False
                elif event == "done":
                    success, message = payload
                    self.processing_animation = False
                    self._set_progress(100 if success else self.current_percent)
                    self.status_var.set(message)
                    self._append_log(message)
                    self._set_chip_state("DONE" if success else "WARNING")
                elif event == "error":
                    self.processing_animation = False
                    self.status_var.set(str(payload))
                    self._append_log(str(payload))
                    self._set_chip_state("ERROR")
                elif event == "unlock":
                    self.worker = None
                    self._set_running_state(False)
        except queue.Empty:
            pass

        self.root.after(120, self._pump_events)

    def _animate_progress(self) -> None:
        if self.current_percent < self.target_percent:
            self.current_percent += 1
            self._set_progress(self.current_percent)
        elif self.processing_animation and self.current_percent < 94:
            self.current_percent += 1
            self._set_progress(self.current_percent)

        self.root.after(140, self._animate_progress)

    def _set_progress(self, percent: int) -> None:
        percent = max(0, min(100, int(percent)))
        self.current_percent = percent
        if self.progress_bar is not None:
            self.progress_bar["value"] = percent
        self.progress_text_var.set(render_percent_text(percent))

    def _append_log(self, message: str) -> None:
        if self.log_box is None:
            return
        stamp = datetime.now().strftime("%H:%M:%S")
        compact_message = self._compact_log_message(message)
        lowered = compact_message.lower()
        tag = "info"
        if any(token in lowered for token in ("loi", "error", "failed", "khong the", "[!]")):
            tag = "error"
        elif any(token in lowered for token in ("warn", "can xem lai", "dang ngo")):
            tag = "warn"
        elif any(token in compact_message for token in ("[NHAN VAT]", "[VAT PHAM", "[Pre-scan]")):
            tag = "prescan"
        elif any(token in lowered for token in ("hoan tat", "da tao file", "da dich xong", "da tu sua", "da tu kiem tra", "da tu hoc glossary", "da don", "da canh chinh subtitle", "da hau tinh chinh timing", "pre-scan da lap bang", "pre-scan hoan tat")):
            tag = "success"
        elif any(token in lowered for token in ("dang xu ly", "dang dich", "dang nhan dang", "dang nap", "tim thay", "grok-3 dang", "buoc 1", "buoc 2", "buoc 3", "whisper dang", "gpu", "cuda")):
            tag = "accent"
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{stamp}] ", ("info",))
        self.log_box.insert("end", compact_message + "\n", (tag,))
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def choose_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Chon video hoac file SRT",
            filetypes=[
                ("Video/SRT", "*.mp4 *.mkv *.mov *.avi *.wmv *.webm *.m4v *.flv *.mpeg *.mpg *.srt"),
                ("All files", "*.*"),
            ],
        )
        if path:
            self.selected_inputs = [path]
            self.path_var.set(path)
            self._save_settings()

    def choose_files(self) -> None:
        paths = list(
            filedialog.askopenfilenames(
                title="Chon nhieu video hoac file SRT",
                filetypes=[
                    ("Video/SRT", "*.mp4 *.mkv *.mov *.avi *.wmv *.webm *.m4v *.flv *.mpeg *.mpg *.srt"),
                    ("All files", "*.*"),
                ],
            )
        )
        if not paths:
            return

        if len(paths) == 1:
            self.selected_inputs = [paths[0]]
            self.path_var.set(paths[0])
        else:
            self.selected_inputs = paths
            preview = ", ".join(Path(path).name for path in paths[:3])
            if len(paths) > 3:
                preview += f", ... (+{len(paths) - 3} file)"
            self.path_var.set(f"Da chon {len(paths)} file: {preview}")
        self.recursive_var.set(False)
        self._save_settings()

    def choose_folder(self) -> None:
        path = filedialog.askdirectory(title="Chon thu muc video hoac SRT")
        if path:
            self.selected_inputs = [path]
            self.path_var.set(path)
            self.recursive_var.set(True)
            self._save_settings()

    def _resolve_input_targets(self) -> list[str]:
        raw_path = self.path_var.get().strip()
        if len(self.selected_inputs) > 1:
            if raw_path.startswith("Da chon "):
                return list(self.selected_inputs)
            self.selected_inputs = []
        elif len(self.selected_inputs) == 1:
            if not raw_path or raw_path == self.selected_inputs[0]:
                return list(self.selected_inputs)
            self.selected_inputs = []

        return [raw_path] if raw_path else []

    def run_split_subtitles(self) -> None:
        targets = self._resolve_input_targets()
        split_targets = discover_split_targets(targets, recursive=self.recursive_var.get())
        if not split_targets:
            messagebox.showwarning(
                "Loi",
                "Ban can chon file .vi.srt, nhieu file .vi.srt, hoac thu muc chua .vi.srt de chia sub.",
            )
            return

        self.status_var.set(
            f"Dang khoi tao chia subtitle thanh tung file con {int(DEFAULT_SPLIT_MINUTES)} phut..."
        )
        self._append_log("\n--- BAT DAU CHIA SUBTITLE ---")
        if len(split_targets) == 1:
            self._append_log(f"File sub: {split_targets[0]}")
        else:
            self._append_log(f"So file .vi.srt can chia: {len(split_targets)}")
        self._set_running_state(True)
        self._set_chip_state("RUNNING")
        self.worker = threading.Thread(
            target=self._run_split_job,
            args=(split_targets,),
            daemon=True,
        )
        self.worker.start()

    def _run_split_job(self, split_targets: list[Path]) -> None:
        try:
            total = len(split_targets)
            completed = 0
            skipped = 0

            for index, target in enumerate(split_targets, start=1):
                percent = int(((index - 1) / max(1, total)) * 100)
                self.events.put(
                    (
                        "progress",
                        (
                            "file_start",
                            percent,
                            f"Dang chia sub {index}/{total}: {target.name}",
                        ),
                    )
                )
                result = split_subtitle_file(target, chunk_minutes=DEFAULT_SPLIT_MINUTES)
                if result.outputs:
                    completed += 1
                    self.events.put(
                        (
                            "progress",
                            (
                                "finished",
                                int((index / max(1, total)) * 100),
                                f"Da chia {target.name} thanh {len(result.outputs)} file con ({int(DEFAULT_SPLIT_MINUTES)} phut/file).",
                            ),
                        )
                    )
                else:
                    skipped += 1
                    message = result.skipped_reason or "Khong the chia file nay."
                    self.events.put(
                        (
                            "progress",
                            (
                                "quality_warning",
                                int((index / max(1, total)) * 100),
                                f"Bo qua {target.name}: {message}",
                            ),
                        )
                    )

            if completed == 0:
                self.events.put(
                    (
                        "done",
                        (
                            False,
                            f"Khong co file nao du dai de chia thanh part {int(DEFAULT_SPLIT_MINUTES)} phut.",
                        ),
                    )
                )
            else:
                message = (
                    f"Hoan tat chia sub. Da xu ly {completed}/{total} file .vi.srt"
                    f" thanh tung part {int(DEFAULT_SPLIT_MINUTES)} phut."
                )
                if skipped:
                    message += f" Bo qua {skipped} file ngan."
                self.events.put(("done", (True, message)))
        except Exception as exc:
            self.events.put(("error", f"Loi chia subtitle: {exc}"))
        finally:
            self.events.put(("unlock", None))

    def _collect_video_targets_for_audio_tools(self) -> list[Path]:
        input_targets = self._resolve_input_targets()
        return [path for path in discover_media_files(input_targets, self.recursive_var.get()) if is_video_file(path)]

    def run_demucs(self) -> None:
        video_targets = self._collect_video_targets_for_audio_tools()
        if not video_targets:
            messagebox.showwarning(
                "Loi",
                "Ban can chon it nhat 1 file video, nhieu video, hoac thu muc chua video truoc khi chay SFX Aggressive!",
            )
            return

        if len(video_targets) == 1:
            status_message = f"Dang khoi tao SFX Aggressive cho {video_targets[0].name}..."
        else:
            status_message = f"Dang khoi tao SFX Aggressive hang loat cho {len(video_targets)} video..."
        self.status_var.set(status_message)
        self._append_log("\n--- BAT DAU SFX AGGRESSIVE ---")
        if len(video_targets) == 1:
            self._append_log(f"File goc: {video_targets[0]}")
        else:
            preview = ", ".join(path.name for path in video_targets[:5])
            if len(video_targets) > 5:
                preview += f", ... (+{len(video_targets) - 5} file)"
            self._append_log(f"Da nhan {len(video_targets)} video de xu ly: {preview}")
        self._set_running_state(True)
        self._set_chip_state("RUNNING")
        self.worker = threading.Thread(
            target=self._run_demucs_job,
            args=(video_targets,),
            daemon=True,
        )
        self.worker.start()

    def _run_demucs_job(self, video_targets: list[Path]) -> None:
        try:
            from tach_giong import separate_vocals

            total = len(video_targets)
            completed = 0

            for index, target in enumerate(video_targets, start=1):
                base_percent = int(((index - 1) / max(1, total)) * 100)
                self.events.put(
                    (
                        "progress",
                        (
                            "file_start",
                            base_percent,
                            f"Dang xu ly SFX {index}/{total}: {target.name}",
                        ),
                    )
                )

                def progress(msg: str, *, current=index, total_count=total) -> None:
                    base = ((current - 1) / max(1, total_count)) * 100
                    self.events.put(("progress", ("translating", int(base), f"[{current}/{total_count}] {msg}")))

                final_video = separate_vocals(str(target), progress_callback=progress)
                if final_video:
                    completed += 1
                    self.events.put(
                        (
                            "progress",
                            (
                            "finished",
                                int((index / max(1, total)) * 100),
                                f"Da xu ly xong {target.name} -> {final_video.name}",
                            ),
                        )
                    )
                else:
                    self.events.put(
                        (
                            "progress",
                            (
                            "quality_warning",
                                int((index / max(1, total)) * 100),
                                f"Khong the xu ly SFX cho {target.name} (xem them trong log).",
                            ),
                        )
                    )

            if completed == 0:
                self.events.put(("done", (False, "[error] Khong the xu ly SFX cho bat ky video nao.")))
            else:
                self.events.put(
                    (
                        "done",
                        (
                            True,
                            f"Hoan tat SFX Aggressive. Da xu ly {completed}/{total} video.",
                        ),
                    )
                )
        except Exception as e:
            self.events.put(("error", f"Loi SFX Aggressive: {e}"))
        finally:
            self.events.put(("unlock", None))

    def run_tts(self) -> None:
        targets = self._resolve_input_targets()
        target = targets[0] if len(targets) == 1 else ""
        if not target or not target.endswith(".vi.srt"):
            messagebox.showwarning("Loi", "Ban can chon file phu de Tieng Viet da dich xong (*.vi.srt) de tao voice!")
            return
        
        self.status_var.set(f"Dang khoi tao Edge TTS de tao giong cho {Path(target).name}...")
        self._append_log("\n--- BAT DAU TAO VOICE (TTS) ---")
        self._append_log(f"File sub: {target}")
        self._set_running_state(True)
        self.worker = threading.Thread(target=self._run_tts_job, args=(target,), daemon=True)
        self.worker.start()

    def _run_tts_job(self, target: str) -> None:
        try:
            self.events.put(("progress", ("starting", 5, "Dang kiem tra Edge TTS...")))
            from create_voice import create_voice_from_srt
            
            def progress(msg: str) -> None:
                self.events.put(("progress", ("translating", self.current_percent, msg)))

            voice = self.tts_voice_var.get().strip() or "nam_tram"
            out_path = create_voice_from_srt(target, voice_key=voice, progress_callback=progress)
            
            if out_path:
                self.events.put(("done", (True, f"Thanh cong! Da tao file Voice: {out_path.name}")))
            else:
                self.events.put(("done", (False, "[error] Khong the tao Voice (xem chi tiet trong log).")))
        except Exception as e:
            self.events.put(("error", f"Loi tao TTS: {e}"))
        finally:
            self.events.put(("unlock", None))

    def run_piper(self) -> None:
        targets = self._resolve_input_targets()
        target = targets[0] if len(targets) == 1 else ""
        if not target or not target.endswith(".vi.srt"):
            messagebox.showwarning("Loi", "Ban can chon file phu de Tieng Viet da dich xong (*.vi.srt) de tao voice!")
            return
        
        self.status_var.set(f"Dang khoi tao Piper TTS de tao giong cho {Path(target).name}...")
        self._append_log("\n--- BAT DAU TAO VOICE (PIPER OFFLINE) ---")
        self._append_log(f"File sub: {target}")
        self._set_running_state(True)
        self.worker = threading.Thread(target=self._run_piper_job, args=(target,), daemon=True)
        self.worker.start()

    def _run_piper_job(self, target: str) -> None:
        try:
            self.events.put(("progress", ("starting", 5, "Dang kiem tra Piper TTS...")))
            from create_voice_piper import create_voice_from_srt
            
            def progress(msg: str) -> None:
                self.events.put(("progress", ("translating", self.current_percent, msg)))

            out_path = create_voice_from_srt(target, progress_callback=progress)
            
            if out_path:
                self.events.put(("done", (True, f"Thanh cong! Da tao file Voice: {out_path.name}")))
            else:
                self.events.put(("done", (False, "[error] Khong the tao Voice Piper (xem chi tiet trong log).")))
        except Exception as e:
            self.events.put(("error", f"Loi tao Piper TTS: {e}"))
        finally:
            self.events.put(("unlock", None))

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            self.status_var.set("Tien trinh dang chay. Hay doi no hoan tat.")
            return

        targets = self._resolve_input_targets()
        if not targets:
            self.status_var.set("Ban chua chon video, file .srt, hoac thu muc.")
            self._set_chip_state("WARNING")
            return

        missing_targets = [path for path in targets if not Path(path).exists()]
        if missing_targets:
            self.status_var.set("Co duong dan khong ton tai.")
            self._set_chip_state("ERROR")
            return

        self._save_settings()
        self._set_running_state(True)
        self._set_chip_state("RUNNING")

        if self.log_box is not None:
            self.log_box.configure(state="normal")
            self.log_box.delete("1.0", "end")
            self.log_box.configure(state="disabled")

        self.current_percent = 0
        self.target_percent = 5
        self._set_progress(0)
        self.processing_animation = False
        self.status_var.set("Dang khoi tao tien trinh xu ly subtitle...")
        if len(targets) == 1:
            self._append_log(f"Da nhan input: {targets[0]}")
        else:
            preview = ", ".join(Path(path).name for path in targets[:5])
            if len(targets) > 5:
                preview += f", ... (+{len(targets) - 5} file)"
            self._append_log(f"Da nhan {len(targets)} input: {preview}")
        self._append_log(f"[GPU] Auto-detect: se uu tien CUDA float16 (RTX 3060). Fallback CPU int8 neu khong co GPU.")

        self.worker = threading.Thread(target=self._run_job, args=(targets,), daemon=True)
        self.worker.start()

    def _run_job(self, targets: list[str]) -> None:
        try:
            beam = max(1, int(self.beam_size_var.get() or "3"))
        except ValueError:
            beam = 3
        has_video_input = any(is_video_file(Path(target)) for target in targets if Path(target).exists())
        output_mode = self._selected_output_mode()
        translation_batch_size = 12 if has_video_input else 24
        if self.translation_reasoning_effort_var.get().strip().lower() == "high":
            translation_batch_size = max(10, translation_batch_size - 4)
        args = SimpleNamespace(
            inputs=list(targets),
            recursive=self.recursive_var.get(),
            output_dir=None,
            formats=["srt"],
            backend="auto",
            model=self.model_var.get() or "large-v3",
            language="zh",
            task="transcribe",
            device="auto",
            compute_type="float16",
            beam_size=beam,
            vad_filter=self.vad_filter_var.get(),
            overwrite=True,
            output_mode=output_mode,
            translate_to=None if output_mode == "zh_only" else "vi",
            translation_provider="xai",
            translation_api_key=self.translation_api_key_var.get().strip(),
            translation_base_url=self.translation_base_url_var.get().strip(),
            translation_model=self.translation_model_var.get().strip(),
            translation_reasoning_effort=self.translation_reasoning_effort_var.get().strip(),
            translation_batch_size=translation_batch_size,
            auto_learn_glossary=self.auto_learn_glossary_var.get(),
            initial_prompt=self.initial_prompt_var.get().strip(),
        )

        def callback(stage: str, percent: int, message: str) -> None:
            self.events.put(("progress", (stage, percent, message)))

        try:
            files = discover_media_files(args.inputs, args.recursive)
            if not files:
                raise SubtitleError("Khong tim thay video hoac file .srt hop le de xu ly.")

            output_note = self._describe_output_note(files)
            self.events.put(("progress", ("scan_done", 5, f"Tim thay {len(files)} input de xu ly de xuat {output_note}.")))
            completed = generate_for_files(args, files, progress_callback=callback)
            if completed == 0:
                self.events.put(("done", (False, f"Khong tao duoc file {output_note} nao.")))
            else:
                self.events.put(("done", (True, f"Hoan tat. Da tao {completed}/{len(files)} input ra {output_note}.")))
        except Exception as exc:  # noqa: BLE001
            self.events.put(("error", f"Loi: {exc}"))
        finally:
            self.events.put(("unlock", None))


def main() -> None:
    root = tk.Tk()
    SubtitleGui(root)
    root.mainloop()


if __name__ == "__main__":
    main()
