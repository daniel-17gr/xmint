"""Main undecorated GTK3 clipboard popup window for xmint."""

from __future__ import annotations

import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from xmint.config import Config
from xmint.detector import format_bytes, format_relative_time, parse_color
from xmint.models import ClipItem, ContentType
from xmint.storage import ClipStorage
from xmint.ui import (
    CONTENT_TYPE_LABELS,
    load_css,
    load_thumbnail_pixbuf,
    make_mime_icon_for_path,
    make_symbolic_icon,
    resolve_icon_name,
)
from xmint.ui.row import ClipRow, ColorSwatch, uri_to_local_path
from xmint.ui.transform_view import TransformView

_INITIAL_BATCH_SIZE = 40
_IDLE_TOPUP_SIZE = 40
_SCROLL_BATCH_SIZE = 60
_SEARCH_DEBOUNCE_MS = 35
_FOCUS_OUT_GRACE_SEC = 0.18

_TEXT_EDITABLE_TYPES = {
    ContentType.TEXT,
    ContentType.CODE,
    ContentType.URL,
    ContentType.COLOR,
    ContentType.HTML,
}

# Filter identifiers and menu display labels.
_FILTERS: List[Tuple[str, str]] = [
    ("all", "All"),
    ("pinned", "Pinned"),
    ("text_code", "Text & Code"),
    ("image", "Images"),
    ("url", "Links"),
    ("files", "Files"),
    ("color", "Colors"),
]

_TAB_CYCLE_FILTERS = ("all", "pinned", "image")

_HINT_MAIN = (
    "Enter Paste \u00b7 Shift+Enter Plain \u00b7 Ctrl+P Pin \u00b7 "
    "Ctrl+T Transform \u00b7 Ctrl+E Edit \u00b7 Ctrl+S Stack \u00b7 Del Remove"
)
_HINT_TRANSFORM = "Enter Paste Transformed \u00b7 Up/Down Select \u00b7 Esc Back"
_HINT_EDIT = "Ctrl+Enter Save \u00b7 Esc Cancel"


