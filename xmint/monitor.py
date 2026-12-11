"""Clipboard monitor, multi-format selection server, X11 persistence, and PasteStack."""

from __future__ import annotations

import hashlib
import logging
import os
import struct
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import unquote, urlparse

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")

from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

from xmint.config import Config
from xmint.models import ClipItem, ContentType
from xmint.storage import ClipStorage
from xmint.x11_bridge import WindowInfo, X11Bridge

logger = logging.getLogger(__name__)

# Lowercase substrings checked against advertised X11 clipboard target names.
_PASSWORD_TARGET_HINTS: Tuple[str, ...] = (
    "x-kde-passwordmanagerhint",
    "secret",
    "application/x-bitwarden",
    "x-keepass",
)

_TEXT_TARGETS: Tuple[str, ...] = (
    "UTF8_STRING",
    "text/plain;charset=utf-8",
    "text/plain",
    "STRING",
)

_IMAGE_TARGETS: Tuple[str, ...] = (
    "image/png",
    "image/bmp",
    "image/jpeg",
    "image/tiff",
)

_IMAGE_CAPTURE_TARGETS: Set[str] = {
    "image/png",
    "image/jpeg",
    "image/bmp",
    "image/tiff",
    "image/webp",
}

_PLAIN_TEXT_CAPTURE_TARGETS: Set[str] = {
    "UTF8_STRING",
    "text/plain;charset=utf-8",
    "text/plain",
    "STRING",
    "TEXT",
    "COMPOUND_TEXT",
}

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class PasteStack:
    """FIFO queue of clip IDs for sequential multi-paste workflows."""

    def __init__(
        self,
        items: Optional[Iterable[int]] = None,
        on_changed: Optional[Callable[[int], None]] = None,
    ) -> None:
        self._items: List[int] = []
        self._on_changed: Optional[Callable[[int], None]] = on_changed
        if items is not None:
            for clip_id in items:
                cid = int(clip_id)
                if cid not in self._items:
                    self._items.append(cid)

    @property
    def items(self) -> List[int]:
        """Return a shallow copy of queued clip IDs in FIFO order."""
        return list(self._items)

    @property
    def size(self) -> int:
        return len(self._items)

    @property
    def on_changed(self) -> Optional[Callable[[int], None]]:
        return self._on_changed

    @on_changed.setter
    def on_changed(self, callback: Optional[Callable[[int], None]]) -> None:
        self._on_changed = callback

    def _notify(self) -> None:
        if self._on_changed is not None:
            try:
                self._on_changed(len(self._items))
            except Exception:
                logger.exception("PasteStack on_changed callback failed")

    def push(self, clip_id: int) -> None:
        cid = int(clip_id)
        if cid not in self._items:
            self._items.append(cid)
            self._notify()

    def toggle(self, clip_id: int) -> bool:
        """Add clip_id if absent (returns True) or remove if present (returns False)."""
        cid = int(clip_id)
        if cid in self._items:
            self._items.remove(cid)
            self._notify()
            return False
        self._items.append(cid)
        self._notify()
        return True

    def remove(self, clip_id: int) -> bool:
        cid = int(clip_id)
        if cid in self._items:
            self._items.remove(cid)
            self._notify()
            return True
        return False

    def pop_next(self) -> Optional[int]:
        if not self._items:
            return None
        cid = self._items.pop(0)
        self._notify()
        return cid

    def contains(self, clip_id: int) -> bool:
        return int(clip_id) in self._items

    def position(self, clip_id: int) -> Optional[int]:
        """Return 1-based FIFO position of clip_id, or None if not queued."""
        try:
            return self._items.index(int(clip_id)) + 1
        except ValueError:
            return None

    def clear(self) -> None:
        if not self._items:
            return
        self._items.clear()
        self._notify()

    def __contains__(self, clip_id: object) -> bool:
        if not isinstance(clip_id, int):
            return False
        return clip_id in self._items

    def __len__(self) -> int:
        return len(self._items)


