"""Tk-free helpers used by the GUI."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field


def human_size(nbytes: int) -> str:
    value: float = float(nbytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def parse_dnd_paths(data: str) -> list[str]:
    """Split tkdnd drop event data into individual file paths."""
    paths: list[str] = []
    buf = ""
    in_brace = False
    for ch in data:
        if ch == "{":
            in_brace = True
            continue
        if ch == "}":
            in_brace = False
            paths.append(buf)
            buf = ""
            continue
        if ch == " " and not in_brace:
            if buf:
                paths.append(buf)
                buf = ""
            continue
        buf += ch
    if buf:
        paths.append(buf)
    return paths


def is_dark_mode() -> bool:
    """Return True if the desktop is in dark mode (GTK/GNOME heuristic)."""
    try:
        result = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            capture_output=True, text=True, timeout=1,
        )
        if result.returncode == 0 and "dark" in result.stdout.lower():
            return True
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        result = subprocess.run(
            ["gsettings", "get", "org.gnome.desktop.interface", "gtk-theme"],
            capture_output=True, text=True, timeout=1,
        )
        if result.returncode == 0 and "dark" in result.stdout.lower():
            return True
    except (OSError, subprocess.TimeoutExpired):
        pass
    return False


STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_FAILED = "failed"

_STATUS_ICONS = {
    STATUS_PENDING: "○",
    STATUS_PROCESSING: "◐",
    STATUS_DONE: "✓",
    STATUS_FAILED: "✗",
}


@dataclass
class QueueItem:
    path: str
    size_bytes: int
    status: str = STATUS_PENDING
    output_path: str | None = None
    error_message: str | None = None

    @property
    def basename(self) -> str:
        return os.path.basename(self.path)

    def display_row(self) -> str:
        icon = _STATUS_ICONS.get(self.status, "•")
        return f"  {icon}  {self.basename}  ·  {human_size(self.size_bytes)}"


def format_queue_header(
    items: list[QueueItem],
    *,
    processing_index: int | None = None,
) -> str:
    if not items:
        return ""
    if processing_index is None:
        n = len(items)
        return f"{n} file{'s' if n != 1 else ''} queued"
    try:
        item = items[processing_index]
    except IndexError:
        return ""
    return f"Processing {processing_index + 1} of {len(items)}  ·  {item.basename}"


def summarize_completion(items: list[QueueItem]) -> str:
    done = sum(1 for i in items if i.status == STATUS_DONE)
    failed = sum(1 for i in items if i.status == STATUS_FAILED)
    if failed == 0 and done > 0:
        return f"✓ Saved {done} file{'s' if done != 1 else ''}"
    if done == 0 and failed > 0:
        return f"Failed: {failed} file{'s' if failed != 1 else ''}"
    return f"Done: {done} saved · {failed} failed"


class Palette:
    def __init__(self, dark: bool) -> None:
        self.dark = dark
        if dark:
            self.drop_bg = "#1f1f23"
            self.drop_bg_active = "#232744"
            self.drop_border = "#2e2e33"
            self.drop_text = "#f3f4f6"
            self.drop_hint = "#9ca3af"
            self.muted = "#9ca3af"
            self.error = "#f87171"
            self.success = "#4ade80"
            self.text_bg = "#111114"
            self.text_fg = "#e5e7eb"
            self.segment_track = "#1a1a1d"
            self.segment_bg = "#2c2c30"
            self.segment_fg = "#e5e7eb"
            self.accent = "#818cf8"
            self.accent_hover = "#6366f1"
            self.accent_fg = "#ffffff"
            self.accent_disabled = "#3f3f46"
            self.accent_disabled_fg = "#9ca3af"
        else:
            self.drop_bg = "#ffffff"
            self.drop_bg_active = "#eef0ff"
            self.drop_border = "#e5e7eb"
            self.drop_text = "#111827"
            self.drop_hint = "#6b7280"
            self.muted = "#6b7280"
            self.error = "#b91c1c"
            self.success = "#15803d"
            self.text_bg = "#fafafa"
            self.text_fg = "#111827"
            self.segment_track = "#e5e7eb"
            self.segment_bg = "#ffffff"
            self.segment_fg = "#4b5563"
            self.accent = "#6366f1"
            self.accent_hover = "#4f46e5"
            self.accent_fg = "#ffffff"
            self.accent_disabled = "#c7d2fe"
            self.accent_disabled_fg = "#ffffff"
