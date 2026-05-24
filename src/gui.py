"""Tkinter UI with optional drag-and-drop for AudioBoost (Linux)."""

from __future__ import annotations

import os
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from ffmpeg_utils import FFmpegNotFoundError, find_ffmpeg
from gui_helpers import (
    Palette,
    QueueItem,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_PROCESSING,
    format_queue_header,
    human_size,
    is_dark_mode,
    parse_dnd_paths,
    summarize_completion,
)
from processor import (
    DEFAULT_TARGET,
    TARGETS,
    LoudnessTarget,
    NoAudioStreamError,
    ProcessingCancelled,
    ProcessingError,
    Processor,
)

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    _HAS_DND = True
except Exception:
    TkinterDnD = None  # type: ignore
    DND_FILES = None  # type: ignore
    _HAS_DND = False

WINDOW_WIDTH = 560
WINDOW_HEIGHT = 720

# Cross-platform fonts
_FONT_TITLE = ("Sans", 20, "bold")
_FONT_SUBTITLE = ("Sans", 11)
_FONT_BODY = ("Sans", 11)
_FONT_BOLD = ("Sans", 12, "bold")
_FONT_PASS = ("Sans", 13, "bold")
_FONT_SMALL = ("Sans", 10)
_FONT_MONO = ("Monospace", 10)

# Map FFmpeg progress labels → human-readable pass strings
_PASS_LABELS: dict[str, str] = {
    "Analyzing loudness…": "Pass 1 / 2  —  Analyzing loudness",
    "Processing audio…": "Pass 2 / 2  —  Encoding",
    "Processing audio, re-encoding video…": "Pass 2 / 2  —  Encoding (+ re-encoding video)",
    "Finalizing…": "Pass 2 / 2  —  Finalizing",
    "Done": "Done",
}


