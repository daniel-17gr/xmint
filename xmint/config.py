"""Configuration loading and atomic persistence for xmint."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import tempfile
from typing import Any, List, Optional

DEFAULT_CONFIG_PATH = Path.home() / ".config/xmint/config.json"

_DEFAULT_EXCLUDED_APPS = [
    "keepassxc",
    "bitwarden",
    "1password",
    "seahorse",
    "gcr-prompter",
    "gnome-keyring",
]

_DEFAULT_TERMINAL_APPS = [
    "gnome-terminal",
    "xfce4-terminal",
    "kitty",
    "alacritty",
    "tilix",
    "konsole",
    "terminator",
    "wezterm",
    "xterm",
    "urxvt",
    "st",
    "foot",
    "guake",
    "mate-terminal",
    "qterminal",
]

_VALID_POSITIONS = ("cursor", "center")


@dataclass
class Config:
    """User configuration for xmint."""

    hotkey: str = "<Super>v"
    auto_paste: bool = True
    position: str = "cursor"  # "cursor" | "center"
    show_preview: bool = True
    max_history: int = 500
    max_image_mb: int = 10
    deduplicate: bool = True
    ignore_password_managers: bool = True
    excluded_apps: List[str] = field(default_factory=lambda: list(_DEFAULT_EXCLUDED_APPS))
    terminal_apps: List[str] = field(default_factory=lambda: list(_DEFAULT_TERMINAL_APPS))
    popup_width: int = 760
    popup_height: int = 480
    autostart: bool = False


def _sanitize_str_list(value: Any, default: List[str]) -> List[str]:
    if not isinstance(value, list):
        return list(default)
    result: List[str] = []
    for item in value:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned:
                result.append(cleaned)
    return result


def _sanitize_int(value: Any, default: int, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    if value < minimum or value > maximum:
        return default
    return value


def _sanitize_bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def load_config(path: Optional[Path] = None) -> Config:
    """Load configuration from JSON, falling back safely to defaults on errors."""
    target = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    defaults = Config()

    try:
        raw_text = target.read_text(encoding="utf-8")
    except OSError:
        return defaults

    try:
        data = json.loads(raw_text)
    except (ValueError, TypeError):
        return defaults

    if not isinstance(data, dict):
        return defaults

    hotkey = data.get("hotkey", defaults.hotkey)
    if not isinstance(hotkey, str):
        hotkey = defaults.hotkey

    position = data.get("position", defaults.position)
    if not isinstance(position, str) or position not in _VALID_POSITIONS:
        position = defaults.position

    return Config(
        hotkey=hotkey,
        auto_paste=_sanitize_bool(data.get("auto_paste"), defaults.auto_paste),
        position=position,
        show_preview=_sanitize_bool(data.get("show_preview"), defaults.show_preview),
        max_history=_sanitize_int(
            data.get("max_history"), defaults.max_history, minimum=1, maximum=100_000
        ),
        max_image_mb=_sanitize_int(
            data.get("max_image_mb"), defaults.max_image_mb, minimum=1, maximum=512
        ),
        deduplicate=_sanitize_bool(data.get("deduplicate"), defaults.deduplicate),
        ignore_password_managers=_sanitize_bool(
            data.get("ignore_password_managers"), defaults.ignore_password_managers
        ),
        excluded_apps=_sanitize_str_list(data.get("excluded_apps"), defaults.excluded_apps),
        terminal_apps=_sanitize_str_list(data.get("terminal_apps"), defaults.terminal_apps),
        popup_width=_sanitize_int(
            data.get("popup_width"), defaults.popup_width, minimum=280, maximum=4096
        ),
        popup_height=_sanitize_int(
            data.get("popup_height"), defaults.popup_height, minimum=200, maximum=4096
        ),
        autostart=_sanitize_bool(data.get("autostart"), defaults.autostart),
    )


def save_config(cfg: Config, path: Optional[Path] = None) -> None:
    """Atomically write configuration as formatted UTF-8 JSON."""
    target = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    target.parent.mkdir(parents=True, exist_ok=True)

    payload = json.dumps(asdict(cfg), indent=2, ensure_ascii=False) + "\n"
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(target.parent),
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
