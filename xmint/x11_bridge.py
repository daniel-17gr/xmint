"""X11, Cinnamon window metadata, global hotkey, and synthetic paste bridge."""

from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkX11", "3.0")
gi.require_version("Gtk", "3.0")

from gi.repository import Gdk, GdkX11, Gio, GLib, Gtk

try:
    gi.require_version("Keybinder", "3.0")
    from gi.repository import Keybinder
except (ImportError, ValueError):
    Keybinder = None  # type: ignore[assignment]

try:
    from Xlib import X, XK, display as xdisplay
    from Xlib.error import XError
    from Xlib.ext import xtest
    from Xlib.protocol import event as xevent
except ImportError:  # pragma: no cover - verified installed on Linux Mint
    X = None  # type: ignore[assignment]
    XK = None  # type: ignore[assignment]
    xdisplay = None  # type: ignore[assignment]
    XError = Exception  # type: ignore[assignment,misc]
    xtest = None  # type: ignore[assignment]
    xevent = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


@dataclass
class WindowInfo:
    """Metadata describing an X11 top-level window."""

    window_id: int
    wm_class: str
    app_name: str
    icon_name: str
    title: str


# Modifier keysyms that may still be physically held when pasting (e.g. from <Super>v).
_MODIFIER_KEYSYMS: Tuple[str, ...] = (
    "Super_L",
    "Super_R",
    "Alt_L",
    "Alt_R",
    "Meta_L",
    "Meta_R",
    "Shift_L",
    "Shift_R",
    "Control_L",
    "Control_R",
    "ISO_Level3_Shift",
)


