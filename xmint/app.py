"""Single-instance GTK/Gio application daemon and CLI controller for xmint."""

from __future__ import annotations

import logging
import os
import shutil
import signal
import sys
import time
from pathlib import Path
from typing import List, Optional

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")

from gi.repository import Gio, GLib, Gtk

from xmint.config import Config, load_config, save_config
from xmint.models import ClipItem
from xmint.monitor import ClipboardMonitor, PasteStack
from xmint.storage import ClipStorage
from xmint.tray import TrayIcon
from xmint.ui.popup import PopupWindow
from xmint.ui.prefs import PrefsDialog
from xmint.x11_bridge import WindowInfo, X11Bridge

try:
    from xmint import __version__ as XMINT_VERSION
except ImportError:
    XMINT_VERSION = "0.1.0"

logger = logging.getLogger(__name__)

APP_ID = "org.linuxmint.xmint"
AUTOSTART_DIR = Path.home() / ".config" / "autostart"
AUTOSTART_FILE = AUTOSTART_DIR / "xmint.desktop"
STACK_HOTKEY_DEFAULT = "<Super><Shift>v"
CINNAMON_SHORTCUT_NAME = "xmint"
CINNAMON_STACK_SHORTCUT_NAME = "xmint Paste Stack"


def _resolve_executable_path() -> str:
    local_bin = Path.home() / ".local" / "bin" / "xmint"
    if local_bin.is_file() and os.access(local_bin, os.X_OK):
        return str(local_bin)

    which_bin = shutil.which("xmint")
    if which_bin:
        return which_bin

    repo_bin = Path(__file__).resolve().parent.parent / "bin" / "xmint"
    if repo_bin.is_file():
        return str(repo_bin)

    return "xmint"


def sync_autostart(enabled: bool, autostart_file: Path = AUTOSTART_FILE) -> None:
    """Create or remove the freedesktop autostart entry for xmint."""
    if not enabled:
        try:
            autostart_file.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.warning("Failed to remove autostart file %s: %s", autostart_file, exc)
        return

    exec_path = _resolve_executable_path()
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        "Name=xmint\n"
        "GenericName=Clipboard Manager\n"
        "Comment=Native clipboard history manager for Linux Mint Cinnamon\n"
        f"Exec={exec_path} --daemon\n"
        "Icon=xsi-edit-paste-symbolic\n"
        "Terminal=false\n"
        "Categories=Utility;GTK;\n"
        "StartupNotify=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )
    try:
        autostart_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = autostart_file.with_suffix(".desktop.tmp")
        tmp_path.write_text(content, encoding="utf-8")
        tmp_path.replace(autostart_file)
    except OSError as exc:
        logger.warning("Failed to write autostart file %s: %s", autostart_file, exc)


