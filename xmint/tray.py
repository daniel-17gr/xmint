"""Native Linux Mint Cinnamon tray icon using XApp.StatusIcon."""

from __future__ import annotations

import logging
from typing import Callable, List, Optional

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")

from gi.repository import Gdk, GLib, Gtk

try:
    gi.require_version("XApp", "1.0")
    from gi.repository import XApp
except (ImportError, ValueError):
    XApp = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

_ACTIVE_ICON_CANDIDATES = ("xsi-edit-paste-symbolic", "edit-paste-symbolic")
_PAUSED_ICON_CANDIDATES = ("action-unavailable-symbolic", "process-stop-symbolic")

# Retain retired XApp.StatusIcon instances briefly so libxapp's async GDBus
# registration callbacks never dereference a prematurely finalized GObject.
_RETIRED_ICONS: List[object] = []


def _release_retired_icon(icon: object) -> bool:
    try:
        _RETIRED_ICONS.remove(icon)
    except ValueError:
        pass
    return False


def _resolve_icon_name(candidates: tuple[str, ...]) -> str:
    theme = Gtk.IconTheme.get_default() if Gdk.Display.get_default() is not None else None
    if theme is not None:
        for name in candidates:
            if theme.has_icon(name):
                return name
    return candidates[-1]


class TrayIcon:
    """System tray status icon and context menu for xmint."""

    def __init__(
        self,
        *,
        on_toggle_popup: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_clear_stack: Callable[[], None],
        on_clear_unpinned: Callable[[], None],
        on_open_prefs: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._on_toggle_popup = on_toggle_popup
        self._on_toggle_pause = on_toggle_pause
        self._on_clear_stack = on_clear_stack
        self._on_clear_unpinned = on_clear_unpinned
        self._on_open_prefs = on_open_prefs
        self._on_quit = on_quit

        self._paused: bool = False
        self._stack_count: int = 0
        self._syncing_menu: bool = False

        self._active_icon_name = _resolve_icon_name(_ACTIVE_ICON_CANDIDATES)
        self._paused_icon_name = _resolve_icon_name(_PAUSED_ICON_CANDIDATES)

        self._status_icon: Optional[XApp.StatusIcon] = None
        self._signal_ids: List[int] = []
        self._menu: Optional[Gtk.Menu] = None
        self._pause_item: Optional[Gtk.CheckMenuItem] = None
        self._clear_stack_item: Optional[Gtk.MenuItem] = None

        if Gdk.Display.get_default() is None or XApp is None:
            return

        self._build_menu()
        self._build_status_icon()
        self._refresh_visuals()

    def _build_menu(self) -> None:
        menu = Gtk.Menu()

        show_item = Gtk.MenuItem.new_with_label("Show Clipboard")
        show_item.connect("activate", lambda _w: self._on_toggle_popup())
        menu.append(show_item)

        pause_item = Gtk.CheckMenuItem.new_with_label("Pause Capture")
        pause_item.connect("toggled", self._handle_pause_toggled)
        menu.append(pause_item)
        self._pause_item = pause_item

        clear_stack_item = Gtk.MenuItem.new_with_label("Clear Paste Stack")
        clear_stack_item.connect("activate", lambda _w: self._on_clear_stack())
        menu.append(clear_stack_item)
        self._clear_stack_item = clear_stack_item

        menu.append(Gtk.SeparatorMenuItem())

        clear_item = Gtk.MenuItem.new_with_label("Clear Unpinned History")
        clear_item.connect("activate", lambda _w: self._on_clear_unpinned())
        menu.append(clear_item)

        prefs_item = Gtk.MenuItem.new_with_label("Preferences\u2026")
        prefs_item.connect("activate", lambda _w: self._on_open_prefs())
        menu.append(prefs_item)

        quit_item = Gtk.MenuItem.new_with_label("Quit")
        quit_item.connect("activate", lambda _w: self._on_quit())
        menu.append(quit_item)

        menu.show_all()
        clear_stack_item.set_visible(False)
        self._menu = menu

    def _build_status_icon(self) -> None:
        assert XApp is not None
        try:
            icon = XApp.StatusIcon()
            icon.set_name("xmint")
            self._signal_ids = [
                icon.connect("activate", self._handle_activate),
                icon.connect("button-press-event", self._handle_button_press),
            ]
            if self._menu is not None:
                icon.set_secondary_menu(self._menu)
            icon.set_visible(True)
            self._status_icon = icon
        except Exception as exc:
            logger.warning("Failed to initialize XApp.StatusIcon: %s", exc)
            self._status_icon = None

    def _handle_activate(self, _icon: object, button: int, _time: int) -> None:
        if button == Gdk.BUTTON_PRIMARY:
            self._on_toggle_popup()

    def _handle_button_press(
        self,
        _icon: object,
        _x: int,
        _y: int,
        button: int,
        _time: int,
        _panel_position: int,
    ) -> None:
        if button == Gdk.BUTTON_MIDDLE:
            self._on_toggle_pause()

    def _handle_pause_toggled(self, item: Gtk.CheckMenuItem) -> None:
        if self._syncing_menu:
            return
        if item.get_active() != self._paused:
            self._on_toggle_pause()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self._refresh_visuals()

    def set_stack_count(self, count: int) -> None:
        self._stack_count = max(0, int(count))
        self._refresh_visuals()

    def _refresh_visuals(self) -> None:
        if self._pause_item is not None:
            self._syncing_menu = True
            try:
                self._pause_item.set_active(self._paused)
            finally:
                self._syncing_menu = False

        if self._clear_stack_item is not None:
            if self._stack_count > 0:
                self._clear_stack_item.set_label(
                    f"Clear Paste Stack ({self._stack_count})"
                )
                self._clear_stack_item.set_visible(True)
            else:
                self._clear_stack_item.set_visible(False)

        if self._status_icon is None:
            return

        icon_name = self._paused_icon_name if self._paused else self._active_icon_name
        self._status_icon.set_icon_name(icon_name)

        if self._paused:
            tooltip = "xmint \u2014 Capture Paused"
        else:
            tooltip = "xmint \u2014 Clipboard Manager"

        if self._stack_count > 0:
            tooltip = f"{tooltip} (Paste Stack: {self._stack_count})"

        self._status_icon.set_tooltip_text(tooltip)

    def set_visible(self, visible: bool) -> None:
        if self._status_icon is not None:
            self._status_icon.set_visible(bool(visible))

    def destroy(self) -> None:
        if self._status_icon is not None:
            icon = self._status_icon
            self._status_icon = None
            for hid in self._signal_ids:
                try:
                    icon.disconnect(hid)
                except Exception:
                    pass
            self._signal_ids.clear()
            try:
                icon.set_visible(False)
                icon.set_secondary_menu(None)
            except Exception:
                pass
            _RETIRED_ICONS.append(icon)
            GLib.timeout_add(1500, _release_retired_icon, icon)

        if self._menu is not None:
            try:
                self._menu.destroy()
            except Exception:
                pass
            self._menu = None
            self._pause_item = None
            self._clear_stack_item = None