@dataclass
class _ServedPayload:
    """Data currently served by our X11 selection owner widget."""

    kind: str  # "text" | "image" | "files"
    text: str = ""
    html: Optional[str] = None
    png_bytes: Optional[bytes] = None
    pixbuf: Optional[GdkPixbuf.Pixbuf] = None
    uris: List[str] = field(default_factory=list)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _png_dimensions(png_bytes: bytes) -> Tuple[int, int]:
    """Read PNG width/height directly from the IHDR header, falling back to GdkPixbuf."""
    if len(png_bytes) >= 24 and png_bytes[:8] == _PNG_SIGNATURE and png_bytes[12:16] == b"IHDR":
        width, height = struct.unpack(">II", png_bytes[16:24])
        if width > 0 and height > 0:
            return (int(width), int(height))

    try:
        loader = GdkPixbuf.PixbufLoader.new()
        loader.write(png_bytes)
        loader.close()
        pb = loader.get_pixbuf()
        if pb is not None:
            return (int(pb.get_width()), int(pb.get_height()))
    except Exception:
        pass
    return (0, 0)


def _decode_html_bytes(raw: bytes) -> str:
    """Decode text/html clipboard payloads (UTF-8 or UTF-16 with BOM from Firefox/Chromium)."""
    if not raw:
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", errors="replace")
    else:
        text = raw.decode("utf-8", errors="replace")
    return text.rstrip("\x00")


def _parse_gnome_copied_files(raw: bytes) -> List[str]:
    text = raw.decode("utf-8", errors="replace").rstrip("\x00")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return []
    if lines[0].lower() in ("copy", "cut"):
        lines = lines[1:]
    return [u for u in lines if "://" in u]