class XMintApplication(Gtk.Application):
    """Single-instance clipboard manager daemon for Linux Mint Cinnamon."""

    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._register_cli_options()

        self._initialized: bool = False
        self._config: Optional[Config] = None
        self._storage: Optional[ClipStorage] = None
        self._x11: Optional[X11Bridge] = None
        self._paste_stack: Optional[PasteStack] = None
        self._monitor: Optional[ClipboardMonitor] = None
        self._popup: Optional[PopupWindow] = None
        self._tray: Optional[TrayIcon] = None
        self._prefs_dialog: Optional[PrefsDialog] = None

        self._last_target_window: Optional[WindowInfo] = None
        self._active_hotkey: str = ""
        self._stack_hotkey_bound: Optional[str] = None
        self._use_cinnamon_shortcuts: bool = False
        self._internal_hiding: bool = False
        self._last_external_hide_at: float = 0.0

    def _register_cli_options(self) -> None:
        self.add_main_option(
            "daemon",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Start background daemon in system tray",
            None,
        )
        self.add_main_option(
            "toggle",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Toggle the clipboard history popup",
            None,
        )
        self.add_main_option(
            "pause",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Toggle clipboard capture pause (incognito mode)",
            None,
        )
        self.add_main_option(
            "clear",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Clear unpinned clipboard history",
            None,
        )
        self.add_main_option(
            "prefs",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Open the preferences dialog",
            None,
        )
        self.add_main_option(
            "paste-next",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Pop and paste the next clip from the Paste Stack",
            None,
        )
        self.add_main_option(
            "version",
            ord("v"),
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Show xmint version and exit",
            None,
        )

    # ------------------------------------------------------------------
    # Gio.Application / Gtk.Application lifecycle
    # ------------------------------------------------------------------

    def do_handle_local_options(self, options: GLib.VariantDict) -> int:
        if options.contains("version"):
            print(f"xmint {XMINT_VERSION}")
            return 0
        return -1

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        if self._initialized:
            return

        # Keep daemon alive in tray even when no windows are visible.
        self.hold()
        self._install_signal_handlers()
        self._register_dbus_actions()

        self._config = load_config()
        self._storage = ClipStorage()
        self._x11 = X11Bridge()
        self._use_cinnamon_shortcuts = self._x11.is_cinnamon_desktop()
        self._paste_stack = PasteStack(on_changed=self._on_stack_changed)

        self._monitor = ClipboardMonitor(
            storage=self._storage,
            config=self._config,
            x11=self._x11,
            on_clip_added=self._on_clip_added,
            on_paused_changed=self._on_paused_changed,
        )

        self._popup = PopupWindow(
            storage=self._storage,
            config=self._config,
            paste_stack=self._paste_stack,
            on_paste=self._on_paste_clip,
            on_paste_text=self._on_paste_text,
            on_copy=self._on_copy_clip,
            on_open_prefs=self.open_prefs,
            on_toggle_pause=self.toggle_pause,
        )
        self._popup.connect("hide", self._on_popup_hidden)

        self._tray = TrayIcon(
            on_toggle_popup=self.toggle_popup,
            on_toggle_pause=self.toggle_pause,
            on_clear_stack=self.clear_paste_stack,
            on_clear_unpinned=self._on_clear_unpinned_from_tray,
            on_open_prefs=self.open_prefs,
            on_quit=self.quit_daemon,
        )

        self._bind_main_hotkey(self._config.hotkey)
        if self._config.autostart:
            sync_autostart(True)
        elif AUTOSTART_FILE.exists():
            self._config.autostart = True
        self._initialized = True

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        options = command_line.get_options_dict()
        is_remote = command_line.get_is_remote()

        has_daemon = options.contains("daemon")
        has_toggle = options.contains("toggle")
        has_pause = options.contains("pause")
        has_clear = options.contains("clear")
        has_prefs = options.contains("prefs")
        has_paste_next = options.contains("paste-next")

        any_action = any(
            (has_daemon, has_toggle, has_pause, has_clear, has_prefs, has_paste_next)
        )

        if has_clear:
            removed = self._on_clear_unpinned()
            command_line.print_literal(f"Cleared {removed} unpinned clip(s).\n")
        if has_pause:
            paused = self.toggle_pause()
            state = "paused" if paused else "active"
            command_line.print_literal(f"xmint capture is now {state}.\n")
        if has_paste_next:
            GLib.idle_add(self._paste_next_idle)
        if has_prefs:
            GLib.idle_add(self._open_prefs_idle)
        if has_toggle:
            GLib.idle_add(self._toggle_popup_idle)
        elif not any_action and is_remote:
            # Running `xmint` with no flags while already running toggles the popup instantly.
            GLib.idle_add(self._toggle_popup_idle)

        return 0

    def do_shutdown(self) -> None:
        self._unbind_stack_hotkey()
        if self._monitor is not None:
            self._monitor.stop()
        if self._tray is not None:
            self._tray.destroy()
        if self._prefs_dialog is not None:
            try:
                self._prefs_dialog.destroy()
            except Exception:
                pass
            self._prefs_dialog = None
        if self._popup is not None:
            try:
                self._popup.destroy()
            except Exception:
                pass
            self._popup = None
        if self._x11 is not None:
            self._x11.close()
        if self._storage is not None:
            self._storage.close()
        Gtk.Application.do_shutdown(self)

    def _register_dbus_actions(self) -> None:
        """Expose lightweight Gio.Actions on D-Bus for ~15ms hotkey dispatch."""
        actions = (
            ("toggle", self.toggle_popup),
            ("paste-next", self.paste_next_from_stack),
            ("prefs", self.open_prefs),
            ("pause", self.toggle_pause),
        )
        for name, handler in actions:
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda _a, _p, fn=handler: fn())
            self.add_action(act)

    def _install_signal_handlers(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, self._on_unix_signal)
            except Exception:
                pass

    def _on_unix_signal(self) -> bool:
        self.quit_daemon()
        return False

    def quit_daemon(self) -> None:
        self.release()
        self.quit()

    # ------------------------------------------------------------------
    # Hotkeys
    # ------------------------------------------------------------------

    def _bind_main_hotkey(self, accel: str) -> None:
        if self._x11 is None:
            return
        if self._active_hotkey and not self._use_cinnamon_shortcuts:
            self._x11.unbind_hotkey(self._active_hotkey)
        self._active_hotkey = ""

        cleaned = (accel or "").strip()
        if not cleaned:
            if self._use_cinnamon_shortcuts:
                self._x11.unregister_cinnamon_shortcut(CINNAMON_SHORTCUT_NAME)
            return

        if self._use_cinnamon_shortcuts:
            cmd = f"{_resolve_executable_path()} --toggle"
            if self._x11.register_cinnamon_shortcut(CINNAMON_SHORTCUT_NAME, cleaned, cmd):
                self._active_hotkey = cleaned
                return

        if self._x11.bind_hotkey(cleaned, self.toggle_popup):
            self._active_hotkey = cleaned

    def _sync_stack_hotkey(self, stack_count: int) -> None:
        if self._x11 is None:
            return
        if stack_count > 0:
            if self._stack_hotkey_bound is not None:
                return
            candidate = STACK_HOTKEY_DEFAULT
            if self._active_hotkey.lower() == candidate.lower():
                return
            if self._use_cinnamon_shortcuts:
                cmd = f"{_resolve_executable_path()} --paste-next"
                if self._x11.register_cinnamon_shortcut(
                    CINNAMON_STACK_SHORTCUT_NAME, candidate, cmd
                ):
                    self._stack_hotkey_bound = candidate
                    return
            if self._x11.bind_hotkey(candidate, self.paste_next_from_stack):
                self._stack_hotkey_bound = candidate
        else:
            self._unbind_stack_hotkey()

    def _unbind_stack_hotkey(self) -> None:
        if self._x11 is not None and self._stack_hotkey_bound is not None:
            if self._use_cinnamon_shortcuts:
                self._x11.unregister_cinnamon_shortcut(CINNAMON_STACK_SHORTCUT_NAME)
            else:
                self._x11.unbind_hotkey(self._stack_hotkey_bound)
        self._stack_hotkey_bound = None

    # ------------------------------------------------------------------
    # Core actions & callbacks
    # ------------------------------------------------------------------

    def _toggle_popup_idle(self) -> bool:
        self.toggle_popup()
        return False

    def _open_prefs_idle(self) -> bool:
        self.open_prefs()
        return False

    def _paste_next_idle(self) -> bool:
        self.paste_next_from_stack()
        return False

    def _hide_popup_internal(self) -> None:
        if self._popup is None:
            return
        self._internal_hiding = True
        try:
            self._popup.hide_popup()
        finally:
            self._internal_hiding = False

    def _on_popup_hidden(self, _widget: Gtk.Widget) -> None:
        if not self._internal_hiding:
            self._last_external_hide_at = time.monotonic()

    def toggle_popup(self) -> None:
        if self._popup is None or self._x11 is None:
            return
        if self._popup.is_shown():
            self._hide_popup_internal()
            return

        # Cinnamon's X11 grab on Super+V sends FocusOut (auto-hiding the popup)
        # milliseconds before dispatching `xmint --toggle`. Suppress re-open so
        # pressing Super+V while open cleanly toggles the popup closed.
        if time.monotonic() - self._last_external_hide_at < 0.35:
            self._last_external_hide_at = 0.0
            return

        # Capture focused target window BEFORE showing popup so focus restoration works.
        self._last_target_window = self._x11.get_active_window()
        cursor_geom = self._x11.get_cursor_monitor_geometry()
        self._popup.show_popup(cursor_geom=cursor_geom)

    def toggle_pause(self) -> bool:
        if self._monitor is None:
            return False
        return self._monitor.toggle_paused()

    def clear_paste_stack(self) -> None:
        if self._paste_stack is not None:
            self._paste_stack.clear()

    def paste_next_from_stack(self) -> bool:
        """Pop the next valid clip from the Paste Stack and paste it."""
        if (
            self._paste_stack is None
            or self._storage is None
            or self._monitor is None
            or self._x11 is None
            or self._config is None
        ):
            return False

        clip: Optional[ClipItem] = None
        while self._paste_stack.size > 0:
            clip_id = self._paste_stack.pop_next()
            if clip_id is None:
                break
            found = self._storage.get(clip_id)
            if found is not None:
                clip = found
                break

        if clip is None:
            return False

        was_shown = bool(self._popup is not None and self._popup.is_shown())
        if was_shown and self._popup is not None:
            target_win = self._last_target_window
            self._hide_popup_internal()
        else:
            target_win = self._x11.get_active_window()

        self._monitor.write_clip(clip, plain_only=False)
        self._storage.touch(clip.id)
        self._x11.paste_to_window(target_win, self._config.terminal_apps)

        if self._popup is not None and self._popup.is_shown():
            self._popup.refresh()
        return True

    def _on_clip_added(self, _clip: ClipItem) -> None:
        if self._popup is not None and self._popup.is_shown():
            self._popup.refresh()

    def _on_paused_changed(self, paused: bool) -> None:
        if self._tray is not None:
            self._tray.set_paused(paused)
        if self._popup is not None:
            self._popup.set_paused_state(paused)

    def _on_stack_changed(self, count: int) -> None:
        if self._tray is not None:
            self._tray.set_stack_count(count)
        if self._popup is not None:
            self._popup.set_stack_count(count)
        self._sync_stack_hotkey(count)

    def _on_paste_clip(self, clip: ClipItem, plain_only: bool) -> None:
        if (
            self._monitor is None
            or self._storage is None
            or self._popup is None
            or self._x11 is None
            or self._config is None
        ):
            return

        self._monitor.write_clip(clip, plain_only=plain_only)
        self._storage.touch(clip.id)
        self._hide_popup_internal()

        if self._config.auto_paste:
            self._x11.paste_to_window(self._last_target_window, self._config.terminal_apps)

    def _on_paste_text(self, text: str) -> None:
        if (
            self._monitor is None
            or self._popup is None
            or self._x11 is None
            or self._config is None
        ):
            return

        self._monitor.write_text(text)
        self._hide_popup_internal()

        if self._config.auto_paste:
            self._x11.paste_to_window(self._last_target_window, self._config.terminal_apps)

    def _on_copy_clip(self, clip: ClipItem, plain_only: bool) -> None:
        if self._monitor is None or self._storage is None or self._popup is None:
            return

        self._monitor.write_clip(clip, plain_only=plain_only)
        self._storage.touch(clip.id)
        self._hide_popup_internal()

    def _on_clear_unpinned_from_tray(self) -> None:
        self._on_clear_unpinned()

    def _on_clear_unpinned(self) -> int:
        if self._storage is None:
            return 0
        removed = self._storage.clear_unpinned()

        if self._monitor is not None:
            self._monitor.clear_persisted_clip(only_if_unpinned=True)

        if self._paste_stack is not None:
            for cid in list(self._paste_stack.items):
                if self._storage.get(cid) is None:
                    self._paste_stack.remove(cid)

        if self._popup is not None:
            self._popup.refresh()
        return removed

    def open_prefs(self) -> None:
        if self._config is None:
            return

        if self._prefs_dialog is not None:
            self._prefs_dialog.present()
            return

        if self._popup is not None and self._popup.is_shown():
            self._hide_popup_internal()

        dialog = PrefsDialog(
            None,
            self._config,
            on_save=self._on_prefs_saved,
            on_clear_unpinned=self._on_clear_unpinned,
        )
        dialog.connect("destroy", self._on_prefs_destroyed)
        self._prefs_dialog = dialog
        if not dialog.get_visible():
            dialog.show()
        dialog.present()

    def _on_prefs_destroyed(self, _widget: Gtk.Widget) -> None:
        self._prefs_dialog = None

    def _on_prefs_saved(self, new_config: Config) -> None:
        old_hotkey = self._config.hotkey if self._config is not None else ""
        old_autostart = self._config.autostart if self._config is not None else False

        self._config = new_config
        save_config(new_config)

        if new_config.hotkey != old_hotkey:
            # Re-evaluate stack hotkey conflict if main hotkey changed.
            self._unbind_stack_hotkey()
            self._bind_main_hotkey(new_config.hotkey)
            if self._paste_stack is not None and self._paste_stack.size > 0:
                self._sync_stack_hotkey(self._paste_stack.size)

        if new_config.autostart != old_autostart:
            sync_autostart(new_config.autostart)

        if self._monitor is not None:
            self._monitor.apply_config(new_config)
        if self._popup is not None:
            self._popup.apply_config(new_config)


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point for the xmint binary."""
    logging.basicConfig(
        level=logging.WARNING,
        format="%(levelname)s [%(name)s] %(message)s",
    )
    app = XMintApplication()
    return int(app.run(sys.argv if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