class PopupWindow(Gtk.Window):
    """Frameless native GTK3 clipboard history popup with live inspector."""

    def __init__(
        self,
        storage: ClipStorage,
        config: Config,
        paste_stack: Optional[Any] = None,
        on_paste: Optional[Callable[[ClipItem, bool], None]] = None,
        on_paste_text: Optional[Callable[[str], None]] = None,
        on_copy: Optional[Callable[[ClipItem, bool], None]] = None,
        on_open_prefs: Optional[Callable[[], None]] = None,
        on_toggle_pause: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        load_css()

        self._storage = storage
        self._config = config
        self._paste_stack = paste_stack
        self._on_paste = on_paste
        self._on_paste_text = on_paste_text
        self._on_copy = on_copy
        self._on_open_prefs = on_open_prefs
        self._on_toggle_pause = on_toggle_pause

        self._shown: bool = False
        self._shown_at: float = 0.0
        self._paused: bool = False
        self._stack_count: int = int(getattr(paste_stack, "size", 0) or 0)
        self._show_preview: bool = bool(config.show_preview)
        self._active_filter: str = "all"
        self._context_menu_open: bool = False
        self._search_timer_id: Optional[int] = None
        self._idle_topup_id: Optional[int] = None
        self._suppress_search_signal: bool = False

        self._rows: List[ClipRow] = []
        self._loaded_offset: int = 0
        self._has_more: bool = False
        self._loading_more: bool = False
        self._editing_clip: Optional[ClipItem] = None

        self._configure_window()
        self._build_ui()
        self._update_window_size()
        self._sync_status_pills()
        self._update_footer_hints("main")

    def _configure_window(self) -> None:
        self.set_title("xmint")
        self.set_role("xmint-popup")
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_keep_above(True)
        self.set_resizable(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        self.get_style_context().add_class("xmint-popup")

        self.connect("key-press-event", self._on_key_press)
        self.connect("focus-out-event", self._on_focus_out)
        self.connect("delete-event", self._on_delete_event)

    def _build_ui(self) -> None:
        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        frame.get_style_context().add_class("xmint-frame")
        self.add(frame)

        # Primary page switcher: "main", "transform", "edit".
        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self._stack.set_hhomogeneous(False)
        self._stack.set_vexpand(True)
        self._stack.set_hexpand(True)
        frame.pack_start(self._stack, True, True, 0)

        self._main_page = self._build_main_page()
        self._stack.add_named(self._main_page, "main")

        self._transform_view = TransformView(
            on_apply=self._on_transform_apply,
            on_cancel=self._return_to_main,
        )
        self._stack.add_named(self._transform_view, "transform")

        self._edit_page = self._build_edit_page()
        self._stack.add_named(self._edit_page, "edit")

        # Bottom contextual keyboard shortcut strip (thin, muted, single bar).
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        footer.get_style_context().add_class("xmint-footer")
        frame.pack_end(footer, False, False, 0)

        self._footer_label = Gtk.Label(label=_HINT_MAIN)
        self._footer_label.set_xalign(0.0)
        self._footer_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._footer_label.set_max_width_chars(1)
        self._footer_label.get_style_context().add_class("xmint-footer-label")
        footer.pack_start(self._footer_label, True, True, 0)

        frame.show_all()
        self._apply_preview_visibility()

    def _build_main_page(self) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Top edge: compact SearchEntry + contextual pills + filter + preview + prefs.
        topbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        topbar.get_style_context().add_class("xmint-topbar")
        page.pack_start(topbar, False, False, 0)

        search_overlay = Gtk.Overlay()
        search_overlay.set_hexpand(True)

        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_hexpand(True)
        self._search_entry.get_style_context().add_class("xmint-search-entry")
        self._search_entry.connect("changed", self._on_search_changed)
        search_overlay.add(self._search_entry)

        self._search_placeholder = Gtk.Label(label="Search clipboard\u2026")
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

        topbar.pack_start(search_overlay, True, True, 0)

        # Contextual status pills (hidden unless paused or paste stack active).
        self._paused_pill = Gtk.Button(label="Paused")
        self._paused_pill.set_can_focus(False)
        self._paused_pill.set_no_show_all(True)
        self._paused_pill.set_tooltip_text("Capture paused \u2014 click to resume")
        self._paused_pill.get_style_context().add_class("xmint-pill-paused")
        self._paused_pill.connect("clicked", self._on_paused_pill_clicked)
        topbar.pack_start(self._paused_pill, False, False, 2)

        self._stack_pill = Gtk.Button(label="Stack: 0")
        self._stack_pill.set_can_focus(False)
        self._stack_pill.set_no_show_all(True)
        self._stack_pill.set_tooltip_text("Paste Stack active \u2014 click to clear")
        self._stack_pill.get_style_context().add_class("xmint-pill-stack")
        self._stack_pill.connect("clicked", self._on_stack_pill_clicked)
        topbar.pack_start(self._stack_pill, False, False, 2)

        # Compact filter MenuButton + Popover.
        self._filter_btn = Gtk.MenuButton()
        self._filter_btn.set_relief(Gtk.ReliefStyle.NONE)
        self._filter_btn.set_can_focus(False)
        self._filter_btn.set_tooltip_text("Filter clips (Tab)")
        self._filter_btn.get_style_context().add_class("xmint-filter-btn")

        filter_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        filter_btn_box.pack_start(
            make_symbolic_icon(("view-list-symbolic",), pixel_size=16),
            False,
            False,
            0,
        )
        self._filter_label = Gtk.Label()
        self._filter_label.set_no_show_all(True)
        self._filter_label.get_style_context().add_class("xmint-filter-label")
        filter_btn_box.pack_start(self._filter_label, False, False, 0)
        filter_btn_box.pack_start(
            make_symbolic_icon(("pan-down-symbolic",), pixel_size=12),
            False,
            False,
            0,
        )
        self._filter_btn.add(filter_btn_box)

        self._filter_popover = self._build_filter_popover()
        self._filter_btn.set_popover(self._filter_popover)
        topbar.pack_start(self._filter_btn, False, False, 0)

        # Preview pane toggle button.
        self._preview_btn = Gtk.ToggleButton()
        self._preview_btn.set_relief(Gtk.ReliefStyle.NONE)
        self._preview_btn.set_can_focus(False)
        self._preview_btn.set_active(self._show_preview)
        self._preview_btn.set_tooltip_text("Toggle preview pane (Ctrl+Space)")
        self._preview_btn.get_style_context().add_class("xmint-tool-btn")
        self._preview_btn.set_image(
            make_symbolic_icon(
                ("view-right-pane-symbolic", "sidebar-show-right-symbolic", "view-dual-symbolic"),
                pixel_size=16,
            )
        )
        self._preview_btn.connect("toggled", self._on_preview_toggled)
        topbar.pack_start(self._preview_btn, False, False, 0)

        # Preferences button.
        prefs_btn = Gtk.Button()
        prefs_btn.set_relief(Gtk.ReliefStyle.NONE)
        prefs_btn.set_can_focus(False)
        prefs_btn.set_tooltip_text("Preferences")
        prefs_btn.get_style_context().add_class("xmint-tool-btn")
        prefs_btn.set_image(
            make_symbolic_icon(("preferences-system-symbolic",), pixel_size=16)
        )
        prefs_btn.connect("clicked", self._on_prefs_clicked)
        topbar.pack_start(prefs_btn, False, False, 0)

        # Horizontal split: left clip list + 1px divider + right inspector preview.
        split = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        split.set_vexpand(True)
        split.set_hexpand(True)
        page.pack_start(split, True, True, 0)

        # Left side: stack switching between clip list and clean empty state.
        self._list_stack = Gtk.Stack()
        self._list_stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self._list_stack.set_hhomogeneous(False)
        self._list_stack.set_vexpand(True)
        self._list_stack.set_hexpand(False)
        self._list_stack.set_size_request(330, -1)
        split.pack_start(self._list_stack, True, True, 0)

        self._list_scroll = Gtk.ScrolledWindow()
        self._list_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._list_scroll.get_style_context().add_class("xmint-list-scroll")
        vadj = self._list_scroll.get_vadjustment()
        vadj.connect("value-changed", self._on_list_scroll)

        self._listbox = Gtk.ListBox()
        self._listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._listbox.set_activate_on_single_click(False)
        self._listbox.get_style_context().add_class("xmint-list")
        self._listbox.connect("row-selected", self._on_row_selected)
        self._listbox.connect("row-activated", self._on_row_activated)
        self._listbox.connect("button-press-event", self._on_listbox_button_press)
        self._list_scroll.add(self._listbox)
        self._list_stack.add_named(self._list_scroll, "list")

        self._empty_list_box = self._build_empty_state()
        self._list_stack.add_named(self._empty_list_box, "empty")

        # 1px vertical separator.
        self._split_sep = Gtk.Box()
        self._split_sep.set_no_show_all(True)
        self._split_sep.get_style_context().add_class("xmint-vsep")
        split.pack_start(self._split_sep, False, False, 0)

        # Right inspector preview pane.
        self._preview_container = self._build_preview_pane()
        self._preview_container.set_no_show_all(True)
        self._preview_container.set_size_request(360, -1)
        split.pack_start(self._preview_container, True, True, 0)

        return page

    def _build_filter_popover(self) -> Gtk.Popover:
        popover = Gtk.Popover()
        popover.set_modal(True)
        popover.set_position(Gtk.PositionType.BOTTOM)
        popover.get_style_context().add_class("xmint-popover")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        popover.add(box)

        self._filter_item_buttons: Dict[str, Gtk.Button] = {}
        self._filter_item_checks: Dict[str, Gtk.Image] = {}

        for key, label in _FILTERS:
            btn = Gtk.Button()
            btn.set_relief(Gtk.ReliefStyle.NONE)
            btn.get_style_context().add_class("xmint-popover-item")

            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            lbl = Gtk.Label(label=label)
            lbl.set_xalign(0.0)
            lbl.set_hexpand(True)
            row_box.pack_start(lbl, True, True, 0)

            check = make_symbolic_icon(
                ("object-select-symbolic", "emblem-ok-symbolic"), pixel_size=14
            )
            check.set_no_show_all(True)
            row_box.pack_end(check, False, False, 0)

            btn.add(row_box)
            btn.connect("clicked", self._on_filter_selected, key)
            box.pack_start(btn, False, False, 0)

            self._filter_item_buttons[key] = btn
            self._filter_item_checks[key] = check

        box.show_all()
        self._update_filter_ui()
        return popover

    def _build_empty_state(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        box.set_margin_start(24)
        box.set_margin_end(24)

        self._empty_icon = make_symbolic_icon(
            ("xsi-edit-paste-symbolic", "edit-paste-symbolic"), pixel_size=36
        )
        self._empty_icon.get_style_context().add_class("xmint-empty-icon")
        box.pack_start(self._empty_icon, False, False, 0)

        self._empty_title = Gtk.Label(label="Clipboard history is empty")
        self._empty_title.get_style_context().add_class("xmint-empty-title")
        box.pack_start(self._empty_title, False, False, 0)

        self._empty_subtitle = Gtk.Label(
            label="Copied text, links, colors, images, and files appear here."
        )
        self._empty_subtitle.set_line_wrap(True)
        self._empty_subtitle.set_justify(Gtk.Justification.CENTER)
        self._empty_subtitle.get_style_context().add_class("xmint-empty-subtitle")
        box.pack_start(self._empty_subtitle, False, False, 0)

        return box

    def _build_preview_pane(self) -> Gtk.Box:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_hexpand(True)
        outer.set_vexpand(True)
        outer.get_style_context().add_class("xmint-preview-pane")

        self._preview_stack = Gtk.Stack()
        self._preview_stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self._preview_stack.set_hhomogeneous(False)
        self._preview_stack.set_vexpand(True)
        self._preview_stack.set_hexpand(True)
        outer.pack_start(self._preview_stack, True, True, 0)

        # 1) Empty preview placeholder.
        empty_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        empty_box.set_valign(Gtk.Align.CENTER)
        empty_box.set_halign(Gtk.Align.CENTER)
        empty_lbl = Gtk.Label(label="Select a clip to preview")
        empty_lbl.get_style_context().add_class("xmint-empty-subtitle")
        empty_box.pack_start(empty_lbl, False, False, 0)
        self._preview_stack.add_named(empty_box, "empty")

        # 2) Text / Code / URL / HTML preview.
        text_scroll = Gtk.ScrolledWindow()
        text_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self._preview_text_view = Gtk.TextView()
        self._preview_text_view.set_editable(False)
        self._preview_text_view.set_cursor_visible(False)
        self._preview_text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._preview_text_view.set_left_margin(12)
        self._preview_text_view.set_right_margin(12)
        self._preview_text_view.set_top_margin(10)
        self._preview_text_view.set_bottom_margin(10)
        self._preview_text_view.get_style_context().add_class("xmint-preview-text")
        text_scroll.add(self._preview_text_view)
        self._preview_stack.add_named(text_scroll, "text")

        # 3) Image preview.
        img_outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        img_outer.set_valign(Gtk.Align.CENTER)
        img_outer.set_halign(Gtk.Align.CENTER)
        img_outer.set_margin_start(14)
        img_outer.set_margin_end(14)
        img_outer.set_margin_top(14)
        img_outer.set_margin_bottom(14)

        self._preview_image_frame = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=0
        )
        self._preview_image_frame.set_halign(Gtk.Align.CENTER)
        self._preview_image_frame.set_valign(Gtk.Align.CENTER)
        self._preview_image_frame.get_style_context().add_class(
            "xmint-preview-image-box"
        )
        self._preview_image = Gtk.Image()
        self._preview_image_frame.pack_start(self._preview_image, False, False, 0)
        img_outer.pack_start(self._preview_image_frame, False, False, 0)

        self._preview_image_missing = Gtk.Label(label="Image file is unavailable.")
        self._preview_image_missing.set_no_show_all(True)
        self._preview_image_missing.get_style_context().add_class("xmint-empty-subtitle")
        img_outer.pack_start(self._preview_image_missing, False, False, 0)

        self._preview_stack.add_named(img_outer, "image")

        # 4) Color preview (large swatch + clickable HEX / RGB / HSL rows).
        color_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        color_box.set_margin_start(14)
        color_box.set_margin_end(14)
        color_box.set_margin_top(14)
        color_box.set_margin_bottom(14)

        self._preview_color_swatch = ColorSwatch(
            (0.2, 0.65, 0.33, 1.0), width=180, height=110, radius=6.0
        )
        self._preview_color_swatch.set_hexpand(True)
        self._preview_color_swatch.set_valign(Gtk.Align.FILL)
        color_box.pack_start(self._preview_color_swatch, False, False, 0)

        hint_lbl = Gtk.Label(label="Click any format to paste")
        hint_lbl.set_xalign(0.0)
        hint_lbl.get_style_context().add_class("xmint-color-hint")
        color_box.pack_start(hint_lbl, False, False, 0)

        self._color_rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        color_box.pack_start(self._color_rows_box, False, False, 0)
        self._preview_stack.add_named(color_box, "color")

        # 5) Files preview list.
        files_scroll = Gtk.ScrolledWindow()
        files_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._preview_files_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=4
        )
        self._preview_files_box.set_margin_start(10)
        self._preview_files_box.set_margin_end(10)
        self._preview_files_box.set_margin_top(10)
        self._preview_files_box.set_margin_bottom(10)
        files_scroll.add(self._preview_files_box)
        self._preview_stack.add_named(files_scroll, "files")

        # Single muted metadata footer line at bottom of inspector.
        self._preview_meta_label = Gtk.Label()
        self._preview_meta_label.set_xalign(0.0)
        self._preview_meta_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._preview_meta_label.set_max_width_chars(1)
        self._preview_meta_label.get_style_context().add_class("xmint-preview-meta")
        outer.pack_end(self._preview_meta_label, False, False, 0)

        outer.show_all()
        return outer

    def _build_edit_page(self) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        subbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        subbar.get_style_context().add_class("xmint-subbar")
        page.pack_start(subbar, False, False, 0)

        back_btn = Gtk.Button()
        back_btn.set_relief(Gtk.ReliefStyle.NONE)
        back_btn.set_can_focus(False)
        back_btn.set_tooltip_text("Cancel edit (Esc)")
        back_btn.get_style_context().add_class("xmint-tool-btn")
        back_btn.set_image(
            make_symbolic_icon(("go-previous-symbolic",), pixel_size=16)
        )
        back_btn.connect("clicked", lambda _b: self._return_to_main())
        subbar.pack_start(back_btn, False, False, 0)

        title_lbl = Gtk.Label(label="Edit Clip")
        title_lbl.set_xalign(0.0)
        title_lbl.get_style_context().add_class("xmint-subbar-title")
        subbar.pack_start(title_lbl, True, True, 4)

        save_btn = Gtk.Button(label="Save")
        save_btn.get_style_context().add_class("suggested-action")
        save_btn.connect("clicked", lambda _b: self._save_edit())
        subbar.pack_end(save_btn, False, False, 0)

        cancel_btn = Gtk.Button(label="Cancel")
        cancel_btn.set_relief(Gtk.ReliefStyle.NONE)
        cancel_btn.connect("clicked", lambda _b: self._return_to_main())
        subbar.pack_end(cancel_btn, False, False, 4)

        # Optional alias input bar.
        alias_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        alias_row.set_margin_start(12)
        alias_row.set_margin_end(12)
        alias_row.set_margin_top(10)
        alias_row.set_margin_bottom(8)
        page.pack_start(alias_row, False, False, 0)

        alias_lbl = Gtk.Label(label="Alias")
        alias_lbl.get_style_context().add_class("xmint-section-label")
        alias_row.pack_start(alias_lbl, False, False, 0)

        self._edit_alias_entry = Gtk.Entry()
        self._edit_alias_entry.set_hexpand(True)
        self._edit_alias_entry.set_placeholder_text(
            "Optional short label for quick search"
        )
        alias_row.pack_start(self._edit_alias_entry, True, True, 0)

        hsep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        page.pack_start(hsep, False, False, 0)

        # Main text editor.
        edit_scroll = Gtk.ScrolledWindow()
        edit_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        edit_scroll.set_vexpand(True)
        edit_scroll.set_hexpand(True)
        page.pack_start(edit_scroll, True, True, 0)

        self._edit_text_view = Gtk.TextView()
        self._edit_text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._edit_text_view.set_left_margin(12)
        self._edit_text_view.set_right_margin(12)
        self._edit_text_view.set_top_margin(10)
        self._edit_text_view.set_bottom_margin(10)
        self._edit_text_view.get_style_context().add_class("xmint-edit-text")
        edit_scroll.add(self._edit_text_view)

        return page

    # ------------------------------------------------------------------
    # Public interface required by platform / app.py
    # ------------------------------------------------------------------

    def show_popup(
        self,
        cursor_geom: Optional[Tuple[int, int, int, int, int, int]] = None,
    ) -> None:
        """Position and show the popup window with focus on the search bar."""
        self._shown = True
        self._shown_at = time.monotonic()

        # Always start cleanly on the main view with fresh results.
        self._stack.set_visible_child_name("main")
        self._update_footer_hints("main")
        self._editing_clip = None

        self._cancel_search_timer()
        self._cancel_idle_topup()
        if self._search_entry.get_text():
            self._suppress_search_signal = True
            try:
                self._search_entry.set_text("")
            finally:
                self._suppress_search_signal = False
        self._search_placeholder.show()
        if self._active_filter != "all":
            self._active_filter = "all"
            self._update_filter_ui()

        self._apply_preview_visibility()
        self.refresh()
        self._position_window(cursor_geom)

        self.show()
        self.present_with_time(Gdk.CURRENT_TIME)
        self._search_entry.grab_focus()

    def hide_popup(self) -> None:
        """Hide the popup and close any open child popover."""
        self._shown = False
        self._cancel_search_timer()
        self._cancel_idle_topup()
        if self._filter_popover.get_visible():
            self._filter_popover.popdown()
        self.hide()

    def is_shown(self) -> bool:
        return self._shown and self.get_visible()

    def refresh(self, *, select_clip_id: Optional[int] = None) -> None:
        """Reload the visible clip list from storage based on current query/filter."""
        self._cancel_idle_topup()
        if select_clip_id is None:
            selected_clip = self._get_selected_clip()
            select_clip_id = selected_clip.id if selected_clip is not None else None

        self._listbox.hide()
        self._clear_list_rows()
        self._loaded_offset = 0
        self._has_more = True
        self._load_next_batch(
            batch_size=_INITIAL_BATCH_SIZE,
            select_clip_id=select_clip_id,
        )
        self._listbox.show()
        if self._has_more:
            self._schedule_idle_topup()

    def set_paused_state(self, paused: bool) -> None:
        self._paused = bool(paused)
        self._sync_status_pills()

    def set_stack_count(self, count: int) -> None:
        self._stack_count = max(0, int(count))
        self._sync_status_pills()
        self._refresh_row_stack_badges()

    def apply_config(self, config: Config) -> None:
        self._config = config
        self._show_preview = bool(config.show_preview)
        self._preview_btn.set_active(self._show_preview)
        self._apply_preview_visibility()
        self._update_window_size()

    # ------------------------------------------------------------------
    # Window sizing & positioning
    # ------------------------------------------------------------------

    def _target_size(self) -> Tuple[int, int]:
        height = max(320, int(self._config.popup_height))
        page = (
            self._stack.get_visible_child_name()
            if hasattr(self, "_stack")
            else "main"
        )
        if self._show_preview or page in ("transform", "edit"):
            width = max(580, int(self._config.popup_width))
        else:
            width = max(380, min(460, int(self._config.popup_width * 0.56)))
        return width, height

    def _update_window_size(self) -> None:
        width, height = self._target_size()
        geom = Gdk.Geometry()
        geom.min_width = width
        geom.max_width = width
        geom.min_height = height
        geom.max_height = height
        self.set_geometry_hints(
            None,
            geom,
            Gdk.WindowHints.MIN_SIZE | Gdk.WindowHints.MAX_SIZE,
        )
        self.set_size_request(width, height)
        self.resize(width, height)

    def _position_window(
        self,
        cursor_geom: Optional[Tuple[int, int, int, int, int, int]],
    ) -> None:
        width, height = self._target_size()
        self._update_window_size()

        if cursor_geom is not None and len(cursor_geom) == 6:
            cx, cy, mx, my, mw, mh = cursor_geom
        else:
            mx, my, mw, mh = self._fallback_monitor_workarea()
            cx, cy = mx + mw // 2, my + mh // 2

        margin = 12
        if self._config.position == "center":
            x = mx + (mw - width) // 2
            y = my + (mh - height) // 2
        else:
            x = cx - width // 4
            y = cy + 16
            if y + height + margin > my + mh:
                y = cy - height - 16

        min_x = mx + margin
        max_x = max(min_x, mx + mw - width - margin)
        min_y = my + margin
        max_y = max(min_y, my + mh - height - margin)

        x = max(min_x, min(max_x, x))
        y = max(min_y, min(max_y, y))
        self.move(int(x), int(y))

    @staticmethod
    def _fallback_monitor_workarea() -> Tuple[int, int, int, int]:
        display = Gdk.Display.get_default()
        if display is not None:
            monitor = display.get_primary_monitor()
            if monitor is None and display.get_n_monitors() > 0:
                monitor = display.get_monitor(0)
            if monitor is not None:
                wa = monitor.get_workarea()
                return (wa.x, wa.y, wa.width, wa.height)
        return (0, 0, 1280, 720)

    def _apply_preview_visibility(self) -> None:
        if self._show_preview:
            self._list_stack.set_hexpand(False)
            self._split_sep.show()
            self._preview_container.show()
        else:
            self._split_sep.hide()
            self._preview_container.hide()
            self._list_stack.set_hexpand(True)
        self._update_window_size()

    def _sync_status_pills(self) -> None:
        if self._paused:
            self._paused_pill.show()
        else:
            self._paused_pill.hide()

        if self._stack_count > 0:
            self._stack_pill.set_label(f"Stack: {self._stack_count}")
            self._stack_pill.show()
        else:
            self._stack_pill.hide()

    def _update_footer_hints(self, page_name: str) -> None:
        if page_name == "transform":
            self._footer_label.set_text(_HINT_TRANSFORM)
        elif page_name == "edit":
            self._footer_label.set_text(_HINT_EDIT)
        else:
            self._footer_label.set_text(_HINT_MAIN)

    # ------------------------------------------------------------------
    # Data loading & incremental pagination
    # ------------------------------------------------------------------

    def _query_batch(self, limit: int, offset: int) -> Tuple[List[ClipItem], int, bool]:
        """Fetch a page of clips respecting active filter and search query."""
        query = self._search_entry.get_text().strip()
        flt = self._active_filter

        if flt == "text_code":
            # Composite filter covering TEXT, CODE, HTML.
            allowed = {ContentType.TEXT, ContentType.CODE, ContentType.HTML}
            matched: List[ClipItem] = []
            raw_offset = offset
            has_more = False
            while len(matched) < limit:
                chunk = self._storage.search(
                    query,
                    content_type=None,
                    pinned_only=False,
                    limit=limit * 2,
                    offset=raw_offset,
                )
                if not chunk:
                    has_more = False
                    break
                for item in chunk:
                    raw_offset += 1
                    if item.content_type in allowed:
                        matched.append(item)
                        if len(matched) >= limit:
                            has_more = True
                            break
                if len(chunk) < limit * 2:
                    has_more = False
                    break
            return matched, raw_offset, has_more

        pinned_only = flt == "pinned"
        ctype_map = {
            "image": ContentType.IMAGE,
            "url": ContentType.URL,
            "files": ContentType.FILES,
            "color": ContentType.COLOR,
        }
        ctype = ctype_map.get(flt)
        items = self._storage.search(
            query,
            content_type=ctype,
            pinned_only=pinned_only,
            limit=limit,
            offset=offset,
        )
        return items, offset + len(items), len(items) >= limit

    def _clear_list_rows(self) -> None:
        self._listbox.unselect_all()
        for child in self._listbox.get_children():
            child.destroy()
        self._rows.clear()

    def _cancel_idle_topup(self) -> None:
        if self._idle_topup_id is not None:
            GLib.source_remove(self._idle_topup_id)
            self._idle_topup_id = None

    def _schedule_idle_topup(self) -> None:
        self._cancel_idle_topup()
        self._idle_topup_id = GLib.idle_add(self._on_idle_topup)

    def _on_idle_topup(self) -> bool:
        self._idle_topup_id = None
        if self._has_more and len(self._rows) < (_INITIAL_BATCH_SIZE + _IDLE_TOPUP_SIZE):
            self._load_next_batch(batch_size=_IDLE_TOPUP_SIZE)
        return False

    def _stack_position_map(self) -> Dict[int, int]:
        if self._paste_stack is None:
            return {}
        items = getattr(self._paste_stack, "items", None)
        if items is None:
            return {}
        return {cid: idx + 1 for idx, cid in enumerate(items)}

    def _load_next_batch(
        self,
        *,
        batch_size: int = _SCROLL_BATCH_SIZE,
        select_clip_id: Optional[int] = None,
    ) -> None:
        if self._loading_more or not self._has_more:
            return
        self._loading_more = True
        try:
            items, next_offset, has_more = self._query_batch(
                batch_size, self._loaded_offset
            )
            self._loaded_offset = next_offset
            self._has_more = has_more

            stack_map = self._stack_position_map()
            start_idx = len(self._rows)
            new_rows: List[ClipRow] = []

            for i, clip in enumerate(items):
                pos = start_idx + i + 1
                shortcut_idx = pos if pos <= 9 else None
                row = ClipRow(
                    clip,
                    shortcut_index=shortcut_idx,
                    stack_position=stack_map.get(clip.id),
                )
                self._rows.append(row)
                new_rows.append(row)
                self._listbox.add(row)

            for row in new_rows:
                row.show_all()

            if not self._rows:
                self._show_empty_state()
                self._update_preview(None)
                return

            self._list_stack.set_visible_child_name("list")

            if start_idx == 0:
                target_row: ClipRow = self._rows[0]
                if select_clip_id is not None:
                    for row in self._rows:
                        if row.clip_id == select_clip_id:
                            target_row = row
                            break
                self._listbox.select_row(target_row)
                self._scroll_row_into_view(target_row)
                self._update_preview(target_row.clip)
        finally:
            self._loading_more = False

    def _show_empty_state(self) -> None:
        query = self._search_entry.get_text().strip()
        if query or self._active_filter != "all":
            self._empty_icon.set_from_icon_name(
                resolve_icon_name(("edit-find-symbolic",)), Gtk.IconSize.MENU
            )
            self._empty_icon.set_pixel_size(36)
            self._empty_title.set_text("No matching clips")
            self._empty_subtitle.set_text(
                "Try a different search query or switch filters."
            )
        else:
            self._empty_icon.set_from_icon_name(
                resolve_icon_name(("xsi-edit-paste-symbolic", "edit-paste-symbolic")),
                Gtk.IconSize.MENU,
            )
            self._empty_icon.set_pixel_size(36)
            self._empty_title.set_text("Clipboard history is empty")
            self._empty_subtitle.set_text(
                "Copied text, links, colors, images, and files appear here."
            )
        self._list_stack.set_visible_child_name("empty")

    def _on_list_scroll(self, vadj: Gtk.Adjustment) -> None:
        if not self._has_more or self._loading_more:
            return
        remaining = vadj.get_upper() - (vadj.get_value() + vadj.get_page_size())
        if remaining < 120.0:
            self._load_next_batch()

    def _refresh_row_indices(self) -> None:
        for idx, row in enumerate(self._rows):
            row.set_shortcut_index(idx + 1 if idx < 9 else None)

    def _refresh_row_stack_badges(self) -> None:
        stack_map = self._stack_position_map()
        for row in self._rows:
            row.set_stack_position(stack_map.get(row.clip_id))

    # ------------------------------------------------------------------
    # Inspector Preview rendering
    # ------------------------------------------------------------------

    def _update_preview(self, clip: Optional[ClipItem]) -> None:
        if clip is None:
            self._preview_stack.set_visible_child_name("empty")
            self._preview_meta_label.set_text("")
            return

        ctype = clip.content_type
        if ctype == ContentType.IMAGE:
            self._render_image_preview(clip)
        elif ctype == ContentType.COLOR:
            self._render_color_preview(clip)
        elif ctype == ContentType.FILES:
            self._render_files_preview(clip)
        else:
            self._render_text_preview(clip)

    def _render_text_preview(self, clip: ClipItem) -> None:
        text = clip.text or ""
        display_text = (
            text
            if len(text) <= 32000
            else text[:32000] + "\n\n\u2026 (preview truncated)"
        )
        self._preview_text_view.get_buffer().set_text(display_text)

        ctx = self._preview_text_view.get_style_context()
        if clip.content_type in (ContentType.CODE, ContentType.HTML):
            ctx.add_class("xmint-mono")
        else:
            ctx.remove_class("xmint-mono")

        self._preview_stack.set_visible_child_name("text")

        lines = text.count("\n") + (1 if text else 0)
        parts = [
            CONTENT_TYPE_LABELS.get(clip.content_type, "Text"),
            f"{lines} {'line' if lines == 1 else 'lines'}",
            f"{len(text)} chars",
        ]
        if clip.source_app:
            parts.append(clip.source_app)
        parts.append(format_relative_time(clip.updated_at))
        self._preview_meta_label.set_text(" \u00b7 ".join(parts))

    def _render_image_preview(self, clip: ClipItem) -> None:
        pb = load_thumbnail_pixbuf(clip.image_path, 340, 270)
        if pb is not None:
            self._preview_image.set_from_pixbuf(pb)
            self._preview_image_frame.show()
            self._preview_image_missing.hide()
        else:
            self._preview_image.clear()
            self._preview_image_frame.hide()
            self._preview_image_missing.show()

        self._preview_stack.set_visible_child_name("image")

        parts = ["PNG"]
        if clip.image_width > 0 and clip.image_height > 0:
            parts.append(f"{clip.image_width}\u00d7{clip.image_height}")
        if clip.byte_size > 0:
            parts.append(format_bytes(clip.byte_size))
        if clip.source_app:
            parts.append(clip.source_app)
        parts.append(format_relative_time(clip.updated_at))
        self._preview_meta_label.set_text(" \u00b7 ".join(parts))

    def _render_color_preview(self, clip: ClipItem) -> None:
        parsed = parse_color(clip.text)
        if not parsed:
            self._render_text_preview(clip)
            return

        rgba = parsed.get("rgba", (0.5, 0.5, 0.5, 1.0))
        self._preview_color_swatch.set_rgba(rgba)

        for child in self._color_rows_box.get_children():
            self._color_rows_box.remove(child)

        formats = [
            ("HEX", parsed.get("hex", "")),
            ("RGB", parsed.get("rgb", "")),
            ("HSL", parsed.get("hsl", "")),
        ]
        for key, value in formats:
            if not value:
                continue
            btn = Gtk.Button()
            btn.set_can_focus(False)
            btn.set_tooltip_text(f"Paste {value}")
            btn.get_style_context().add_class("xmint-color-row")

            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            key_lbl = Gtk.Label(label=key)
            key_lbl.set_xalign(0.0)
            key_lbl.get_style_context().add_class("xmint-color-key")
            row.pack_start(key_lbl, False, False, 0)

            val_lbl = Gtk.Label(label=value)
            val_lbl.set_xalign(0.0)
            val_lbl.set_hexpand(True)
            val_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            val_lbl.get_style_context().add_class("xmint-color-val")
            row.pack_start(val_lbl, True, True, 0)

            copy_ico = make_symbolic_icon(("edit-copy-symbolic",), pixel_size=14)
            row.pack_end(copy_ico, False, False, 0)

            btn.add(row)
            btn.connect("clicked", self._on_color_format_clicked, value)
            self._color_rows_box.pack_start(btn, False, False, 0)

        self._color_rows_box.show_all()
        self._preview_stack.set_visible_child_name("color")

        parts = ["Color", parsed.get("hex", clip.text.strip())]
        if clip.source_app:
            parts.append(clip.source_app)
        parts.append(format_relative_time(clip.updated_at))
        self._preview_meta_label.set_text(" \u00b7 ".join(parts))

    def _render_files_preview(self, clip: ClipItem) -> None:
        for child in self._preview_files_box.get_children():
            self._preview_files_box.remove(child)

        uris = clip.uris or ([line for line in clip.text.splitlines() if line.strip()])
        display_uris = uris[:40]
        for uri in display_uris:
            local_path = uri_to_local_path(uri)
            clean_path = local_path.rstrip(os.sep) or local_path
            name = os.path.basename(clean_path) or clean_path
            parent = os.path.dirname(clean_path)
            home = os.path.expanduser("~")
            if parent.startswith(home):
                parent = "~" + parent[len(home) :]
            exists = os.path.exists(local_path)

            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.get_style_context().add_class("xmint-file-row")

            ico = make_mime_icon_for_path(local_path, pixel_size=16)
            ico.set_valign(Gtk.Align.CENTER)
            row.pack_start(ico, False, False, 0)

            vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            vbox.set_hexpand(True)
            name_lbl = Gtk.Label(label=name)
            name_lbl.set_xalign(0.0)
            name_lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            name_lbl.get_style_context().add_class("xmint-file-name")
            vbox.pack_start(name_lbl, False, False, 0)

            if parent:
                dir_lbl = Gtk.Label(label=parent)
                dir_lbl.set_xalign(0.0)
                dir_lbl.set_ellipsize(Pango.EllipsizeMode.START)
                dir_lbl.get_style_context().add_class("xmint-file-dir")
                vbox.pack_start(dir_lbl, False, False, 0)
            row.pack_start(vbox, True, True, 0)

            if not exists:
                miss_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
                miss_box.set_valign(Gtk.Align.CENTER)
                miss_box.pack_start(
                    make_symbolic_icon(("dialog-warning-symbolic",), pixel_size=12),
                    False,
                    False,
                    0,
                )
                miss_lbl = Gtk.Label(label="Missing")
                miss_lbl.get_style_context().add_class("xmint-file-missing")
                miss_box.pack_start(miss_lbl, False, False, 0)
                row.pack_end(miss_box, False, False, 0)

            self._preview_files_box.pack_start(row, False, False, 0)

        if len(uris) > len(display_uris):
            more_lbl = Gtk.Label(
                label=f"\u2026 and {len(uris) - len(display_uris)} more files"
            )
            more_lbl.set_xalign(0.0)
            more_lbl.set_margin_start(8)
            more_lbl.get_style_context().add_class("xmint-row-meta")
            self._preview_files_box.pack_start(more_lbl, False, False, 4)

        self._preview_files_box.show_all()
        self._preview_stack.set_visible_child_name("files")

        count = len(uris)
        parts = [f"{count} {'file' if count == 1 else 'files'}"]
        if clip.source_app:
            parts.append(clip.source_app)
        parts.append(format_relative_time(clip.updated_at))
        self._preview_meta_label.set_text(" \u00b7 ".join(parts))

    # ------------------------------------------------------------------
    # Actions & selection helpers
    # ------------------------------------------------------------------

    def _get_selected_row(self) -> Optional[ClipRow]:
        row = self._listbox.get_selected_row()
        return row if isinstance(row, ClipRow) else None

    def _get_selected_clip(self) -> Optional[ClipItem]:
        row = self._get_selected_row()
        return row.clip if row is not None else None

    def _move_selection(self, delta: int) -> None:
        if not self._rows:
            return
        selected = self._get_selected_row()
        if selected is None:
            idx = 0
        else:
            try:
                idx = self._rows.index(selected)
            except ValueError:
                idx = 0
            idx = max(0, min(len(self._rows) - 1, idx + delta))
        target = self._rows[idx]
        self._listbox.select_row(target)
        self._scroll_row_into_view(target)

        # Trigger early incremental load when approaching the end via keyboard.
        if idx >= len(self._rows) - 10 and self._has_more:
            self._load_next_batch()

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

    def _paste_clip(self, clip: ClipItem, *, plain_only: bool = False) -> None:
        self.hide_popup()
        if self._on_paste is not None:
            self._on_paste(clip, plain_only)

    def _copy_clip(self, clip: ClipItem, *, plain_only: bool = False) -> None:
        self.hide_popup()
        if self._on_copy is not None:
            self._on_copy(clip, plain_only)

    def _toggle_pin_selected(self) -> None:
        row = self._get_selected_row()
        if row is None:
            return
        new_pinned = self._storage.toggle_pin(row.clip_id)
        row.set_pinned(new_pinned)
        if self._active_filter == "pinned" and not new_pinned:
            self._remove_row_from_view(row)

    def _delete_selected(self) -> None:
        row = self._get_selected_row()
        if row is None:
            return
        self._storage.delete(row.clip_id)
        if self._paste_stack is not None and self._paste_stack.contains(row.clip_id):
            self._paste_stack.toggle(row.clip_id)
            self._stack_count = int(getattr(self._paste_stack, "size", 0) or 0)
            self._sync_status_pills()
        self._remove_row_from_view(row)

    def _remove_row_from_view(self, row: ClipRow) -> None:
        try:
            idx = self._rows.index(row)
        except ValueError:
            self.refresh()
            return

        self._rows.pop(idx)
        self._listbox.remove(row)
        self._loaded_offset = max(0, self._loaded_offset - 1)
        self._refresh_row_indices()
        self._refresh_row_stack_badges()

        if not self._rows:
            self._show_empty_state()
            self._update_preview(None)
            return

        next_idx = min(idx, len(self._rows) - 1)
        target = self._rows[next_idx]
        self._listbox.select_row(target)
        self._scroll_row_into_view(target)
        self._update_preview(target.clip)

    def _toggle_stack_selected(self) -> None:
        row = self._get_selected_row()
        if row is None or self._paste_stack is None:
            return
        self._paste_stack.toggle(row.clip_id)
        self._stack_count = int(getattr(self._paste_stack, "size", 0) or 0)
        self._sync_status_pills()
        self._refresh_row_stack_badges()

    def _open_transform_for_selected(self) -> None:
        clip = self._get_selected_clip()
        if clip is None or clip.content_type not in _TEXT_EDITABLE_TYPES:
            return
        if not clip.text:
            return
        self._transform_view.set_source_text(clip.text)
        self._stack.set_visible_child_name("transform")
        self._update_footer_hints("transform")
        self._update_window_size()

    def _open_edit_for_selected(self) -> None:
        clip = self._get_selected_clip()
        if clip is None or clip.content_type not in _TEXT_EDITABLE_TYPES:
            return
        self._editing_clip = clip
        self._edit_alias_entry.set_text(clip.alias or "")
        self._edit_text_view.get_buffer().set_text(clip.text or "")

        ctx = self._edit_text_view.get_style_context()
        if clip.content_type in (ContentType.CODE, ContentType.HTML):
            ctx.add_class("xmint-mono")
        else:
            ctx.remove_class("xmint-mono")

        self._stack.set_visible_child_name("edit")
        self._update_footer_hints("edit")
        self._update_window_size()
        self._edit_text_view.grab_focus()

    def _save_edit(self) -> None:
        clip = self._editing_clip
        if clip is None:
            self._return_to_main()
            return

        buf = self._edit_text_view.get_buffer()
        start, end = buf.get_bounds()
        new_text = buf.get_text(start, end, True)
        new_alias = self._edit_alias_entry.get_text().strip()

        if new_text != clip.text and new_text.strip():
            self._storage.update_text(clip.id, new_text)
        if new_alias != (clip.alias or ""):
            self._storage.set_alias(clip.id, new_alias)

        target_id = clip.id
        self._editing_clip = None
        self._return_to_main()
        self.refresh(select_clip_id=target_id)

    def _return_to_main(self) -> None:
        self._editing_clip = None
        self._stack.set_visible_child_name("main")
        self._update_footer_hints("main")
        self._update_window_size()
        self._search_entry.grab_focus()

    def _on_transform_apply(self, transformed_text: str) -> None:
        self._stack.set_visible_child_name("main")
        self._update_footer_hints("main")
        self.hide_popup()
        if self._on_paste_text is not None:
            self._on_paste_text(transformed_text)

    def _on_color_format_clicked(self, _btn: Gtk.Button, value: str) -> None:
        self.hide_popup()
        if self._on_paste_text is not None:
            self._on_paste_text(value)

    def _toggle_preview_pane(self) -> None:
        self._show_preview = not self._show_preview
        self._preview_btn.set_active(self._show_preview)

    def _set_filter(self, key: str) -> None:
        if key == self._active_filter:
            return
        self._active_filter = key
        self._update_filter_ui()
        self.refresh()

    def _cycle_quick_filter(self) -> None:
        try:
            idx = _TAB_CYCLE_FILTERS.index(self._active_filter)
            next_key = _TAB_CYCLE_FILTERS[(idx + 1) % len(_TAB_CYCLE_FILTERS)]
        except ValueError:
            next_key = _TAB_CYCLE_FILTERS[0]
        self._set_filter(next_key)

    def _update_filter_ui(self) -> None:
        labels = dict(_FILTERS)
        btn_ctx = self._filter_btn.get_style_context()
        if self._active_filter == "all":
            self._filter_label.hide()
            btn_ctx.remove_class("xmint-filter-active")
        else:
            self._filter_label.set_text(labels.get(self._active_filter, ""))
            self._filter_label.show()
            btn_ctx.add_class("xmint-filter-active")

        for key, btn in self._filter_item_buttons.items():
            ctx = btn.get_style_context()
            check = self._filter_item_checks[key]
            if key == self._active_filter:
                ctx.add_class("xmint-popover-selected")
                check.show()
            else:
                ctx.remove_class("xmint-popover-selected")
                check.hide()

    # ------------------------------------------------------------------
    # Signal handlers
    # ------------------------------------------------------------------

    def _cancel_search_timer(self) -> None:
        if self._search_timer_id is not None:
            GLib.source_remove(self._search_timer_id)
            self._search_timer_id = None

    def _on_search_changed(self, _entry: Gtk.SearchEntry) -> None:
        self._search_placeholder.set_visible(not bool(self._search_entry.get_text()))
        if self._suppress_search_signal:
            return
        self._cancel_search_timer()
        self._search_timer_id = GLib.timeout_add(
            _SEARCH_DEBOUNCE_MS, self._on_search_debounced
        )

    def _on_search_debounced(self) -> bool:
        self._search_timer_id = None
        self.refresh()
        return False

    def _on_filter_selected(self, _btn: Gtk.Button, key: str) -> None:
        self._filter_popover.popdown()
        self._set_filter(key)
        self._search_entry.grab_focus()

    def _on_preview_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._show_preview = btn.get_active()
        self._apply_preview_visibility()

    def _on_prefs_clicked(self, _btn: Gtk.Button) -> None:
        self.hide_popup()
        if self._on_open_prefs is not None:
            self._on_open_prefs()

    def _on_paused_pill_clicked(self, _btn: Gtk.Button) -> None:
        if self._on_toggle_pause is not None:
            self._on_toggle_pause()

    def _on_stack_pill_clicked(self, _btn: Gtk.Button) -> None:
        if self._paste_stack is not None:
            self._paste_stack.clear()
            self.set_stack_count(0)

    def _on_row_selected(
        self, _listbox: Gtk.ListBox, row: Optional[Gtk.ListBoxRow]
    ) -> None:
        if isinstance(row, ClipRow):
            self._update_preview(row.clip)
        else:
            self._update_preview(None)

    def _on_row_activated(
        self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow
    ) -> None:
        if isinstance(row, ClipRow):
            self._paste_clip(row.clip, plain_only=False)

    def _on_listbox_button_press(
        self, _listbox: Gtk.ListBox, event: Gdk.EventButton
    ) -> bool:
        if event.button != 3:
            return False

        row = self._listbox.get_row_at_y(int(event.y))
        if not isinstance(row, ClipRow):
            return False

        self._listbox.select_row(row)
        self._show_context_menu(row, event)
        return True

    def _show_context_menu(self, row: ClipRow, event: Gdk.EventButton) -> None:
        clip = row.clip
        is_text = clip.content_type in _TEXT_EDITABLE_TYPES
        in_stack = bool(
            self._paste_stack is not None and self._paste_stack.contains(clip.id)
        )

        menu = Gtk.Menu()
        self._context_menu_open = True
        menu.connect("deactivate", self._on_context_menu_closed)

        paste_item = Gtk.MenuItem(label="Paste")
        paste_item.connect("activate", lambda _i: self._paste_clip(clip, plain_only=False))
        menu.append(paste_item)

        if is_text:
            plain_item = Gtk.MenuItem(label="Paste as Plain Text")
            plain_item.connect(
                "activate", lambda _i: self._paste_clip(clip, plain_only=True)
            )
            menu.append(plain_item)

        copy_item = Gtk.MenuItem(label="Copy Only")
        copy_item.connect("activate", lambda _i: self._copy_clip(clip, plain_only=False))
        menu.append(copy_item)

        menu.append(Gtk.SeparatorMenuItem())

        pin_item = Gtk.MenuItem(label="Unpin" if clip.pinned else "Pin")
        pin_item.connect("activate", lambda _i: self._toggle_pin_selected())
        menu.append(pin_item)

        if is_text and clip.text:
            transform_item = Gtk.MenuItem(label="Transform\u2026")
            transform_item.connect(
                "activate", lambda _i: self._open_transform_for_selected()
            )
            menu.append(transform_item)

        if is_text:
            edit_item = Gtk.MenuItem(label="Edit\u2026")
            edit_item.connect("activate", lambda _i: self._open_edit_for_selected())
            menu.append(edit_item)

        if self._paste_stack is not None:
            stack_label = (
                "Remove from Paste Stack" if in_stack else "Add to Paste Stack"
            )
            stack_item = Gtk.MenuItem(label=stack_label)
            stack_item.connect("activate", lambda _i: self._toggle_stack_selected())
            menu.append(stack_item)

        menu.append(Gtk.SeparatorMenuItem())

        del_item = Gtk.MenuItem(label="Delete")
        del_item.connect("activate", lambda _i: self._delete_selected())
        menu.append(del_item)

        menu.show_all()
        menu.popup_at_pointer(event)

    def _on_context_menu_closed(self, _menu: Gtk.Menu) -> None:
        self._context_menu_open = False

    def _on_focus_out(self, _widget: Gtk.Widget, _event: Gdk.EventFocus) -> bool:
        if not self._shown:
            return False
        if self._context_menu_open or self._filter_popover.get_visible():
            return False
        if (time.monotonic() - self._shown_at) < _FOCUS_OUT_GRACE_SEC:
            return False
        self.hide_popup()
        return False

    def _on_delete_event(self, _widget: Gtk.Widget, _event: Gdk.Event) -> bool:
        self.hide_popup()
        return True

    # ------------------------------------------------------------------
    # Keyboard ergonomics
    # ------------------------------------------------------------------

    def _on_key_press(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        page = self._stack.get_visible_child_name()

        if page == "transform":
            return self._transform_view.handle_key_press(event)

        if page == "edit":
            return self._handle_edit_key_press(event)

        return self._handle_main_key_press(event)

    def _handle_edit_key_press(self, event: Gdk.EventKey) -> bool:
        keyval = event.keyval
        state = event.state & Gtk.accelerator_get_default_mod_mask()
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)

        if keyval == Gdk.KEY_Escape:
            self._return_to_main()
            return True

        if ctrl and keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._save_edit()
            return True

        return False

    def _handle_main_key_press(self, event: Gdk.EventKey) -> bool:
        keyval = event.keyval
        state = event.state & Gtk.accelerator_get_default_mod_mask()
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        alt = bool(state & Gdk.ModifierType.MOD1_MASK)

        # Escape: clear search text if non-empty, else dismiss popup.
        if keyval == Gdk.KEY_Escape:
            if self._search_entry.get_text():
                self._search_entry.set_text("")
                self._search_entry.grab_focus()
            else:
                self.hide_popup()
            return True

        # Alt+1 .. Alt+9 instant paste.
        if alt and not ctrl:
            digit = self._keyval_to_digit(keyval)
            if digit is not None and 1 <= digit <= len(self._rows):
                self._paste_clip(self._rows[digit - 1].clip, plain_only=shift)
                return True

        # Navigation (works seamlessly while cursor remains in SearchEntry).
        if keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down) or (
            ctrl and keyval in (Gdk.KEY_j, Gdk.KEY_J, Gdk.KEY_n, Gdk.KEY_N)
        ):
            self._move_selection(1)
            return True

        if keyval in (Gdk.KEY_Up, Gdk.KEY_KP_Up) or (
            ctrl and keyval in (Gdk.KEY_k, Gdk.KEY_K)
        ):
            self._move_selection(-1)
            return True

        # Paste / Paste as Plain Text.
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            clip = self._get_selected_clip()
            if clip is not None:
                self._paste_clip(clip, plain_only=shift)
            return True

        # Tab: cycle quick filter (All -> Pinned -> Images -> All).
        if keyval in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab) and not ctrl and not alt:
            self._cycle_quick_filter()
            return True

        # Ctrl shortcuts.
        if ctrl and not alt:
            if keyval in (Gdk.KEY_p, Gdk.KEY_P):
                self._toggle_pin_selected()
                return True

            if keyval in (Gdk.KEY_t, Gdk.KEY_T):
                self._open_transform_for_selected()
                return True

            if keyval in (Gdk.KEY_e, Gdk.KEY_E):
                self._open_edit_for_selected()
                return True

            if keyval in (Gdk.KEY_s, Gdk.KEY_S):
                self._toggle_stack_selected()
                return True

            if keyval == Gdk.KEY_space:
                self._toggle_preview_pane()
                return True

            if keyval in (Gdk.KEY_c, Gdk.KEY_C):
                # Allow native copy if user has selected text in search or preview.
                if self._has_active_text_selection():
                    return False
                clip = self._get_selected_clip()
                if clip is not None:
                    self._copy_clip(clip, plain_only=shift)
                return True

            if keyval in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete, Gdk.KEY_BackSpace):
                self._delete_selected()
                return True

        # Plain Delete deletes selected clip when search is empty or focus is not in search.
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete) and not ctrl and not alt:
            if (
                not self._search_entry.is_focus()
                or not self._search_entry.get_text()
            ):
                self._delete_selected()
                return True

        return False

    def _has_active_text_selection(self) -> bool:
        if self._search_entry.is_focus():
            bounds = self._search_entry.get_selection_bounds()
            return bool(bounds)
        if self._preview_text_view.is_focus():
            return bool(self._preview_text_view.get_buffer().get_has_selection())
        return False

    @staticmethod
    def _keyval_to_digit(keyval: int) -> Optional[int]:
        if Gdk.KEY_1 <= keyval <= Gdk.KEY_9:
            return keyval - Gdk.KEY_0
        if Gdk.KEY_KP_1 <= keyval <= Gdk.KEY_KP_9:
            return keyval - Gdk.KEY_KP_0
        return None