def _parse_uri_list(raw: bytes) -> List[str]:
    text = raw.decode("utf-8", errors="replace").rstrip("\x00")
    uris: List[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        uris.append(line)
    return uris


def _uris_to_display_text(uris: Sequence[str]) -> str:
    paths: List[str] = []
    for uri in uris:
        parsed = urlparse(uri)
        if parsed.scheme == "file" and parsed.path:
            paths.append(unquote(parsed.path))
        else:
            paths.append(uri)
    return "\n".join(paths)


def _is_excluded_window(win_info: Optional[WindowInfo], excluded_apps: Sequence[str]) -> bool:
    if win_info is None or not excluded_apps:
        return False
    haystacks = [
        (win_info.wm_class or "").strip().lower(),
        (win_info.app_name or "").strip().lower(),
    ]
    for raw_entry in excluded_apps:
        needle = (raw_entry or "").strip().lower()
        if not needle:
            continue
        for hay in haystacks:
            if not hay:
                continue
            if hay == needle or needle in hay:
                return True
    return False


def _has_password_manager_target(target_names: Iterable[str]) -> bool:
    for name in target_names:
        low = (name or "").lower()
        for hint in _PASSWORD_TARGET_HINTS:
            if hint in low:
                return True
    return False


class ClipboardMonitor:
    """Watches X11 CLIPBOARD owner-change events and serves multi-MIME clipboard writes."""

    def __init__(
        self,
        storage: ClipStorage,
        config: Config,
        x11: X11Bridge,
        on_clip_added: Optional[Callable[[ClipItem], None]] = None,
        on_paused_changed: Optional[Callable[[bool], None]] = None,
        auto_start: bool = True,
    ) -> None:
        self._storage = storage
        self._config = config
        self._x11 = x11
        self._on_clip_added = on_clip_added
        self._on_paused_changed = on_paused_changed

        self._paused: bool = False
        self._clipboard: Optional[Gtk.Clipboard] = None
        self._owner_change_hid: Optional[int] = None
        self._owner_widget: Optional[Gtk.Invisible] = None
        self._served_payload: Optional[_ServedPayload] = None

        self._capture_seq: int = 0
        self._self_write_until: float = 0.0
        self._self_write_hashes: Dict[str, float] = {}
        self._last_persistable_clip: Optional[ClipItem] = None
        self._last_reassert_ts: float = 0.0

        self._atom_html: Optional[Gdk.Atom] = None
        self._atom_png: Optional[Gdk.Atom] = None
        self._atom_uri_list: Optional[Gdk.Atom] = None
        self._atom_gnome_files: Optional[Gdk.Atom] = None

        if Gdk.Display.get_default() is not None:
            self._init_gtk_resources()
            if auto_start:
                self.start()

    def _init_gtk_resources(self) -> None:
        self._atom_html = Gdk.Atom.intern("text/html", False)
        self._atom_png = Gdk.Atom.intern("image/png", False)
        self._atom_uri_list = Gdk.Atom.intern("text/uri-list", False)
        self._atom_gnome_files = Gdk.Atom.intern("x-special/gnome-copied-files", False)

        self._clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        self._owner_widget = Gtk.Invisible()
        self._owner_widget.realize()
        self._owner_widget.connect("selection-get", self._on_selection_get)
        self._owner_widget.connect("selection-clear-event", self._on_selection_clear)

    @property
    def paused(self) -> bool:
        return self._paused

    def set_paused(self, paused: bool) -> None:
        paused_bool = bool(paused)
        if paused_bool == self._paused:
            return
        self._paused = paused_bool
        if self._on_paused_changed is not None:
            try:
                self._on_paused_changed(self._paused)
            except Exception:
                logger.exception("ClipboardMonitor on_paused_changed callback failed")

    def toggle_paused(self) -> bool:
        self.set_paused(not self._paused)
        return self._paused

    def apply_config(self, config: Config) -> None:
        self._config = config

    def clear_persisted_clip(self, *, only_if_unpinned: bool = False) -> None:
        """Drop cached persistence clip (e.g. after clearing history)."""
        if self._last_persistable_clip is None:
            return
        if only_if_unpinned and self._last_persistable_clip.pinned:
            return
        self._last_persistable_clip = None

    def start(self) -> None:
        if self._clipboard is None:
            if Gdk.Display.get_default() is None:
                return
            self._init_gtk_resources()
        if self._clipboard is not None and self._owner_change_hid is None:
            self._owner_change_hid = self._clipboard.connect(
                "owner-change", self._on_owner_change
            )

    def stop(self) -> None:
        if self._clipboard is not None and self._owner_change_hid is not None:
            try:
                self._clipboard.disconnect(self._owner_change_hid)
            except Exception:
                pass
            self._owner_change_hid = None

        # Hand off plain text to X11 clipboard manager on clean shutdown if we own it.
        if (
            self._clipboard is not None
            and self._served_payload is not None
            and self._served_payload.kind == "text"
            and self._served_payload.text
        ):
            try:
                self._clipboard.set_text(self._served_payload.text, -1)
                self._clipboard.store()
            except Exception:
                pass

        if self._owner_widget is not None:
            try:
                self._owner_widget.destroy()
            except Exception:
                pass
            self._owner_widget = None

    # ------------------------------------------------------------------
    # Self-write guard helpers
    # ------------------------------------------------------------------

    def _arm_self_write(self, *hashes: str, window_s: float = 0.4, hash_ttl_s: float = 2.0) -> None:
        now = time.monotonic()
        self._self_write_until = max(self._self_write_until, now + window_s)
        self._prune_self_write_hashes(now)
        for h in hashes:
            if h:
                self._self_write_hashes[h] = now + hash_ttl_s

    def _prune_self_write_hashes(self, now: Optional[float] = None) -> None:
        ts = time.monotonic() if now is None else now
        expired = [k for k, exp in self._self_write_hashes.items() if exp <= ts]
        for k in expired:
            self._self_write_hashes.pop(k, None)

    def _is_self_write_hash(self, digest: str) -> bool:
        now = time.monotonic()
        self._prune_self_write_hashes(now)
        exp = self._self_write_hashes.get(digest)
        return exp is not None and exp > now

    def _event_is_our_owner(self, event: Gdk.EventOwnerChange) -> bool:
        if self._owner_widget is None or event.owner is None:
            return False
        own_win = self._owner_widget.get_window()
        if own_win is None:
            return False
        if event.owner == own_win:
            return True
        try:
            return int(event.owner.get_xid()) == int(own_win.get_xid())
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Clipboard watching & X11 persistence
    # ------------------------------------------------------------------

    def _on_owner_change(self, clipboard: Gtk.Clipboard, event: Gdk.EventOwnerChange) -> None:
        # 1. X11 Clipboard Persistence: source app closed and dropped clipboard ownership.
        if event.owner is None:
            if event.reason in (Gdk.OwnerChange.DESTROY, Gdk.OwnerChange.CLOSE):
                self._handle_owner_dropped()
            return

        # 2. Ignore our own programmatic selection writes (exact XID check; no blind blackout).
        if self._event_is_our_owner(event):
            return

        # 3. Respect paused / incognito mode.
        if self._paused:
            return

        # 4. Inspect active source window right away while it still has focus.
        win_info = self._x11.get_active_window()
        if self._config.ignore_password_managers and _is_excluded_window(
            win_info, self._config.excluded_apps
        ):
            # Do not re-assert stale clipboard data if a password manager later auto-clears.
            self._last_persistable_clip = None
            return

        self._capture_seq += 1
        seq = self._capture_seq
        clipboard.request_targets(
            lambda cb, atoms, *_extra: self._on_targets_received(cb, atoms, seq, win_info)
        )

    def _handle_owner_dropped(self) -> None:
        if self._paused or self._last_persistable_clip is None:
            return
        now = time.monotonic()
        if now - self._last_reassert_ts < 0.5:
            return
        self._last_reassert_ts = now
        clip = self._last_persistable_clip
        GLib.idle_add(self._reassert_clip_idle, clip)

    def _reassert_clip_idle(self, clip: ClipItem) -> bool:
        if self._paused:
            return False
        try:
            self.write_clip(clip, plain_only=False)
        except Exception as exc:
            logger.debug("Clipboard persistence re-assertion failed: %s", exc)
        return False

    def _on_targets_received(
        self,
        clipboard: Gtk.Clipboard,
        atoms: Optional[Sequence[Gdk.Atom]],
        seq: int,
        win_info: Optional[WindowInfo],
    ) -> None:
        if seq != self._capture_seq or self._paused or not atoms:
            return

        target_names = [a.name() for a in atoms if a is not None]
        target_set = set(target_names)
        if not target_set:
            return

        # Privacy guard via clipboard target hints (KeePassXC, Bitwarden, KDE/GNOME secret hints).
        if self._config.ignore_password_managers and _has_password_manager_target(target_names):
            self._last_persistable_clip = None
            return

        # Priority 1: Nemo / desktop file URIs.
        if "x-special/gnome-copied-files" in target_set and self._atom_gnome_files is not None:
            clipboard.request_contents(
                self._atom_gnome_files,
                lambda cb, sd, *_extra: self._on_files_received(cb, sd, seq, win_info, is_gnome=True),
            )
            return

        if "text/uri-list" in target_set and self._atom_uri_list is not None:
            clipboard.request_contents(
                self._atom_uri_list,
                lambda cb, sd, *_extra: self._on_files_received(cb, sd, seq, win_info, is_gnome=False),
            )
            return

        has_image = bool(target_set & _IMAGE_CAPTURE_TARGETS)
        has_plain = bool(target_set & _PLAIN_TEXT_CAPTURE_TARGETS)
        has_html = "text/html" in target_set

        # Priority 2: Pure image copy (screenshots, browser "Copy Image").
        if has_image and not has_plain:
            self._request_image_capture(clipboard, target_set, seq, win_info)
            return

        # Priority 3: Text (plus optional rich HTML for formatted pasting).
        if has_plain or has_html:
            self._request_text_and_html(
                clipboard,
                seq,
                win_info,
                want_text=has_plain,
                want_html=has_html,
                fallback_image_targets=target_set if has_image else None,
            )

    def _on_files_received(
        self,
        clipboard: Gtk.Clipboard,
        selection_data: Optional[Gtk.SelectionData],
        seq: int,
        win_info: Optional[WindowInfo],
        *,
        is_gnome: bool,
    ) -> None:
        if seq != self._capture_seq or self._paused or selection_data is None:
            return
        if selection_data.get_length() <= 0:
            return

        raw = bytes(selection_data.get_data() or b"")
        uris = _parse_gnome_copied_files(raw) if is_gnome else _parse_uri_list(raw)
        if not uris:
            return

        display_text = _uris_to_display_text(uris)
        uris_hash = _sha256_text("\n".join(uris))
        if self._is_self_write_hash(uris_hash) or self._is_self_write_hash(_sha256_text(display_text)):
            return

        self._store_captured_clip(
            text=display_text,
            content_type=ContentType.FILES,
            uris=uris,
            win_info=win_info,
        )

    def _request_image_capture(
        self,
        clipboard: Gtk.Clipboard,
        target_set: Set[str],
        seq: int,
        win_info: Optional[WindowInfo],
    ) -> None:
        if "image/png" in target_set and self._atom_png is not None:
            clipboard.request_contents(
                self._atom_png,
                lambda cb, sd, *_extra: self._on_png_received(cb, sd, seq, win_info),
            )
        else:
            clipboard.request_image(
                lambda cb, pixbuf, *_extra: self._on_pixbuf_received(cb, pixbuf, seq, win_info)
            )

    def _on_png_received(
        self,
        clipboard: Gtk.Clipboard,
        selection_data: Optional[Gtk.SelectionData],
        seq: int,
        win_info: Optional[WindowInfo],
    ) -> None:
        if seq != self._capture_seq or self._paused or selection_data is None:
            return
        if selection_data.get_length() <= 0:
            clipboard.request_image(
                lambda cb, pixbuf, *_extra: self._on_pixbuf_received(cb, pixbuf, seq, win_info)
            )
            return

        png_bytes = bytes(selection_data.get_data() or b"")
        self._finalize_image_capture(png_bytes, win_info)

    def _on_pixbuf_received(
        self,
        _clipboard: Gtk.Clipboard,
        pixbuf: Optional[GdkPixbuf.Pixbuf],
        seq: int,
        win_info: Optional[WindowInfo],
    ) -> None:
        if seq != self._capture_seq or self._paused or pixbuf is None:
            return
        try:
            ok, buf = pixbuf.save_to_bufferv("png", [], [])
            if not ok or not buf:
                return
            self._finalize_image_capture(
                bytes(buf),
                win_info,
                width=int(pixbuf.get_width()),
                height=int(pixbuf.get_height()),
            )
        except Exception as exc:
            logger.debug("Failed encoding pixbuf to PNG: %s", exc)

    def _finalize_image_capture(
        self,
        png_bytes: bytes,
        win_info: Optional[WindowInfo],
        *,
        width: int = 0,
        height: int = 0,
    ) -> None:
        if not png_bytes:
            return
        max_bytes = max(1, int(self._config.max_image_mb)) * 1024 * 1024
        if len(png_bytes) > max_bytes:
            logger.debug(
                "Skipping image clip (%d bytes exceeds max_image_mb=%d)",
                len(png_bytes),
                self._config.max_image_mb,
            )
            return

        if self._is_self_write_hash(_sha256_bytes(png_bytes)):
            return

        if width <= 0 or height <= 0:
            width, height = _png_dimensions(png_bytes)

        self._store_captured_clip(
            text="",
            content_type=ContentType.IMAGE,
            image_bytes=png_bytes,
            image_width=width,
            image_height=height,
            win_info=win_info,
        )

    def _request_text_and_html(
        self,
        clipboard: Gtk.Clipboard,
        seq: int,
        win_info: Optional[WindowInfo],
        *,
        want_text: bool,
        want_html: bool,
        fallback_image_targets: Optional[Set[str]],
    ) -> None:
        state: Dict[str, object] = {
            "text_done": not want_text,
            "html_done": not want_html,
            "text": "",
            "html": None,
        }

        def maybe_finish() -> None:
            if not (state["text_done"] and state["html_done"]):
                return
            if seq != self._capture_seq or self._paused:
                return

            text_val = str(state["text"] or "")
            html_val = state["html"] if isinstance(state["html"], str) else None

            if not text_val.strip():
                if fallback_image_targets is not None:
                    self._request_image_capture(clipboard, fallback_image_targets, seq, win_info)
                    return
                if html_val and html_val.strip():
                    text_val = html_val
                else:
                    return

            if self._is_self_write_hash(_sha256_text(text_val)):
                return

            self._store_captured_clip(
                text=text_val,
                content_type=None,
                html=html_val if (html_val and html_val.strip()) else None,
                win_info=win_info,
            )

        if want_text:
            def _on_text(_cb: Gtk.Clipboard, text: Optional[str], *_extra: object) -> None:
                state["text"] = text or ""
                state["text_done"] = True
                maybe_finish()

            clipboard.request_text(_on_text)

        if want_html and self._atom_html is not None:
            def _on_html(
                _cb: Gtk.Clipboard, sd: Optional[Gtk.SelectionData], *_extra: object
            ) -> None:
                if sd is not None and sd.get_length() > 0:
                    raw = bytes(sd.get_data() or b"")
                    decoded = _decode_html_bytes(raw)
                    if decoded.strip():
                        state["html"] = decoded
                state["html_done"] = True
                maybe_finish()

            clipboard.request_contents(self._atom_html, _on_html)

    def _store_captured_clip(
        self,
        *,
        text: str,
        content_type: Optional[ContentType] = None,
        html: Optional[str] = None,
        image_bytes: Optional[bytes] = None,
        image_width: int = 0,
        image_height: int = 0,
        uris: Optional[List[str]] = None,
        win_info: Optional[WindowInfo] = None,
    ) -> None:
        source_app = win_info.app_name if win_info is not None else ""
        source_wm_class = win_info.wm_class if win_info is not None else ""
        source_icon = win_info.icon_name if win_info is not None else ""

        try:
            clip = self._storage.add_clip(
                text=text,
                content_type=content_type,
                html=html,
                image_bytes=image_bytes,
                image_width=image_width,
                image_height=image_height,
                uris=uris,
                source_app=source_app,
                source_wm_class=source_wm_class,
                source_icon=source_icon,
                deduplicate=self._config.deduplicate,
                max_history=self._config.max_history,
            )
        except Exception:
            logger.exception("Failed to store captured clipboard item")
            return

        if clip is None:
            return

        self._last_persistable_clip = clip
        if self._on_clip_added is not None:
            try:
                self._on_clip_added(clip)
            except Exception:
                logger.exception("ClipboardMonitor on_clip_added callback failed")

    # ------------------------------------------------------------------
    # Multi-MIME programmatic clipboard writes (selection ownership)
    # ------------------------------------------------------------------

    def write_clip(self, clip: ClipItem, *, plain_only: bool = False) -> None:
        """Write clip to the X11 CLIPBOARD advertising exact MIME targets."""
        if self._owner_widget is None:
            if Gdk.Display.get_default() is None:
                return
            self._init_gtk_resources()
        assert self._owner_widget is not None

        # 1. Image clip
        if clip.content_type == ContentType.IMAGE and clip.image_path and not plain_only:
            if not os.path.isfile(clip.image_path):
                logger.warning("Image blob missing on disk: %s", clip.image_path)
                return
            try:
                with open(clip.image_path, "rb") as fh:
                    png_bytes = fh.read()
            except OSError as exc:
                logger.warning("Failed reading image blob %s: %s", clip.image_path, exc)
                return

            payload = _ServedPayload(kind="image", png_bytes=png_bytes)
            targets = [Gtk.TargetEntry.new(t, 0, i) for i, t in enumerate(_IMAGE_TARGETS)]
            self._arm_self_write(_sha256_bytes(png_bytes))
            self._last_persistable_clip = clip
            self._assert_selection(payload, targets)
            return

        # 2. File URI clip (Nemo / desktop file managers + plain path fallback)
        if clip.content_type == ContentType.FILES and clip.uris and not plain_only:
            uris = list(clip.uris)
            text = clip.text or _uris_to_display_text(uris)
            payload = _ServedPayload(kind="files", text=text, uris=uris)
            target_names = (
                "x-special/gnome-copied-files",
                "text/uri-list",
                *_TEXT_TARGETS,
            )
            targets = [Gtk.TargetEntry.new(t, 0, i) for i, t in enumerate(target_names)]
            self._arm_self_write(_sha256_text("\n".join(uris)), _sha256_text(text))
            self._last_persistable_clip = clip
            self._assert_selection(payload, targets)
            return

        # 3. Text / HTML / Code / URL / Color (or plain-only mode for files/HTML)
        text = clip.text or ""
        if not text and clip.uris:
            text = _uris_to_display_text(clip.uris)

        html = clip.html if (clip.html and not plain_only) else None
        payload = _ServedPayload(kind="text", text=text, html=html)
        target_names_list = list(_TEXT_TARGETS)
        if html is not None:
            target_names_list.append("text/html")
        targets = [Gtk.TargetEntry.new(t, 0, i) for i, t in enumerate(target_names_list)]
        self._arm_self_write(_sha256_text(text))
        self._last_persistable_clip = clip
        self._assert_selection(payload, targets)

    def write_text(self, text: str) -> None:
        """Write plain UTF-8 text to the X11 CLIPBOARD without triggering self-capture."""
        if self._owner_widget is None:
            if Gdk.Display.get_default() is None:
                return
            self._init_gtk_resources()
        assert self._owner_widget is not None

        payload = _ServedPayload(kind="text", text=text, html=None)
        targets = [Gtk.TargetEntry.new(t, 0, i) for i, t in enumerate(_TEXT_TARGETS)]
        self._arm_self_write(_sha256_text(text))
        self._assert_selection(payload, targets)

    def _assert_selection(
        self,
        payload: _ServedPayload,
        targets: List[Gtk.TargetEntry],
    ) -> None:
        assert self._owner_widget is not None
        self._served_payload = payload
        Gtk.selection_clear_targets(self._owner_widget, Gdk.SELECTION_CLIPBOARD)
        Gtk.selection_add_targets(self._owner_widget, Gdk.SELECTION_CLIPBOARD, targets)
        Gtk.selection_owner_set(self._owner_widget, Gdk.SELECTION_CLIPBOARD, Gdk.CURRENT_TIME)

    def _on_selection_get(
        self,
        _widget: Gtk.Widget,
        selection_data: Gtk.SelectionData,
        _info: int,
        _time: int,
    ) -> None:
        payload = self._served_payload
        if payload is None:
            return

        target_atom = selection_data.get_target()
        target_name = target_atom.name() if target_atom is not None else ""

        if payload.kind == "image" and payload.png_bytes is not None:
            if target_name == "image/png":
                selection_data.set(target_atom, 8, payload.png_bytes)
                return
            if payload.pixbuf is None:
                try:
                    loader = GdkPixbuf.PixbufLoader.new()
                    loader.write(payload.png_bytes)
                    loader.close()
                    payload.pixbuf = loader.get_pixbuf()
                except Exception:
                    payload.pixbuf = None
            if payload.pixbuf is not None:
                selection_data.set_pixbuf(payload.pixbuf)
            return

        if payload.kind == "files" and payload.uris:
            if target_name == "x-special/gnome-copied-files":
                body = ("copy\n" + "\n".join(payload.uris)).encode("utf-8")
                selection_data.set(target_atom, 8, body)
                return
            if target_name == "text/uri-list":
                body = ("\r\n".join(payload.uris) + "\r\n").encode("utf-8")
                selection_data.set(target_atom, 8, body)
                return
            selection_data.set_text(payload.text, -1)
            return

        if target_name == "text/html" and payload.html is not None:
            selection_data.set(target_atom, 8, payload.html.encode("utf-8"))
            return

        selection_data.set_text(payload.text, -1)

    def _on_selection_clear(self, _widget: Gtk.Widget, _event: Gdk.EventSelection) -> bool:
        self._served_payload = None
        return False