class AudioBoostApp:
    def __init__(self) -> None:
        self._dnd_enabled = False
        self.root = None  # type: ignore[assignment]
        if _HAS_DND:
            try:
                self.root = TkinterDnD.Tk()
                self._dnd_enabled = True
            except Exception:
                self.root = None  # type: ignore[assignment]
        if self.root is None:
            self.root = tk.Tk()

        self.palette = Palette(dark=is_dark_mode())

        self.root.title("AudioBoost")
        self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self.root.resizable(False, True)
        self.root.minsize(WINDOW_WIDTH, WINDOW_HEIGHT)

        self._queue: list[QueueItem] = []
        self._processor: Processor | None = None
        self._worker: threading.Thread | None = None
        self._current_target: LoudnessTarget = DEFAULT_TARGET
        self._segment_buttons: dict[LoudnessTarget, tk.Label] = {}
        self._segments_enabled: bool = True
        self._primary_enabled: bool = False
        self._pulse_job: str | None = None

        self._build_style()
        self._build_layout()

        self.root.after(100, self._check_ffmpeg_on_launch)

    # ---------- styling ----------

    def _build_style(self) -> None:
        style = ttk.Style(self.root)
        p = self.palette
        style.configure("Title.TLabel", font=_FONT_TITLE)
        style.configure("Subtitle.TLabel", foreground=p.muted, font=_FONT_SUBTITLE)
        style.configure("Muted.TLabel", foreground=p.muted, font=_FONT_BODY)
        style.configure("File.TLabel", font=_FONT_BODY)
        style.configure("Error.TLabel", foreground=p.error, font=_FONT_BODY)
        style.configure("Bold.TLabel", font=_FONT_PASS)
        style.configure("Success.TLabel", foreground=p.success, font=_FONT_PASS)
        style.configure("Ready.TLabel", foreground=p.accent, font=_FONT_BOLD)
        style.configure(
            "Accent.Horizontal.TProgressbar",
            troughcolor=p.segment_bg,
            background=p.accent,
        )

    # ---------- layout ----------

    def _build_layout(self) -> None:
        container = ttk.Frame(self.root, padding=(24, 20, 24, 20))
        container.pack(fill="both", expand=True)

        # Action row — packed FIRST so tkinter reserves bottom space before
        # top content fills downward. Packing side="bottom" last risks being
        # squeezed out when the content above overflows.
        action_row = ttk.Frame(container)
        action_row.pack(side="bottom", fill="x", pady=(16, 0))

        self.process_button = self._make_primary_button(
            action_row, "Boost Audio", self._on_process_clicked
        )
        self.process_button.pack(side="left")
        self._set_primary_enabled(False)

        self.cancel_button = ttk.Button(
            action_row, text="Cancel", command=self._on_cancel_clicked
        )
        self.show_button = ttk.Button(
            action_row, text="Show in Files", command=self._on_show_in_files
        )
        self.another_button = ttk.Button(
            action_row, text="Process another", command=self._reset_for_next
        )

        self._last_output: str | None = None

        # Progress row: bar + percentage label — packed second from bottom
        self.progress_row = ttk.Frame(container)
        self.progress_row.pack(side="bottom", fill="x", pady=(8, 0))

        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress = ttk.Progressbar(
            self.progress_row,
            mode="determinate",
            maximum=100,
            variable=self.progress_var,
            style="Accent.Horizontal.TProgressbar",
        )
        self.progress.pack(side="left", fill="x", expand=True)

        self.pct_label = ttk.Label(
            self.progress_row,
            text="",
            style="Muted.TLabel",
            width=5,
            anchor="e",
        )
        self.pct_label.pack(side="left", padx=(8, 0))

        # Header
        header = ttk.Frame(container)
        header.pack(fill="x")
        ttk.Label(header, text="AudioBoost", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text=(
                "Normalize quiet video audio without clipping. MP4, MOV, MKV, "
                "and WebM in; MP4 out. Video is copied untouched when the "
                "codec allows."
            ),
            style="Subtitle.TLabel",
            wraplength=WINDOW_WIDTH - 48,
            justify="left",
        ).pack(anchor="w", pady=(2, 0))

        self._build_target_selector(container)
        self._build_drop_zone(container)
        self._build_queue_list(container)

        # "Ready" hint — shown when files are queued but processing hasn't started
        self.ready_hint = ttk.Label(
            container,
            text="Ready — click Boost Audio to start",
            style="Ready.TLabel",
        )
        # not packed until a file is accepted

        # Pass label — bold, shown during processing and on completion
        self.pass_label = ttk.Label(container, text="", style="Bold.TLabel")
        # not packed until processing starts

        # Filename label — muted, shown during processing only
        self.status_label = ttk.Label(container, text="", style="Muted.TLabel")
        # not packed until processing starts

        # Inline error (file type / not-found errors)
        self.inline_error_var = tk.StringVar(value="")
        self.inline_error = ttk.Label(
            container, textvariable=self.inline_error_var, style="Error.TLabel"
        )

    # ---------- target selector ----------

    def _build_target_selector(self, parent: tk.Widget) -> None:
        p = self.palette
        section = ttk.Frame(parent)
        section.pack(fill="x", pady=(16, 0))
        ttk.Label(section, text="Loudness target", style="Muted.TLabel").pack(anchor="w")

        track = tk.Frame(section, bg=p.segment_track, highlightthickness=0, bd=0)
        track.pack(fill="x", pady=(8, 0), ipadx=3, ipady=3)

        last = len(TARGETS) - 1
        for idx, target in enumerate(TARGETS):
            text = f"{target.label}  {target.integrated_lufs:g}"
            seg = tk.Label(
                track,
                text=text,
                font=_FONT_BOLD,
                bg=p.segment_bg,
                fg=p.segment_fg,
                padx=8,
                pady=7,
                cursor="hand2",
            )
            pad = (0, 0) if idx == last else (0, 3)
            seg.pack(side="left", expand=True, fill="both", padx=pad)
            seg.bind("<Button-1>", lambda _e, t=target: self._on_target_selected(t))
            self._segment_buttons[target] = seg

        self._apply_segment_styles()

    # ---------- drop zone ----------

    def _build_drop_zone(self, parent: tk.Widget) -> None:
        p = self.palette
        drop_wrap = ttk.Frame(parent)
        drop_wrap.pack(fill="x", pady=(18, 0))

        self.drop_frame = tk.Frame(
            drop_wrap,
            bg=p.drop_bg,
            highlightthickness=2,
            highlightbackground=p.drop_border,
            highlightcolor=p.drop_border,
            height=160,
            bd=0,
        )
        self.drop_frame.pack(fill="x")
        self.drop_frame.pack_propagate(False)

        drop_inner = tk.Frame(self.drop_frame, bg=p.drop_bg)
        drop_inner.pack(expand=True)

        self.wave_canvas = tk.Canvas(
            drop_inner,
            width=154,
            height=44,
            bg=p.drop_bg,
            highlightthickness=0,
            bd=0,
        )
        self.wave_canvas.pack(pady=(0, 10))
        self._paint_wave(p.accent)

        drop_primary = "Drop a video here" if self._dnd_enabled else "Choose a video"
        self.drop_label = tk.Label(
            drop_inner,
            text=drop_primary,
            bg=p.drop_bg,
            fg=p.drop_text,
            font=_FONT_BOLD,
            cursor="hand2",
        )
        self.drop_label.pack()

        drop_secondary = (
            "or click to choose a file" if self._dnd_enabled else "click to browse"
        )
        self.drop_hint = tk.Label(
            drop_inner,
            text=drop_secondary,
            bg=p.drop_bg,
            fg=p.drop_hint,
            font=_FONT_SMALL,
            cursor="hand2",
        )
        self.drop_hint.pack(pady=(2, 0))

        for widget in (
            self.drop_frame, drop_inner, self.wave_canvas,
            self.drop_label, self.drop_hint,
        ):
            widget.bind("<Button-1>", lambda _e: self._open_file_picker())

        if self._dnd_enabled:
            self.drop_frame.drop_target_register(DND_FILES)  # type: ignore[attr-defined]
            self.drop_frame.dnd_bind("<<DropEnter>>", self._on_drop_enter)  # type: ignore[attr-defined]
            self.drop_frame.dnd_bind("<<DropLeave>>", self._on_drop_leave)  # type: ignore[attr-defined]
            self.drop_frame.dnd_bind("<<Drop>>", self._on_drop)  # type: ignore[attr-defined]

    _WAVE_HEIGHTS = (10, 18, 26, 34, 40, 44, 40, 34, 26, 18, 10)

    def _paint_wave(self, color: str) -> None:
        self.wave_canvas.delete("all")
        bar_w, gap = 8, 6
        total = len(self._WAVE_HEIGHTS) * bar_w + (len(self._WAVE_HEIGHTS) - 1) * gap
        x0 = (int(self.wave_canvas.cget("width")) - total) // 2
        canvas_h = int(self.wave_canvas.cget("height"))
        for i, h in enumerate(self._WAVE_HEIGHTS):
            x = x0 + i * (bar_w + gap)
            y_top = (canvas_h - h) // 2
            y_bot = y_top + h
            self.wave_canvas.create_rectangle(
                x, y_top, x + bar_w, y_bot,
                fill=color, outline=color,
            )

    # ---------- queue list ----------

    def _build_queue_list(self, parent: tk.Widget) -> None:
        p = self.palette
        self.queue_section = ttk.Frame(parent)

        header = ttk.Frame(self.queue_section)
        header.pack(fill="x", pady=(14, 0))
        self.queue_label_var = tk.StringVar(value="")
        self.queue_label = ttk.Label(
            header, textvariable=self.queue_label_var, style="File.TLabel"
        )
        self.queue_label.pack(side="left")
        self.clear_button = ttk.Button(
            header, text="Clear all", command=self._clear_selection
        )
        self.clear_button.pack(side="right")

        list_wrap = tk.Frame(self.queue_section, bg=p.drop_border, bd=0, highlightthickness=0)
        list_wrap.pack(fill="x", pady=(6, 0))

        self.file_listbox = tk.Listbox(
            list_wrap,
            height=4,
            bg=p.drop_bg,
            fg=p.drop_text,
            selectbackground=p.drop_bg,
            selectforeground=p.drop_text,
            highlightthickness=0,
            bd=0,
            activestyle="none",
            font=_FONT_BODY,
        )
        self.file_listbox.pack(side="left", fill="both", expand=True)
        self._listbox_scroll = ttk.Scrollbar(
            list_wrap, orient="vertical", command=self.file_listbox.yview
        )
        self.file_listbox.configure(yscrollcommand=self._listbox_scroll.set)

    def _status_color(self, status: str) -> str:
        p = self.palette
        return {
            STATUS_PENDING: p.drop_hint,
            STATUS_PROCESSING: p.accent,
            STATUS_DONE: p.success,
            STATUS_FAILED: p.error,
        }.get(status, p.drop_text)

    def _refresh_queue_list(self, processing_index: int | None = None) -> None:
        if not self._queue:
            if self.queue_section.winfo_ismapped():
                self.queue_section.pack_forget()
            self.queue_label_var.set("")
            return

        if not self.queue_section.winfo_ismapped():
            self.queue_section.pack(fill="x", after=self.drop_frame.master)

        self.queue_label_var.set(
            format_queue_header(self._queue, processing_index=processing_index)
        )

        self.file_listbox.delete(0, "end")
        for idx, item in enumerate(self._queue):
            self.file_listbox.insert("end", item.display_row())
            self.file_listbox.itemconfig(idx, foreground=self._status_color(item.status))

        visible_rows = int(self.file_listbox.cget("height"))
        if len(self._queue) > visible_rows:
            if not self._listbox_scroll.winfo_ismapped():
                self._listbox_scroll.pack(side="right", fill="y")
        else:
            if self._listbox_scroll.winfo_ismapped():
                self._listbox_scroll.pack_forget()

    # ---------- primary button + pulse ----------

    def _make_primary_button(self, parent: tk.Widget, text: str, command) -> tk.Label:
        p = self.palette
        btn = tk.Label(
            parent,
            text=text,
            font=_FONT_BOLD,
            bg=p.accent,
            fg=p.accent_fg,
            padx=22,
            pady=11,
            cursor="hand2",
        )
        btn.bind("<Button-1>", lambda _e: self._primary_click(command))
        btn.bind("<Enter>", lambda _e: self._hover_primary(True))
        btn.bind("<Leave>", lambda _e: self._hover_primary(False))
        return btn

    def _primary_click(self, command) -> None:
        if not self._primary_enabled:
            return
        p = self.palette
        self.process_button.configure(bg=p.accent_hover)
        self.process_button.after(90, lambda: self.process_button.configure(bg=p.accent))
        command()

    def _hover_primary(self, hovered: bool) -> None:
        if not self._primary_enabled:
            return
        p = self.palette
        self.process_button.configure(bg=p.accent_hover if hovered else p.accent)

    def _set_primary_enabled(self, enabled: bool) -> None:
        self._primary_enabled = enabled
        p = self.palette
        if enabled:
            self.process_button.configure(bg=p.accent, fg=p.accent_fg, cursor="hand2")
            self._start_pulse()
        else:
            self._stop_pulse()
            self.process_button.configure(
                bg=p.accent_disabled, fg=p.accent_disabled_fg, cursor="arrow"
            )

    def _start_pulse(self) -> None:
        self._stop_pulse()
        self._pulse_step(bright=False)

    def _stop_pulse(self) -> None:
        if self._pulse_job is not None:
            self.root.after_cancel(self._pulse_job)
            self._pulse_job = None

    def _pulse_step(self, bright: bool) -> None:
        if not self._primary_enabled:
            return
        p = self.palette
        self.process_button.configure(bg=p.accent_hover if bright else p.accent)
        self._pulse_job = self.root.after(600, self._pulse_step, not bright)

    # ---------- dynamic label helpers ----------

    def _show_ready_hint(self) -> None:
        """Show 'Ready — click Boost Audio' hint; hide pass label if visible."""
        if self.pass_label.winfo_ismapped():
            self.pass_label.pack_forget()
        if self.status_label.winfo_ismapped():
            self.status_label.pack_forget()
        if not self.ready_hint.winfo_ismapped():
            self.ready_hint.pack(anchor="w", pady=(12, 2))

    def _show_pass_label(self, text: str, style: str = "Bold.TLabel") -> None:
        """Show the pass/status label with given text; hide ready hint if visible."""
        if self.ready_hint.winfo_ismapped():
            self.ready_hint.pack_forget()
        self.pass_label.configure(text=text, style=style)
        if not self.pass_label.winfo_ismapped():
            self.pass_label.pack(anchor="w", pady=(12, 0))

    def _hide_all_status_labels(self) -> None:
        for w in (self.ready_hint, self.pass_label, self.status_label):
            if w.winfo_ismapped():
                w.pack_forget()

    # ---------- ffmpeg sanity ----------

    def _check_ffmpeg_on_launch(self) -> None:
        try:
            find_ffmpeg()
        except FFmpegNotFoundError:
            self._show_ffmpeg_missing_dialog()

    def _show_ffmpeg_missing_dialog(self) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("FFmpeg required")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(False, False)

        frame = ttk.Frame(dialog, padding=(22, 18, 22, 16))
        frame.pack()

        ttk.Label(frame, text="FFmpeg is required", font=("Sans", 13, "bold")).pack(anchor="w")
        ttk.Label(
            frame,
            text="Install FFmpeg, then relaunch AudioBoost:",
            style="Muted.TLabel",
            wraplength=360,
            justify="left",
        ).pack(anchor="w", pady=(6, 10))

        cmd = "sudo apt install ffmpeg"
        cmd_entry = tk.Entry(frame, width=34, font=_FONT_MONO, relief="solid", bd=1)
        cmd_entry.insert(0, cmd)
        cmd_entry.configure(state="readonly")
        cmd_entry.pack(anchor="w", ipady=4)

        ttk.Label(
            frame,
            text="(Or: sudo dnf install ffmpeg  /  sudo pacman -S ffmpeg)",
            style="Muted.TLabel",
            wraplength=360,
            justify="left",
        ).pack(anchor="w", pady=(4, 0))

        buttons = ttk.Frame(frame)
        buttons.pack(anchor="e", pady=(14, 0))
        ttk.Button(
            buttons,
            text="Copy command",
            command=lambda: self._copy_to_clipboard(cmd),
        ).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Quit", command=self.root.destroy).pack(side="left")

    def _copy_to_clipboard(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    # ---------- file selection ----------

    def _open_file_picker(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        paths = filedialog.askopenfilenames(
            title="Choose video(s)",
            filetypes=[
                ("Video files", "*.mp4 *.mov *.mkv *.webm *.m4v"),
                ("MP4", "*.mp4"),
                ("QuickTime / M4V", "*.mov *.m4v"),
                ("Matroska", "*.mkv"),
                ("WebM", "*.webm"),
                ("All files", "*.*"),
            ],
        )
        for path in paths:
            self._accept_file(path)

    def _paint_drop_zone(self, bg: str, border: str, wave_color: str) -> None:
        self.drop_frame.configure(
            bg=bg, highlightbackground=border, highlightcolor=border
        )
        for child in self.drop_frame.winfo_children():
            if isinstance(child, tk.Canvas):
                child.configure(bg=bg)
                continue
            try:
                child.configure(bg=bg)
            except tk.TclError:
                pass
            for sub in child.winfo_children():
                try:
                    sub.configure(bg=bg)
                except tk.TclError:
                    pass
        self._paint_wave(wave_color)

    def _on_drop_enter(self, _event) -> None:
        p = self.palette
        self._paint_drop_zone(p.drop_bg_active, p.accent, p.accent_hover)

    def _on_drop_leave(self, _event) -> None:
        p = self.palette
        self._paint_drop_zone(p.drop_bg, p.drop_border, p.accent)

    # ---------- target selector ----------

    def _on_target_selected(self, target: LoudnessTarget) -> None:
        if not self._segments_enabled:
            return
        if self._worker and self._worker.is_alive():
            return
        self._current_target = target
        self._apply_segment_styles()

    def _apply_segment_styles(self) -> None:
        p = self.palette
        for target, seg in self._segment_buttons.items():
            if target is self._current_target:
                seg.configure(bg=p.accent, fg=p.accent_fg)
            else:
                seg.configure(bg=p.segment_bg, fg=p.segment_fg)

    def _set_segments_enabled(self, enabled: bool) -> None:
        self._segments_enabled = enabled
        cursor = "hand2" if enabled else "arrow"
        for seg in self._segment_buttons.values():
            seg.configure(cursor=cursor)

    def _on_drop(self, event) -> None:
        self._on_drop_leave(event)
        paths = parse_dnd_paths(event.data)
        for path in paths:
            self._accept_file(path)

    def _accept_file(self, path: str) -> None:
        self._clear_error()
        if not os.path.isfile(path):
            self._show_error("File not found.")
            return
        if not path.lower().endswith((".mp4", ".mov", ".mkv", ".webm", ".m4v")):
            self._show_error("Unsupported file. Drop an MP4, MOV, MKV, or WebM.")
            return
        if any(item.path == path for item in self._queue):
            return

        try:
            size_bytes = os.path.getsize(path)
        except OSError:
            size_bytes = 0

        self._queue.append(QueueItem(path=path, size_bytes=size_bytes))
        self._set_primary_enabled(True)
        self.progress_var.set(0.0)
        self.pct_label.configure(text="")
        self._show_ready_hint()
        self._hide_completion_buttons()
        self._refresh_queue_list()

    def _clear_selection(self) -> None:
        self._queue.clear()
        self._set_primary_enabled(False)
        self.progress_var.set(0.0)
        self.pct_label.configure(text="")
        self._hide_all_status_labels()
        self._clear_error()
        self._hide_completion_buttons()
        self._refresh_queue_list()

    # ---------- inline error ----------

    def _show_error(self, message: str) -> None:
        self.inline_error_var.set(message)
        if not self.inline_error.winfo_ismapped():
            self.inline_error.pack(anchor="w", pady=(6, 0))

    def _clear_error(self) -> None:
        self.inline_error_var.set("")
        if self.inline_error.winfo_ismapped():
            self.inline_error.pack_forget()

    # ---------- processing ----------

    def _on_process_clicked(self) -> None:
        if not self._queue:
            return
        self._clear_error()
        self._hide_completion_buttons()
        self.progress_var.set(0.0)
        self.pct_label.configure(text="—")
        target = self._current_target

        self._show_pass_label(f"Starting…  ({target.integrated_lufs:g} LUFS)")
        if self.status_label.winfo_ismapped():
            self.status_label.pack_forget()

        self._set_primary_enabled(False)
        self._set_segments_enabled(False)
        self.cancel_button.pack(side="left", padx=(8, 0))

        for item in self._queue:
            item.status = STATUS_PENDING
            item.error_message = None
            item.output_path = None
        self._refresh_queue_list()

        self._processor = Processor()
        queue_snapshot = list(self._queue)
        self._worker = threading.Thread(
            target=self._worker_main,
            args=(queue_snapshot, target),
            daemon=True,
        )
        self._worker.start()

    def _on_cancel_clicked(self) -> None:
        if self._processor:
            self._processor.cancel()
        self._show_pass_label("Cancelling…", style="Muted.TLabel")
        self.cancel_button.configure(state="disabled")

    def _worker_main(self, items: list[QueueItem], target: LoudnessTarget) -> None:
        assert self._processor is not None
        for idx, item in enumerate(items):
            if self._processor._cancelled:
                break

            self.root.after(0, self._on_item_start, idx, item)

            def progress_cb(label: str, pct: float, _idx: int = idx) -> None:
                self.root.after(0, self._apply_progress, label, pct, _idx)

            try:
                result = self._processor.process_file(item.path, progress_cb, target=target)
            except ProcessingCancelled:
                self.root.after(0, self._on_item_cancelled, idx, item)
                break
            except FFmpegNotFoundError:
                self.root.after(0, self._show_ffmpeg_missing_dialog)
                self.root.after(0, self._on_item_failed, idx, item,
                                "FFmpeg not found.", "", False)
                break
            except NoAudioStreamError as exc:
                self.root.after(0, self._on_item_failed, idx, item, str(exc), "", False)
            except ProcessingError as exc:
                self.root.after(0, self._on_item_failed, idx, item,
                                str(exc), exc.stderr_tail, True)
            except Exception as exc:
                self.root.after(0, self._on_item_failed, idx, item,
                                f"Unexpected error: {exc}", "", True)
            else:
                self.root.after(0, self._on_item_done, idx, item, result.output_path, target)

        self.root.after(0, self._on_batch_complete)

    # ---------- progress updates ----------

    def _apply_progress(self, label: str, pct: float, idx: int) -> None:
        if pct < 0:
            self.progress.configure(mode="indeterminate")
            self.progress.start(12)
            self.pct_label.configure(text="—")
        else:
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.progress_var.set(pct)
            self.pct_label.configure(text=f"{pct:.0f}%")

        pass_text = _PASS_LABELS.get(label, label)
        self._show_pass_label(pass_text)

        try:
            item = self._queue[idx]
        except IndexError:
            return

        self.status_label.configure(text=item.basename, style="Muted.TLabel")
        if not self.status_label.winfo_ismapped():
            self.status_label.pack(anchor="w", pady=(2, 4))

    # ---------- per-item lifecycle ----------

    def _on_item_start(self, idx: int, item: QueueItem) -> None:
        try:
            self._queue[idx].status = STATUS_PROCESSING
        except IndexError:
            return
        self._refresh_queue_list(processing_index=idx)

    def _on_item_done(
        self, idx: int, item: QueueItem, output_path: str, target: LoudnessTarget
    ) -> None:
        if idx < len(self._queue):
            self._queue[idx].status = STATUS_DONE
            self._queue[idx].output_path = output_path
        self._refresh_queue_list(processing_index=idx)

    def _on_item_failed(
        self, idx: int, item: QueueItem,
        message: str, stderr_tail: str, show_details: bool,
    ) -> None:
        if idx < len(self._queue):
            self._queue[idx].status = STATUS_FAILED
            self._queue[idx].error_message = message
        self._refresh_queue_list(processing_index=idx)
        if show_details and stderr_tail:
            self._show_error_dialog(f"{item.basename}: {message}", stderr_tail)

    def _on_item_cancelled(self, idx: int, item: QueueItem) -> None:
        self._refresh_queue_list(processing_index=None)

    # ---------- batch complete ----------

    def _on_batch_complete(self) -> None:
        self.progress.stop()
        self.progress.configure(mode="determinate")
        self.cancel_button.pack_forget()
        self.cancel_button.configure(state="normal")
        self._set_segments_enabled(True)

        any_processed = any(
            item.status in (STATUS_DONE, STATUS_FAILED) for item in self._queue
        )

        if not any_processed:
            # Cancelled before any file finished
            self._show_pass_label("Cancelled", style="Muted.TLabel")
            if self.status_label.winfo_ismapped():
                self.status_label.pack_forget()
            self.pct_label.configure(text="")
            self.progress_var.set(0.0)
            if self._queue:
                self._set_primary_enabled(True)
                self._show_ready_hint()
            self._refresh_queue_list()
            return

        all_done = all(i.status == STATUS_DONE for i in self._queue)
        summary = summarize_completion(self._queue)
        self._show_pass_label(
            summary,
            style="Success.TLabel" if all_done else "Muted.TLabel",
        )
        if self.status_label.winfo_ismapped():
            self.status_label.pack_forget()
        self.pct_label.configure(text="100%" if all_done else "")
        self.progress_var.set(100.0)

        saved = [i for i in self._queue if i.status == STATUS_DONE and i.output_path]
        self._last_output = saved[0].output_path if saved else None
        self._show_completion_buttons(any_saved=bool(saved))
        self._refresh_queue_list()

        if saved:
            self._post_notification("AudioBoost done", f"Saved {len(saved)} file(s)")

    # ---------- notifications ----------

    def _post_notification(self, title: str, message: str) -> None:
        try:
            subprocess.run(
                ["notify-send", title, message],
                check=False, capture_output=True, timeout=3,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass

    # ---------- error dialog ----------

    def _show_error_dialog(self, message: str, stderr_tail: str) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("Processing error")
        dialog.transient(self.root)
        dialog.geometry("580x380")

        frame = ttk.Frame(dialog, padding=(18, 16, 18, 14))
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text=message, font=("Sans", 12, "bold")).pack(anchor="w")
        ttk.Label(frame, text="Last lines from FFmpeg", style="Muted.TLabel").pack(
            anchor="w", pady=(6, 6)
        )

        text_frame = ttk.Frame(frame)
        text_frame.pack(fill="both", expand=True)
        scrollbar = ttk.Scrollbar(text_frame)
        scrollbar.pack(side="right", fill="y")
        text = tk.Text(
            text_frame, height=12, wrap="none", font=_FONT_MONO,
            yscrollcommand=scrollbar.set, relief="solid", bd=1,
            bg=self.palette.text_bg, fg=self.palette.text_fg,
        )
        text.pack(side="left", fill="both", expand=True)
        scrollbar.configure(command=text.yview)

        tail_lines = stderr_tail.splitlines()[-20:]
        text.insert("1.0", "\n".join(tail_lines))
        text.configure(state="disabled")

        buttons = ttk.Frame(frame)
        buttons.pack(anchor="e", pady=(12, 0))
        ttk.Button(
            buttons,
            text="Copy error",
            command=lambda: self._copy_to_clipboard("\n".join(tail_lines)),
        ).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Close", command=dialog.destroy).pack(side="left")

    # ---------- completion buttons ----------

    def _show_completion_buttons(self, *, any_saved: bool = True) -> None:
        if any_saved:
            self.show_button.pack(side="left", padx=(0, 8))
        self.another_button.pack(side="left")

    def _hide_completion_buttons(self) -> None:
        self.show_button.pack_forget()
        self.another_button.pack_forget()

    def _on_show_in_files(self) -> None:
        if not self._last_output or not os.path.exists(self._last_output):
            return
        directory = os.path.dirname(self._last_output)
        try:
            subprocess.run(["xdg-open", directory], check=False)
        except FileNotFoundError:
            pass

    def _reset_for_next(self) -> None:
        self._clear_selection()
        self._last_output = None

    # ---------- entry ----------

    def run(self) -> None:
        self.root.mainloop()


def run_app(initial_file: str | None = None) -> None:
    app = AudioBoostApp()
    if initial_file and os.path.isfile(initial_file):
        app.root.after(150, lambda: app._accept_file(initial_file))
    app.run()