class X11Bridge:
    """Handles X11 active-window inspection, Keybinder hotkeys, and XTEST pasting."""

    def __init__(self) -> None:
        self._display = None
        self._root = None
        self._has_xtest: bool = False
        self._keybinder_ready: bool = False
        self._bound_hotkeys: Dict[str, Callable[[], None]] = {}
        self._desktop_cache: Optional[Dict[str, Tuple[str, str]]] = None

        self._atom_net_active_window = None
        self._atom_net_wm_name = None
        self._atom_utf8_string = None

        self._init_x11()
        self._init_keybinder()

    @property
    def available(self) -> bool:
        """Whether an X11 Display connection is active."""
        return self._display is not None

    @property
    def xtest_available(self) -> bool:
        """Whether the XTEST extension is available for synthetic pasting."""
        return self._display is not None and self._has_xtest

    @property
    def keybinder_available(self) -> bool:
        """Whether global hotkey binding via Keybinder 3.0 is available."""
        return self._keybinder_ready

    def _init_x11(self) -> None:
        if xdisplay is None or not os.environ.get("DISPLAY"):
            return
        try:
            disp = xdisplay.Display()
            self._display = disp
            self._root = disp.screen().root
            self._atom_net_active_window = disp.intern_atom("_NET_ACTIVE_WINDOW")
            self._atom_net_wm_name = disp.intern_atom("_NET_WM_NAME")
            self._atom_utf8_string = disp.intern_atom("UTF8_STRING")
            self._has_xtest = bool(xtest is not None and disp.has_extension("XTEST"))
        except Exception as exc:
            logger.debug("X11 Display initialization skipped: %s", exc)
            self._display = None
            self._root = None
            self._has_xtest = False

    def _init_keybinder(self) -> None:
        if Keybinder is None or not self.available:
            return
        try:
            gdk_display = Gdk.Display.get_default()
            if gdk_display is None or not isinstance(gdk_display, GdkX11.X11Display):
                return
            Keybinder.init()
            self._keybinder_ready = bool(Keybinder.supported())
        except Exception as exc:
            logger.debug("Keybinder initialization skipped: %s", exc)
            self._keybinder_ready = False

    def _ensure_desktop_cache(self) -> Dict[str, Tuple[str, str]]:
        """Lazily build a lowercase lookup cache mapping WM_CLASS/ID -> (app_name, icon_name)."""
        if self._desktop_cache is not None:
            return self._desktop_cache

        exact_wm: Dict[str, Tuple[str, str]] = {}
        by_desktop_id: Dict[str, Tuple[str, str]] = {}
        by_exec: Dict[str, Tuple[str, str]] = {}
        by_tail: Dict[str, Tuple[str, str]] = {}
        by_name: Dict[str, Tuple[str, str]] = {}

        icon_theme = Gtk.IconTheme.get_default() if Gdk.Display.get_default() is not None else None

        try:
            all_apps = Gio.AppInfo.get_all()
        except Exception:
            all_apps = []

        for info in all_apps:
            if not isinstance(info, Gio.DesktopAppInfo):
                continue
            app_name = (info.get_name() or "").strip()
            if not app_name:
                continue

            icon_name = self._extract_icon_name(info, icon_theme)
            entry = (app_name, icon_name)

            startup_wm = (info.get_startup_wm_class() or "").strip().lower()
            if startup_wm and startup_wm not in exact_wm:
                exact_wm[startup_wm] = entry

            desktop_id = (info.get_id() or "").strip().lower()
            if desktop_id.endswith(".desktop"):
                desktop_id = desktop_id[:-8]
            if desktop_id:
                if desktop_id not in by_desktop_id:
                    by_desktop_id[desktop_id] = entry
                if "." in desktop_id:
                    tail = desktop_id.rsplit(".", 1)[-1]
                    if tail and tail not in by_tail:
                        by_tail[tail] = entry

            executable = (info.get_executable() or "").strip()
            if executable:
                exec_base = os.path.basename(executable).lower()
                if exec_base and exec_base not in by_exec:
                    by_exec[exec_base] = entry

            name_key = app_name.lower()
            if name_key not in by_name:
                by_name[name_key] = entry

        # Merge from lowest to highest priority so StartupWMClass and desktop ID win.
        merged: Dict[str, Tuple[str, str]] = {}
        for layer in (by_name, by_tail, by_exec, by_desktop_id, exact_wm):
            merged.update(layer)

        self._desktop_cache = merged
        return merged

    @staticmethod
    def _extract_icon_name(
        info: Gio.DesktopAppInfo,
        icon_theme: Optional[Gtk.IconTheme],
    ) -> str:
        raw_icon = info.get_string("Icon") or ""
        gicon = info.get_icon()

        candidates: List[str] = []
        if isinstance(gicon, Gio.ThemedIcon):
            candidates.extend(gicon.get_names())
        if raw_icon and "/" not in raw_icon:
            candidates.append(raw_icon)
        elif gicon is not None:
            icon_str = gicon.to_string() or ""
            if icon_str and "/" not in icon_str:
                candidates.append(icon_str)

        if icon_theme is not None:
            for cand in candidates:
                if cand and icon_theme.has_icon(cand):
                    return cand

        return candidates[0] if candidates else ""

    def resolve_desktop_app(
        self,
        wm_instance: str,
        wm_class: str,
    ) -> Tuple[str, str]:
        """Resolve an X11 WM_CLASS pair to (human_app_name, icon_name)."""
        cache = self._ensure_desktop_cache()

        raw_candidates: List[str] = []
        for raw in (wm_class, wm_instance):
            cleaned = (raw or "").strip()
            if cleaned:
                low = cleaned.lower()
                raw_candidates.append(low)
                for suffix in ("-server", "-bin", ".bin", ".exe"):
                    if low.endswith(suffix) and len(low) > len(suffix):
                        raw_candidates.append(low[: -len(suffix)])
                if "." in low:
                    raw_candidates.append(low.rsplit(".", 1)[-1])

        for key in raw_candidates:
            hit = cache.get(key)
            if hit is not None:
                return hit

        fallback_raw = (wm_class or wm_instance or "").strip()
        if not fallback_raw:
            return ("", "")

        fallback_name = (
            fallback_raw.capitalize()
            if fallback_raw.islower() and " " not in fallback_raw and "-" not in fallback_raw
            else fallback_raw
        )

        icon_name = ""
        icon_theme = Gtk.IconTheme.get_default() if Gdk.Display.get_default() is not None else None
        if icon_theme is not None:
            for key in raw_candidates:
                if icon_theme.has_icon(key):
                    icon_name = key
                    break

        return (fallback_name, icon_name)

    def get_active_window(self) -> Optional[WindowInfo]:
        """Inspect the currently focused X11 window."""
        if self._display is None or self._root is None:
            return None

        try:
            win_id = self._query_active_window_id()
            if not win_id:
                return None

            win = self._display.create_resource_object("window", win_id)
            wm_pair = self._safe_get_wm_class(win)
            wm_instance = wm_pair[0] if wm_pair else ""
            wm_cls = wm_pair[1] if wm_pair else ""
            wm_class = wm_cls or wm_instance

            title = self._safe_get_window_title(win)
            app_name, icon_name = self.resolve_desktop_app(wm_instance, wm_cls)

            return WindowInfo(
                window_id=win_id,
                wm_class=wm_class,
                app_name=app_name,
                icon_name=icon_name,
                title=title,
            )
        except Exception as exc:
            logger.debug("Failed to query active window: %s", exc)
            return None

    def _query_active_window_id(self) -> int:
        assert self._display is not None and self._root is not None
        prop = self._root.get_full_property(self._atom_net_active_window, X.AnyPropertyType)
        if prop and prop.value and len(prop.value) > 0:
            win_id = int(prop.value[0])
            if win_id > 0:
                return win_id

        focus = self._display.get_input_focus().focus
        if hasattr(focus, "id") and int(focus.id) > 0:
            return int(focus.id)
        return 0

    @staticmethod
    def _safe_get_wm_class(win) -> Optional[Tuple[str, str]]:
        try:
            wm = win.get_wm_class()
            if wm and len(wm) >= 2:
                return (str(wm[0] or ""), str(wm[1] or ""))
            if wm and len(wm) == 1:
                return (str(wm[0] or ""), str(wm[0] or ""))
        except Exception:
            pass
        return None

    def _safe_get_window_title(self, win) -> str:
        try:
            prop = win.get_full_property(self._atom_net_wm_name, self._atom_utf8_string)
            if prop and prop.value:
                val = prop.value
                if isinstance(val, bytes):
                    return val.decode("utf-8", errors="replace").strip()
                return str(val).strip()
        except Exception:
            pass

        try:
            name = win.get_wm_name()
            if isinstance(name, bytes):
                return name.decode("utf-8", errors="replace").strip()
            if name:
                return str(name).strip()
        except Exception:
            pass
        return ""

    @staticmethod
    def is_terminal(wm_class: str, terminal_apps: Sequence[str]) -> bool:
        """Return True when wm_class matches a configured terminal emulator."""
        wm = (wm_class or "").strip().lower()
        if not wm:
            return False

        variants = {wm}
        for suffix in ("-server", "-bin", ".bin"):
            if wm.endswith(suffix) and len(wm) > len(suffix):
                variants.add(wm[: -len(suffix)])
        if "." in wm:
            variants.add(wm.rsplit(".", 1)[-1])

        for raw_entry in terminal_apps:
            entry = (raw_entry or "").strip().lower()
            if not entry:
                continue
            if entry in variants:
                return True
            if wm.startswith(entry + "-") or wm.startswith(entry + ".") or wm.endswith("." + entry):
                return True
        return False

    def bind_hotkey(self, accel: str, callback: Callable[[], None]) -> bool:
        """Bind a global X11 keyboard shortcut via Keybinder 3.0."""
        accel = (accel or "").strip()
        if not accel or not self._keybinder_ready or Keybinder is None:
            return False

        if accel in self._bound_hotkeys:
            self.unbind_hotkey(accel)

        def _handler(_keystring: str) -> None:
            try:
                callback()
            except Exception:
                logger.exception("Error inside hotkey handler for %s", accel)

        try:
            bound = bool(Keybinder.bind(accel, _handler))
            if bound:
                self._bound_hotkeys[accel] = _handler
            else:
                logger.warning("Keybinder failed to grab hotkey: %s", accel)
            return bound
        except Exception as exc:
            logger.warning("Failed to bind hotkey %s: %s", accel, exc)
            return False

    def unbind_hotkey(self, accel: str) -> None:
        """Unbind a previously bound global shortcut."""
        accel = (accel or "").strip()
        if not accel or not self._keybinder_ready or Keybinder is None:
            self._bound_hotkeys.pop(accel, None)
            return
        try:
            Keybinder.unbind(accel)
        except Exception as exc:
            logger.debug("Failed to unbind hotkey %s: %s", accel, exc)
        finally:
            self._bound_hotkeys.pop(accel, None)

    def unbind_all(self) -> None:
        """Unbind all active global shortcuts."""
        for accel in list(self._bound_hotkeys.keys()):
            self.unbind_hotkey(accel)

    # ------------------------------------------------------------------
    # Native Linux Mint Cinnamon custom-keybinding integration
    # ------------------------------------------------------------------

    @staticmethod
    def is_cinnamon_desktop() -> bool:
        """Return True when running inside a Linux Mint Cinnamon session."""
        desktop = (
            os.environ.get("XDG_CURRENT_DESKTOP", "")
            + ":"
            + os.environ.get("DESKTOP_SESSION", "")
        ).lower()
        if "cinnamon" not in desktop:
            return False
        source = Gio.SettingsSchemaSource.get_default()
        if source is None:
            return False
        return source.lookup("org.cinnamon.desktop.keybindings", True) is not None

    @staticmethod
    def _get_cinnamon_custom_list() -> Optional[List[str]]:
        try:
            raw = subprocess.check_output(
                ["gsettings", "get", "org.cinnamon.desktop.keybindings", "custom-list"],
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except Exception as exc:
            logger.debug("Unable to read Cinnamon custom-list: %s", exc)
            return None
        if raw in ("@as []", "[]", ""):
            return []
        return [
            item.strip().strip("'\"")
            for item in raw.strip("[]").split(",")
            if item.strip()
        ]

    @staticmethod
    def _set_cinnamon_custom_list(custom_list: List[str]) -> bool:
        list_str = (
            "@as []"
            if not custom_list
            else "[" + ", ".join(f"'{cid}'" for cid in custom_list) + "]"
        )
        try:
            subprocess.check_call(
                ["gsettings", "set", "org.cinnamon.desktop.keybindings", "custom-list", list_str],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception as exc:
            logger.warning("Failed updating Cinnamon custom-list: %s", exc)
            return False

    @classmethod
    def register_cinnamon_shortcut(cls, name: str, accel: str, command: str) -> bool:
        """Register or update a native Cinnamon custom shortcut via gsettings.

        Cinnamon's Muffin WM holds a synchronous grab on Super_L/Super_R for the
        desktop menu overlay key, which prevents external Keybinder clients from
        receiving <Super>+* shortcuts. Registering through Cinnamon's native
        custom-keybindings lets Muffin dispatch <Super>v cleanly without opening
        the Mint Menu.
        """
        accel = (accel or "").strip()
        if not accel or not cls.is_cinnamon_desktop():
            return False

        custom_list = cls._get_cinnamon_custom_list()
        if custom_list is None:
            return False

        custom_schema = "org.cinnamon.desktop.keybindings.custom-keybinding"
        base_path = "/org/cinnamon/desktop/keybindings/custom-keybindings/"

        target_id: Optional[str] = None
        for cid in custom_list:
            cpath = f"{base_path}{cid}/"
            try:
                existing_name = subprocess.check_output(
                    ["gsettings", "get", f"{custom_schema}:{cpath}", "name"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                ).strip().strip("'\"")
                if existing_name == name:
                    target_id = cid
                    break
            except Exception:
                continue

        added = False
        if target_id is None:
            idx = 0
            while f"custom{idx}" in custom_list:
                idx += 1
            target_id = f"custom{idx}"
            custom_list.append(target_id)
            added = True

        cpath = f"{base_path}{target_id}/"
        try:
            subprocess.check_call(
                ["gsettings", "set", f"{custom_schema}:{cpath}", "name", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.check_call(
                ["gsettings", "set", f"{custom_schema}:{cpath}", "command", command],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.check_call(
                ["gsettings", "set", f"{custom_schema}:{cpath}", "binding", f"['{accel}']"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if added:
                return cls._set_cinnamon_custom_list(custom_list)
            return True
        except Exception as exc:
            logger.warning("Failed registering Cinnamon shortcut %s (%s): %s", name, accel, exc)
            return False

    @classmethod
    def unregister_cinnamon_shortcut(cls, name: str) -> bool:
        """Remove a native Cinnamon custom shortcut by display name."""
        if not cls.is_cinnamon_desktop():
            return False

        custom_list = cls._get_cinnamon_custom_list()
        if not custom_list:
            return False

        custom_schema = "org.cinnamon.desktop.keybindings.custom-keybinding"
        base_path = "/org/cinnamon/desktop/keybindings/custom-keybindings/"

        remaining: List[str] = []
        removed = False
        for cid in custom_list:
            cpath = f"{base_path}{cid}/"
            try:
                existing_name = subprocess.check_output(
                    ["gsettings", "get", f"{custom_schema}:{cpath}", "name"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                ).strip().strip("'\"")
            except Exception:
                existing_name = ""
            if existing_name == name:
                removed = True
                try:
                    subprocess.call(
                        ["dconf", "reset", "-f", cpath],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except Exception:
                    pass
            else:
                remaining.append(cid)

        if removed:
            return cls._set_cinnamon_custom_list(remaining)
        return False

    def paste_to_window(
        self,
        window_info: Optional[WindowInfo],
        terminal_apps: Sequence[str],
        delay_ms: int = 45,
    ) -> None:
        """Restore focus to window_info and synthesize Ctrl+V / Ctrl+Shift+V via XTEST."""
        if not self.xtest_available:
            return

        terms = tuple(terminal_apps)
        delay = max(0, int(delay_ms))
        GLib.timeout_add(delay, self._restore_and_schedule_paste, window_info, terms)

    def _restore_and_schedule_paste(
        self,
        window_info: Optional[WindowInfo],
        terminal_apps: Tuple[str, ...],
    ) -> bool:
        if self._display is None or not self._has_xtest:
            return False

        if window_info is not None and window_info.window_id:
            self._restore_focus(window_info.window_id)
            # Yield briefly via GLib so Cinnamon/Muffin processes focus without blocking GTK.
            GLib.timeout_add(18, self._send_paste_keys, window_info, terminal_apps)
        else:
            self._send_paste_keys(window_info, terminal_apps)
        return False

    def _restore_focus(self, window_id: int) -> None:
        if self._display is None or self._root is None or xevent is None:
            return
        try:
            win = self._display.create_resource_object("window", window_id)
            ev = xevent.ClientMessage(
                window=win,
                client_type=self._atom_net_active_window,
                data=(32, [1, X.CurrentTime, 0, 0, 0]),
            )
            mask = X.SubstructureRedirectMask | X.SubstructureNotifyMask
            self._root.send_event(ev, event_mask=mask)
            try:
                win.set_input_focus(X.RevertToParent, X.CurrentTime)
            except XError:
                pass
            self._display.flush()
        except Exception as exc:
            logger.debug("Could not restore focus to window %s: %s", window_id, exc)

    def _release_held_modifiers(self) -> None:
        if self._display is None or not self._has_xtest or XK is None:
            return
        try:
            keymap = self._display.query_keymap()
            if not keymap:
                return

            mod_keycodes = set()
            for name in _MODIFIER_KEYSYMS:
                keysym = XK.string_to_keysym(name)
                if keysym:
                    kc = self._display.keysym_to_keycode(keysym)
                    if kc:
                        mod_keycodes.add(int(kc))

            try:
                mod_map = self._display.get_modifier_mapping()
                # Skip row 1 (CapsLock/Lock) and row 4 (NumLock/Mod2) so lock keys are untouched.
                for idx, row in enumerate(mod_map):
                    if idx in (1, 4):
                        continue
                    for kc in row:
                        if kc:
                            mod_keycodes.add(int(kc))
            except Exception:
                pass

            released = False
            for kc in mod_keycodes:
                byte_idx = kc // 8
                bit_mask = 1 << (kc % 8)
                if byte_idx < len(keymap) and (keymap[byte_idx] & bit_mask):
                    xtest.fake_input(self._display, X.KeyRelease, kc)
                    released = True

            if released:
                self._display.flush()
        except Exception as exc:
            logger.debug("Failed releasing held modifiers: %s", exc)

    def _send_paste_keys(
        self,
        window_info: Optional[WindowInfo],
        terminal_apps: Tuple[str, ...],
    ) -> bool:
        if self._display is None or not self._has_xtest or XK is None:
            return False

        try:
            self._release_held_modifiers()

            ctrl_kc = self._display.keysym_to_keycode(XK.XK_Control_L)
            shift_kc = self._display.keysym_to_keycode(XK.XK_Shift_L)
            v_kc = self._display.keysym_to_keycode(XK.XK_v)

            if not ctrl_kc or not v_kc:
                logger.warning("Unable to resolve Control_L/v keycodes for synthetic paste")
                return False

            use_shift = bool(
                window_info is not None
                and self.is_terminal(window_info.wm_class, terminal_apps)
                and shift_kc
            )

            xtest.fake_input(self._display, X.KeyPress, ctrl_kc)
            if use_shift:
                xtest.fake_input(self._display, X.KeyPress, shift_kc)
            xtest.fake_input(self._display, X.KeyPress, v_kc)
            xtest.fake_input(self._display, X.KeyRelease, v_kc)
            if use_shift:
                xtest.fake_input(self._display, X.KeyRelease, shift_kc)
            xtest.fake_input(self._display, X.KeyRelease, ctrl_kc)
            self._display.sync()
        except Exception as exc:
            logger.debug("Synthetic paste failed: %s", exc)
        return False

    def get_cursor_monitor_geometry(self) -> Tuple[int, int, int, int, int, int]:
        """Return (cursor_x, cursor_y, mon_x, mon_y, mon_w, mon_h) using GDK3."""
        try:
            gdk_display = Gdk.Display.get_default()
            if gdk_display is None:
                return (0, 0, 0, 0, 1920, 1080)

            seat = gdk_display.get_default_seat()
            pointer = seat.get_pointer() if seat is not None else None
            if pointer is not None:
                _screen, cx, cy = pointer.get_position()
            else:
                cx, cy = 0, 0

            monitor = gdk_display.get_monitor_at_point(cx, cy)
            if monitor is None:
                monitor = gdk_display.get_primary_monitor()
            if monitor is None and gdk_display.get_n_monitors() > 0:
                monitor = gdk_display.get_monitor(0)

            if monitor is not None:
                rect = monitor.get_workarea()
                if rect.width <= 0 or rect.height <= 0:
                    rect = monitor.get_geometry()
                return (int(cx), int(cy), int(rect.x), int(rect.y), int(rect.width), int(rect.height))

            return (int(cx), int(cy), 0, 0, 1920, 1080)
        except Exception as exc:
            logger.debug("Falling back to default monitor geometry: %s", exc)
            return (0, 0, 0, 0, 1920, 1080)

    def close(self) -> None:
        """Release bound hotkeys and close the X11 Display connection."""
        self.unbind_all()
        if self._display is not None:
            try:
                self._display.close()
            except Exception:
                pass
            self._display = None
            self._root = None
            self._has_xtest = False
