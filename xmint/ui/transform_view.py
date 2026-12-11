"""Inline searchable text transform view with live before/after preview."""

from __future__ import annotations

from typing import Callable, List, Optional

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, Gtk, Pango

from xmint.transforms import TransformDef, apply_transform, filter_transforms
from xmint.ui import make_symbolic_icon


class _TransformRow(Gtk.ListBoxRow):
    """Compact row representing a single text transformation."""

    def __init__(self, transform: TransformDef) -> None:
        super().__init__()
        self.transform = transform
        self.get_style_context().add_class("xmint-row")
        self.set_activatable(True)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.add(vbox)

        name_lbl = Gtk.Label(label=transform.label)
        name_lbl.set_xalign(0.0)
        name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        name_lbl.get_style_context().add_class("xmint-transform-name")
        vbox.pack_start(name_lbl, False, False, 0)

        if transform.description:
            desc_lbl = Gtk.Label(label=transform.description)
            desc_lbl.set_xalign(0.0)
            desc_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            desc_lbl.get_style_context().add_class("xmint-transform-desc")
            vbox.pack_start(desc_lbl, False, False, 0)


class TransformView(Gtk.Box):
    """Inline searchable transform picker with live before/after preview."""

    def __init__(
        self,
        *,
        on_apply: Callable[[str], None],
        on_cancel: Callable[[], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._on_apply = on_apply
        self._on_cancel = on_cancel
        self._source_text: str = ""
        self._current_result: Optional[str] = None
        self._current_error: Optional[str] = None
        self._rows: List[_TransformRow] = []

        self._build_ui()

    def _build_ui(self) -> None:
        # Sub-header bar: Back button + inline filter SearchEntry.
        subbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        subbar.get_style_context().add_class("xmint-subbar")
        self.pack_start(subbar, False, False, 0)

        back_btn = Gtk.Button()
        back_btn.set_relief(Gtk.ReliefStyle.NONE)
        back_btn.set_can_focus(False)
        back_btn.set_tooltip_text("Back to history (Esc)")
        back_btn.get_style_context().add_class("xmint-tool-btn")
        back_btn.set_image(
            make_symbolic_icon(("go-previous-symbolic",), pixel_size=16)
        )
        back_btn.connect("clicked", lambda _btn: self._on_cancel())
        subbar.pack_start(back_btn, False, False, 0)

        search_overlay = Gtk.Overlay()
        search_overlay.set_hexpand(True)

        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_hexpand(True)
        self._search_entry.get_style_context().add_class("xmint-search-entry")
        self._search_entry.connect("changed", self._on_search_changed)
        search_overlay.add(self._search_entry)

        self._search_placeholder = Gtk.Label(label="Filter transforms\u2026")
        self._search_placeholder.set_halign(Gtk.Align.START)
        self._search_placeholder.set_valign(Gtk.Align.CENTER)
        self._search_placeholder.set_margin_start(33)
        self._search_placeholder.set_no_show_all(True)
        self._search_placeholder.get_style_context().add_class(
            "xmint-search-placeholder"
        )
        search_overlay.add_overlay(self._search_placeholder)
        search_overlay.set_overlay_pass_through(self._search_placeholder, True)
        self._search_placeholder.show()

        subbar.pack_start(search_overlay, True, True, 0)

        # Split body: left transform list, right live before/after preview.
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        body.set_vexpand(True)
        self.pack_start(body, True, True, 0)

        # Left list pane.
        left_scroll = Gtk.ScrolledWindow()
        left_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        left_scroll.set_size_request(235, -1)
        left_scroll.get_style_context().add_class("xmint-list-scroll")
        body.pack_start(left_scroll, False, True, 0)
        self._list_scroll = left_scroll

        self._listbox = Gtk.ListBox()
        self._listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._listbox.set_activate_on_single_click(False)
        self._listbox.get_style_context().add_class("xmint-list")
        self._listbox.connect("row-selected", self._on_row_selected)
        self._listbox.connect("row-activated", self._on_row_activated)
        left_scroll.add(self._listbox)

        # Vertical 1px divider.
        sep = Gtk.Box()
        sep.get_style_context().add_class("xmint-vsep")
        body.pack_start(sep, False, False, 0)

        # Right live before/after preview pane.
        preview_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        preview_box.set_hexpand(True)
        preview_box.get_style_context().add_class("xmint-preview-pane")
        body.pack_start(preview_box, True, True, 0)

        # Original section (compact top pane).
        before_hdr = Gtk.Label(label="Original")
        before_hdr.set_xalign(0.0)
        before_hdr.set_margin_start(12)
        before_hdr.set_margin_end(12)
        before_hdr.set_margin_top(8)
        before_hdr.set_margin_bottom(4)
        before_hdr.get_style_context().add_class("xmint-section-label")
        preview_box.pack_start(before_hdr, False, False, 0)

        before_scroll = Gtk.ScrolledWindow()
        before_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        before_scroll.set_size_request(-1, 96)
        preview_box.pack_start(before_scroll, False, True, 0)

        self._before_view = Gtk.TextView()
        self._before_view.set_editable(False)
        self._before_view.set_cursor_visible(False)
        self._before_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._before_view.set_left_margin(12)
        self._before_view.set_right_margin(12)
        self._before_view.set_top_margin(2)
        self._before_view.set_bottom_margin(6)
        self._before_view.get_style_context().add_class("xmint-preview-text")
        self._before_view.get_style_context().add_class("xmint-mono")
        before_scroll.add(self._before_view)

        hsep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        preview_box.pack_start(hsep, False, False, 0)

        # Transformed output section (main lower pane).
        after_hdr_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        after_hdr_box.set_margin_start(12)
        after_hdr_box.set_margin_end(12)
        after_hdr_box.set_margin_top(8)
        after_hdr_box.set_margin_bottom(4)
        preview_box.pack_start(after_hdr_box, False, False, 0)

        after_hdr = Gtk.Label(label="After Transform")
        after_hdr.set_xalign(0.0)
        after_hdr.get_style_context().add_class("xmint-section-label")
        after_hdr_box.pack_start(after_hdr, False, False, 0)

        self._meta_label = Gtk.Label()
        self._meta_label.set_xalign(1.0)
        self._meta_label.get_style_context().add_class("xmint-row-meta")
        after_hdr_box.pack_end(self._meta_label, False, False, 0)

        self._error_label = Gtk.Label()
        self._error_label.set_xalign(0.0)
        self._error_label.set_line_wrap(True)
        self._error_label.set_margin_start(12)
        self._error_label.set_margin_end(12)
        self._error_label.set_margin_bottom(6)
        self._error_label.set_no_show_all(True)
        self._error_label.get_style_context().add_class("xmint-error-label")
        preview_box.pack_start(self._error_label, False, False, 0)

        after_scroll = Gtk.ScrolledWindow()
        after_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        after_scroll.set_vexpand(True)
        preview_box.pack_start(after_scroll, True, True, 0)

        self._after_view = Gtk.TextView()
        self._after_view.set_editable(False)
        self._after_view.set_cursor_visible(False)
        self._after_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._after_view.set_left_margin(12)
        self._after_view.set_right_margin(12)
        self._after_view.set_top_margin(2)
        self._after_view.set_bottom_margin(8)
        self._after_view.get_style_context().add_class("xmint-preview-text")
        self._after_view.get_style_context().add_class("xmint-mono")
        after_scroll.add(self._after_view)

    def set_source_text(self, text: str) -> None:
        """Load source text, reset transform filter, and focus search entry."""
        self._source_text = text or ""
        # Cap huge preview render size while still applying transform to full text.
        display_orig = (
            self._source_text
            if len(self._source_text) <= 12000
            else self._source_text[:12000] + "\n\u2026"
        )
        self._before_view.get_buffer().set_text(display_orig)

        if self._search_entry.get_text():
            self._search_entry.set_text("")
        else:
            self._populate_list("")

        self._search_entry.grab_focus()

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        text = entry.get_text()
        self._search_placeholder.set_visible(not bool(text))
        self._populate_list(text.strip())

    def _populate_list(self, query: str) -> None:
        for child in self._listbox.get_children():
            self._listbox.remove(child)
        self._rows.clear()

        matches = filter_transforms(query)
        for item in matches:
            row = _TransformRow(item)
            self._rows.append(row)
            self._listbox.add(row)

        self._listbox.show_all()

        if self._rows:
            self._listbox.select_row(self._rows[0])
            self._scroll_row_into_view(self._rows[0])
        else:
            self._current_result = None
            self._current_error = None
            self._error_label.hide()
            self._after_view.get_buffer().set_text("")
            self._meta_label.set_text("No matching transforms")

    def _on_row_selected(
        self, _listbox: Gtk.ListBox, row: Optional[Gtk.ListBoxRow]
    ) -> None:
        if not isinstance(row, _TransformRow):
            self._current_result = None
            self._current_error = None
            self._error_label.hide()
            self._after_view.get_buffer().set_text("")
            self._meta_label.set_text("")
            return

        tdef = row.transform
        try:
            transformed = apply_transform(tdef.id, self._source_text)
        except Exception as exc:
            self._current_result = None
            self._current_error = str(exc) or "Transform failed"
            self._error_label.set_text(f"Cannot apply {tdef.label}: {self._current_error}")
            self._error_label.show()
            self._after_view.get_buffer().set_text("")
            self._meta_label.set_text("")
            return

        self._current_result = transformed
        self._current_error = None
        self._error_label.hide()

        preview = (
            transformed
            if len(transformed) <= 16000
            else transformed[:16000] + "\n\u2026"
        )
        self._after_view.get_buffer().set_text(preview)

        line_count = transformed.count("\n") + (1 if transformed else 0)
        self._meta_label.set_text(
            f"{line_count} {'line' if line_count == 1 else 'lines'} \u00b7 {len(transformed)} chars"
        )

    def _on_row_activated(
        self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow
    ) -> None:
        if isinstance(row, _TransformRow):
            self._on_row_selected(_listbox, row)
            self.apply_selected()

    def apply_selected(self) -> bool:
        """Apply the selected transform if valid and notify parent."""
        if self._current_result is not None and self._current_error is None:
            self._on_apply(self._current_result)
            return True
        return False

    def move_selection(self, delta: int) -> None:
        if not self._rows:
            return
        selected = self._listbox.get_selected_row()
        idx = 0
        if isinstance(selected, _TransformRow):
            try:
                idx = self._rows.index(selected)
            except ValueError:
                idx = 0
            idx = max(0, min(len(self._rows) - 1, idx + delta))
        target = self._rows[idx]
        self._listbox.select_row(target)
        self._scroll_row_into_view(target)

    def _scroll_row_into_view(self, row: Gtk.ListBoxRow) -> None:
        vadj = self._list_scroll.get_vadjustment()
        if vadj is None:
            return
        alloc = row.get_allocation()
        if alloc.height <= 0:
            return
        top = alloc.y
        bottom = alloc.y + alloc.height
        page_top = vadj.get_value()
        page_bottom = page_top + vadj.get_page_size()
        if top < page_top:
            vadj.set_value(top)
        elif bottom > page_bottom:
            vadj.set_value(max(0.0, bottom - vadj.get_page_size()))

    def handle_key_press(self, event: Gdk.EventKey) -> bool:
        """Handle keyboard shortcuts while the TransformView is active."""
        keyval = event.keyval
        state = event.state & Gtk.accelerator_get_default_mod_mask()
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)

        if keyval == Gdk.KEY_Escape:
            if self._search_entry.get_text():
                self._search_entry.set_text("")
            else:
                self._on_cancel()
            return True

        if keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down) or (
            ctrl and keyval in (Gdk.KEY_j, Gdk.KEY_J)
        ):
            self.move_selection(1)
            return True

        if keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up) or (
            ctrl and keyval in (Gdk.KEY_k, Gdk.KEY_K)
        ):
            self.move_selection(-1)
            return True

        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.apply_selected()
            return True

        return False
