"""Compact native GTK3 clip row widget and Cairo swatch/thumbnail helpers."""

from __future__ import annotations

import math
import os
from typing import Optional, Tuple
from urllib.parse import unquote, urlparse

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GdkPixbuf, Gtk, Pango

from xmint.detector import format_bytes, format_relative_time, parse_color
from xmint.models import ClipItem, ContentType
from xmint.ui import (
    load_thumbnail_pixbuf,
    make_app_or_type_icon,
    make_symbolic_icon,
)


def uri_to_local_path(uri: str) -> str:
    """Convert a file:// URI into a decoded local path string."""
    if uri.startswith("file://"):
        parsed = urlparse(uri)
        return unquote(parsed.path)
    return uri


def _rounded_rect(
    cr: cairo.Context, x: float, y: float, w: float, h: float, r: float
) -> None:
    """Trace a rounded rectangle path on a Cairo context."""
    r = min(r, w / 2.0, h / 2.0)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


class ColorSwatch(Gtk.DrawingArea):
    """Crisp Cairo-rendered color swatch with rounded corners and alpha grid."""

    def __init__(
        self,
        rgba: Tuple[float, float, float, float],
        width: int = 14,
        height: int = 14,
        radius: float = 3.0,
    ) -> None:
        super().__init__()
        self._rgba = rgba
        self._radius = radius
        self.set_size_request(width, height)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self._on_draw)

    def set_rgba(self, rgba: Tuple[float, float, float, float]) -> None:
        self._rgba = rgba
        self.queue_draw()

    def _on_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        alloc = widget.get_allocation()
        w = max(1, alloc.width)
        h = max(1, alloc.height)
        r, g, b, a = self._rgba

        cr.save()
        _rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, self._radius)
        cr.clip()

        # Subtle checkerboard behind translucent colors.
        if a < 0.999:
            cell = max(4, min(8, min(w, h) // 3))
            for y in range(0, h, cell):
                for x in range(0, w, cell):
                    light = ((x // cell) + (y // cell)) % 2 == 0
                    shade = 0.85 if light else 0.65
                    cr.set_source_rgb(shade, shade, shade)
                    cr.rectangle(x, y, cell, cell)
                    cr.fill()

        cr.set_source_rgba(r, g, b, a)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        cr.restore()

        # Subtle theme-aware 1px border so white/black swatches stay visible.
        style = widget.get_style_context()
        ok, border_color = style.lookup_color("borders")
        if ok:
            cr.set_source_rgba(
                border_color.red,
                border_color.green,
                border_color.blue,
                max(0.55, border_color.alpha),
            )
        else:
            cr.set_source_rgba(0.5, 0.5, 0.5, 0.45)

        cr.set_line_width(1.0)
        _rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, self._radius)
        cr.stroke()
        return False


class RoundedThumbnail(Gtk.DrawingArea):
    """Crisp 28x20 Cairo-clipped thumbnail for image clip rows."""

    def __init__(
        self,
        pixbuf: GdkPixbuf.Pixbuf,
        width: int = 28,
        height: int = 20,
        radius: float = 3.0,
    ) -> None:
        super().__init__()
        self._pixbuf = pixbuf
        self._radius = radius
        self.set_size_request(width, height)
        self.set_valign(Gtk.Align.CENTER)
        self.get_style_context().add_class("xmint-row-thumb")
        self.connect("draw", self._on_draw)

    def _on_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        alloc = widget.get_allocation()
        w = max(1, alloc.width)
        h = max(1, alloc.height)

        cr.save()
        _rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, self._radius)
        cr.clip()

        style = widget.get_style_context()
        ok_bg, bg_color = style.lookup_color("theme_bg_color")
        if ok_bg:
            cr.set_source_rgba(bg_color.red, bg_color.green, bg_color.blue, 1.0)
        else:
            cr.set_source_rgba(0.5, 0.5, 0.5, 0.12)
        cr.rectangle(0, 0, w, h)
        cr.fill()

        pw = self._pixbuf.get_width()
        ph = self._pixbuf.get_height()
        ox = (w - pw) / 2.0
        oy = (h - ph) / 2.0
        Gdk.cairo_set_source_pixbuf(cr, self._pixbuf, ox, oy)
        cr.paint()
        cr.restore()

        ok, border_color = style.lookup_color("borders")
        if ok:
            cr.set_source_rgba(
                border_color.red,
                border_color.green,
                border_color.blue,
                0.65,
            )
        else:
            cr.set_source_rgba(0.5, 0.5, 0.5, 0.4)
        cr.set_line_width(1.0)
        _rounded_rect(cr, 0.5, 0.5, w - 1.0, h - 1.0, self._radius)
        cr.stroke()
        return False


def _row_display_text(clip: ClipItem) -> str:
    """Produce a concise, clean single-line label for a clip row."""
    if clip.content_type == ContentType.IMAGE:
        if clip.text and clip.text.strip():
            return clip.preview_text(120)
        if clip.byte_size > 0:
            return f"Image \u00b7 {format_bytes(clip.byte_size)}"
        return "Image"

    if clip.content_type == ContentType.FILES and clip.uris:
        paths = [uri_to_local_path(u) for u in clip.uris]
        first = os.path.basename(paths[0].rstrip(os.sep)) or paths[0]
        if len(paths) == 1:
            return first
        return f"{first} (+{len(paths) - 1} more)"

    text = clip.preview_text(160)
    return text if text else "(Empty)"


def _row_meta_text(clip: ClipItem) -> str:
    """Produce compact right-hand metadata (image dims or relative time)."""
    if (
        clip.content_type == ContentType.IMAGE
        and clip.image_width > 0
        and clip.image_height > 0
    ):
        return f"{clip.image_width}\u00d7{clip.image_height}"
    return format_relative_time(clip.updated_at)


class ClipRow(Gtk.ListBoxRow):
    """Single compact clipboard history row optimized for fast list rendering."""

    def __init__(
        self,
        clip: ClipItem,
        *,
        shortcut_index: Optional[int] = None,
        stack_position: Optional[int] = None,
    ) -> None:
        super().__init__()
        self.clip: ClipItem = clip
        self.clip_id: int = clip.id

        self.get_style_context().add_class("xmint-row")
        self.set_activatable(True)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        self.add(box)
        self._box = box

        # Left visual indicator: swatch (COLOR), rounded thumbnail (IMAGE), or 16px app/type icon.
        left_widget = self._build_left_widget(clip)
        box.pack_start(left_widget, False, False, 0)

        # Middle: optional alias tag + clean single-line ellipsized text.
        if clip.alias:
            alias_lbl = Gtk.Label(label=clip.alias)
            alias_lbl.set_xalign(0.0)
            alias_lbl.set_valign(Gtk.Align.CENTER)
            alias_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            alias_lbl.set_max_width_chars(18)
            alias_lbl.get_style_context().add_class("xmint-alias-tag")
            box.pack_start(alias_lbl, False, False, 0)

        text_lbl = Gtk.Label(label=_row_display_text(clip))
        text_lbl.set_xalign(0.0)
        text_lbl.set_valign(Gtk.Align.CENTER)
        text_lbl.set_hexpand(True)
        text_lbl.set_single_line_mode(True)
        text_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        box.pack_start(text_lbl, True, True, 0)
        self._text_label = text_lbl

        # Right metadata packed right-to-left (index, time/dims, pin, stack badge)
        # Optional widgets are created lazily to keep 80+ row creation sub-40ms.
        self._index_label: Optional[Gtk.Label] = None
        self._pin_icon: Optional[Gtk.Image] = None
        self._stack_label: Optional[Gtk.Label] = None

        if shortcut_index is not None and 1 <= shortcut_index <= 9:
            self._ensure_index_label(shortcut_index)

        meta_lbl = Gtk.Label(label=_row_meta_text(clip))
        meta_lbl.set_xalign(1.0)
        meta_lbl.set_valign(Gtk.Align.CENTER)
        meta_lbl.get_style_context().add_class("xmint-row-meta")
        box.pack_end(meta_lbl, False, False, 0)
        self._meta_label = meta_lbl

        if clip.pinned:
            self._ensure_pin_icon()

        if stack_position is not None and stack_position > 0:
            self._ensure_stack_label(stack_position)

    def _build_left_widget(self, clip: ClipItem) -> Gtk.Widget:
        if clip.content_type == ContentType.COLOR:
            parsed = parse_color(clip.text)
            if parsed and "rgba" in parsed:
                return ColorSwatch(parsed["rgba"], width=14, height=14, radius=3.0)

        if clip.content_type == ContentType.IMAGE and clip.image_path:
            thumb = load_thumbnail_pixbuf(clip.image_path, 28, 20)
            if thumb is not None:
                return RoundedThumbnail(thumb, width=28, height=20, radius=3.0)

        icon = make_app_or_type_icon(
            clip.source_icon, clip.content_type, pixel_size=16
        )
        icon.set_valign(Gtk.Align.CENTER)
        return icon

    def _ensure_index_label(self, index: int) -> Gtk.Label:
        if self._index_label is None:
            lbl = Gtk.Label(label=str(index))
            lbl.set_xalign(1.0)
            lbl.set_valign(Gtk.Align.CENTER)
            lbl.set_no_show_all(True)
            lbl.get_style_context().add_class("xmint-row-index")
            self._box.pack_end(lbl, False, False, 0)
            self._index_label = lbl
        else:
            self._index_label.set_text(str(index))
        self._index_label.show()
        return self._index_label

    def _ensure_pin_icon(self) -> Gtk.Image:
        if self._pin_icon is None:
            ico = make_symbolic_icon(
                ("xsi-view-pin-symbolic", "view-pin-symbolic"),
                pixel_size=12,
            )
            ico.set_valign(Gtk.Align.CENTER)
            ico.set_no_show_all(True)
            ico.get_style_context().add_class("xmint-row-pin")
            self._box.pack_end(ico, False, False, 0)
            self._pin_icon = ico
        self._pin_icon.show()
        return self._pin_icon

    def _ensure_stack_label(self, position: int) -> Gtk.Label:
        if self._stack_label is None:
            lbl = Gtk.Label(label=f"#{position}")
            lbl.set_valign(Gtk.Align.CENTER)
            lbl.set_no_show_all(True)
            lbl.get_style_context().add_class("xmint-stack-badge")
            self._box.pack_end(lbl, False, False, 0)
            self._stack_label = lbl
        else:
            self._stack_label.set_text(f"#{position}")
        self._stack_label.show()
        return self._stack_label

    def set_pinned(self, pinned: bool) -> None:
        self.clip.pinned = pinned
        if pinned:
            created = self._pin_icon is None
            self._ensure_pin_icon()
            if created:
                self._fix_right_order()
        elif self._pin_icon is not None:
            self._pin_icon.hide()

    def set_stack_position(self, position: Optional[int]) -> None:
        if position is not None and position > 0:
            created = self._stack_label is None
            self._ensure_stack_label(position)
            if created:
                self._fix_right_order()
        elif self._stack_label is not None:
            self._stack_label.hide()

    def set_shortcut_index(self, index: Optional[int]) -> None:
        if index is not None and 1 <= index <= 9:
            created = self._index_label is None
            self._ensure_index_label(index)
            if created:
                self._fix_right_order()
        elif self._index_label is not None:
            self._index_label.hide()

    def _fix_right_order(self) -> None:
        """Ensure right-side widgets stay visually ordered: [stack] [pin] [meta] [index]."""
        # Re-pack end children in exact right-to-left order.
        end_widgets = [
            w
            for w in (
                self._index_label,
                self._meta_label,
                self._pin_icon,
                self._stack_label,
            )
            if w is not None
        ]
        for w in end_widgets:
            self._box.remove(w)
        for w in end_widgets:
            self._box.pack_end(w, False, False, 0)
