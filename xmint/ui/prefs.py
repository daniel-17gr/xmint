"""Native GTK3 Preferences dialog for xmint."""

from __future__ import annotations

from dataclasses import replace
from typing import Callable, List, Optional

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk

from xmint.config import Config
from xmint.ui import load_css, make_symbolic_icon, resolve_icon_name

_MODIFIER_KEYVALS = {
    Gdk.KEY_Shift_L,
    Gdk.KEY_Shift_R,
    Gdk.KEY_Control_L,
    Gdk.KEY_Control_R,
    Gdk.KEY_Alt_L,
    Gdk.KEY_Alt_R,
    Gdk.KEY_Meta_L,
    Gdk.KEY_Meta_R,
    Gdk.KEY_Super_L,
    Gdk.KEY_Super_R,
    Gdk.KEY_Hyper_L,
    Gdk.KEY_Hyper_R,
    Gdk.KEY_Caps_Lock,
    Gdk.KEY_Num_Lock,
    Gdk.KEY_ISO_Level3_Shift,
}


class PrefsDialog(Gtk.Dialog):
    """Compact native GTK3 preferences dialog with General, History, and Privacy tabs."""

    def __init__(
        self,
        parent: Optional[Gtk.Window],
        config: Config,
        on_save: Optional[Callable[[Config], None]] = None,
        on_clear_unpinned: Optional[Callable[[], int]] = None,
    ) -> None:
        super().__init__(
            title="xmint Preferences",
            transient_for=parent,
            modal=parent is not None,
        )
        load_css()

        self._config = config
        self._on_save = on_save
        self._on_clear_unpinned = on_clear_unpinned
        self._recording_hotkey: bool = False
        self._excluded_apps: List[str] = list(config.excluded_apps)

        self.set_icon_name(
            resolve_icon_name(("xsi-edit-paste-symbolic", "edit-paste-symbolic"))
        )
        self.set_default_size(460, 360)
        self.set_resizable(False)
        self.set_border_width(8)

        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        save_btn = self.add_button("Save", Gtk.ResponseType.OK)
        save_btn.get_style_context().add_class("suggested-action")
        self.set_default_response(Gtk.ResponseType.OK)

        self.connect("key-press-event", self._on_dialog_key_press)
        self.connect("response", self._on_response)

        self._build_ui()
        self.show_all()

    def _build_ui(self) -> None:
        content = self.get_content_area()
        content.set_spacing(10)

        notebook = Gtk.Notebook()
        notebook.set_margin_bottom(6)
        content.pack_start(notebook, True, True, 0)

        notebook.append_page(
            self._build_general_tab(),
            Gtk.Label(label="General"),
        )
        notebook.append_page(
            self._build_history_tab(),
            Gtk.Label(label="History"),
        )
        notebook.append_page(
            self._build_privacy_tab(),
            Gtk.Label(label="Privacy"),
        )

    @staticmethod
    def _make_grid() -> Gtk.Grid:
        grid = Gtk.Grid()
        grid.set_row_spacing(12)
        grid.set_column_spacing(16)
        grid.set_margin_top(14)
        grid.set_margin_bottom(14)
        grid.set_margin_start(14)
        grid.set_margin_end(14)
        return grid

    @staticmethod
    def _make_row_label(text: str) -> Gtk.Label:
        lbl = Gtk.Label(label=text)
        lbl.set_xalign(0.0)
        lbl.set_hexpand(True)
        return lbl

    # ------------------------------------------------------------------
    # General tab
    # ------------------------------------------------------------------

    def _build_general_tab(self) -> Gtk.Widget:
        grid = self._make_grid()
        row = 0

        # Global hotkey with live shortcut recorder.
        grid.attach(self._make_row_label("Global shortcut"), 0, row, 1, 1)

        hotkey_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._hotkey_entry = Gtk.Entry()
        self._hotkey_entry.set_text(self._config.hotkey)
        self._hotkey_entry.set_width_chars(14)
        self._hotkey_entry.set_placeholder_text("<Super>v")
        hotkey_box.pack_start(self._hotkey_entry, True, True, 0)

        self._record_btn = Gtk.ToggleButton(label="Record")
        self._record_btn.set_tooltip_text("Click and press a key combination")
        self._record_btn.connect("toggled", self._on_record_toggled)
        hotkey_box.pack_start(self._record_btn, False, False, 0)

        grid.attach(hotkey_box, 1, row, 1, 1)
        row += 1

        # Auto-paste toggle.
        grid.attach(self._make_row_label("Auto-paste on selection"), 0, row, 1, 1)
        self._auto_paste_switch = Gtk.Switch()
        self._auto_paste_switch.set_active(bool(self._config.auto_paste))
        self._auto_paste_switch.set_halign(Gtk.Align.END)
        self._auto_paste_switch.set_valign(Gtk.Align.CENTER)
        grid.attach(self._auto_paste_switch, 1, row, 1, 1)
        row += 1

        # Popup position combo.
        grid.attach(self._make_row_label("Popup position"), 0, row, 1, 1)
        self._position_combo = Gtk.ComboBoxText()
        self._position_combo.append("cursor", "Near cursor")
        self._position_combo.append("center", "Screen center")
        active_pos = (
            self._config.position
            if self._config.position in ("cursor", "center")
            else "cursor"
        )
        self._position_combo.set_active_id(active_pos)
        self._position_combo.set_halign(Gtk.Align.FILL)
        grid.attach(self._position_combo, 1, row, 1, 1)
        row += 1

        # Show preview pane toggle.
        grid.attach(self._make_row_label("Show preview pane"), 0, row, 1, 1)
        self._preview_switch = Gtk.Switch()
        self._preview_switch.set_active(bool(self._config.show_preview))
        self._preview_switch.set_halign(Gtk.Align.END)
        self._preview_switch.set_valign(Gtk.Align.CENTER)
        grid.attach(self._preview_switch, 1, row, 1, 1)
        row += 1

        # Autostart toggle.
        grid.attach(self._make_row_label("Start automatically on login"), 0, row, 1, 1)
        self._autostart_switch = Gtk.Switch()
        self._autostart_switch.set_active(bool(self._config.autostart))
        self._autostart_switch.set_halign(Gtk.Align.END)
        self._autostart_switch.set_valign(Gtk.Align.CENTER)
        grid.attach(self._autostart_switch, 1, row, 1, 1)

        return grid

    # ------------------------------------------------------------------
    # History tab
    # ------------------------------------------------------------------

    def _build_history_tab(self) -> Gtk.Widget:
        grid = self._make_grid()
        row = 0

        # Max history items (50 - 5000).
        grid.attach(self._make_row_label("Maximum history items"), 0, row, 1, 1)
        adj_hist = Gtk.Adjustment(
            value=max(50, min(5000, int(self._config.max_history))),
            lower=50,
            upper=5000,
            step_increment=50,
            page_increment=200,
            page_size=0,
        )
        self._max_history_spin = Gtk.SpinButton(adjustment=adj_hist, digits=0)
        self._max_history_spin.set_numeric(True)
        self._max_history_spin.set_halign(Gtk.Align.END)
        grid.attach(self._max_history_spin, 1, row, 1, 1)
        row += 1

        # Max image size MB (1 - 50).
        grid.attach(self._make_row_label("Maximum image size (MB)"), 0, row, 1, 1)
        adj_img = Gtk.Adjustment(
            value=max(1, min(50, int(self._config.max_image_mb))),
            lower=1,
            upper=50,
            step_increment=1,
            page_increment=5,
            page_size=0,
        )
        self._max_image_spin = Gtk.SpinButton(adjustment=adj_img, digits=0)
        self._max_image_spin.set_numeric(True)
        self._max_image_spin.set_halign(Gtk.Align.END)
        grid.attach(self._max_image_spin, 1, row, 1, 1)
        row += 1

        # Deduplicate toggle.
        grid.attach(self._make_row_label("Deduplicate repeated copies"), 0, row, 1, 1)
        self._dedup_switch = Gtk.Switch()
        self._dedup_switch.set_active(bool(self._config.deduplicate))
        self._dedup_switch.set_halign(Gtk.Align.END)
        self._dedup_switch.set_valign(Gtk.Align.CENTER)
        grid.attach(self._dedup_switch, 1, row, 1, 1)
        row += 1

        # Separator.
        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        sep.set_margin_top(6)
        sep.set_margin_bottom(2)
        grid.attach(sep, 0, row, 2, 1)
        row += 1

        # Clear unpinned history destructive action + inline status feedback.
        clear_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        clear_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)

        clear_btn = Gtk.Button(label="Clear Unpinned History")
        clear_btn.get_style_context().add_class("destructive-action")
        clear_btn.connect("clicked", self._on_clear_clicked)
        clear_row.pack_start(clear_btn, False, False, 0)

        self._clear_status_label = Gtk.Label(label="")
        self._clear_status_label.set_xalign(0.0)
        self._clear_status_label.get_style_context().add_class("xmint-prefs-status")
        clear_row.pack_start(self._clear_status_label, True, True, 0)

        clear_box.pack_start(clear_row, False, False, 0)

        hint = Gtk.Label(label="Pinned clips are always preserved.")
        hint.set_xalign(0.0)
        hint.get_style_context().add_class("xmint-prefs-hint")
        clear_box.pack_start(hint, False, False, 0)

        grid.attach(clear_box, 0, row, 2, 1)
        return grid

    # ------------------------------------------------------------------
    # Privacy tab
    # ------------------------------------------------------------------

    def _build_privacy_tab(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_margin_top(14)
        outer.set_margin_bottom(12)
        outer.set_margin_start(14)
        outer.set_margin_end(14)

        # Ignore password managers toggle row.
        pm_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        pm_lbl = self._make_row_label("Ignore password managers")
        pm_row.pack_start(pm_lbl, True, True, 0)

        self._ignore_pm_switch = Gtk.Switch()
        self._ignore_pm_switch.set_active(bool(self._config.ignore_password_managers))
        self._ignore_pm_switch.set_valign(Gtk.Align.CENTER)
        pm_row.pack_end(self._ignore_pm_switch, False, False, 0)
        outer.pack_start(pm_row, False, False, 0)

        # Excluded applications label.
        excl_hdr = Gtk.Label(label="Excluded applications (WM_CLASS)")
        excl_hdr.set_xalign(0.0)
        excl_hdr.set_margin_top(4)
        outer.pack_start(excl_hdr, False, False, 0)

        # Scrollable list of excluded apps.
        frame = Gtk.Frame()
        frame.set_shadow_type(Gtk.ShadowType.IN)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_size_request(-1, 130)

        self._excluded_listbox = Gtk.ListBox()
        self._excluded_listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        scroll.add(self._excluded_listbox)
        frame.add(scroll)
        outer.pack_start(frame, True, True, 0)

        self._populate_excluded_list()

        # Add / Remove controls row.
        ctrl_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        self._add_app_entry = Gtk.Entry()
        self._add_app_entry.set_hexpand(True)
        self._add_app_entry.set_activates_default(False)
        self._add_app_entry.set_placeholder_text("Application WM_CLASS (e.g. keepassxc)")
        self._add_app_entry.connect("activate", self._on_add_excluded_app)
        ctrl_row.pack_start(self._add_app_entry, True, True, 0)

        add_btn = Gtk.Button()
        add_btn.set_tooltip_text("Add excluded application")
        add_btn.set_image(make_symbolic_icon(("list-add-symbolic",), pixel_size=16))
        add_btn.connect("clicked", self._on_add_excluded_app)
        ctrl_row.pack_start(add_btn, False, False, 0)

        remove_btn = Gtk.Button()
        remove_btn.set_tooltip_text("Remove selected application")
        remove_btn.set_image(
            make_symbolic_icon(("list-remove-symbolic",), pixel_size=16)
        )
        remove_btn.connect("clicked", self._on_remove_excluded_app)
        ctrl_row.pack_start(remove_btn, False, False, 0)

        outer.pack_start(ctrl_row, False, False, 0)
        return outer

    def _populate_excluded_list(self) -> None:
        for child in self._excluded_listbox.get_children():
            self._excluded_listbox.remove(child)

        for app in self._excluded_apps:
            row = Gtk.ListBoxRow()
            row.app_name = app  # type: ignore[attr-defined]
            lbl = Gtk.Label(label=app)
            lbl.set_xalign(0.0)
            lbl.set_margin_start(8)
            lbl.set_margin_end(8)
            lbl.set_margin_top(4)
            lbl.set_margin_bottom(4)
            row.add(lbl)
            self._excluded_listbox.add(row)

        self._excluded_listbox.show_all()

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------

    def _on_record_toggled(self, btn: Gtk.ToggleButton) -> None:
        self._recording_hotkey = btn.get_active()
        if self._recording_hotkey:
            btn.set_label("Press keys\u2026")
        else:
            btn.set_label("Record")

    def _on_dialog_key_press(
        self, _widget: Gtk.Widget, event: Gdk.EventKey
    ) -> bool:
        if not self._recording_hotkey:
            return False

        keyval = event.keyval
        if keyval in _MODIFIER_KEYVALS:
            return True

        if keyval == Gdk.KEY_Escape:
            self._record_btn.set_active(False)
            return True

        accel = self._format_accelerator(keyval, event.state)
        if accel:
            self._hotkey_entry.set_text(accel)
        self._record_btn.set_active(False)
        return True

    @staticmethod
    def _format_accelerator(keyval: int, state: Gdk.ModifierType) -> str:
        """Build a Keybinder/GTK compatible accelerator string like '<Super>v'."""
        parts: List[str] = []
        if state & Gdk.ModifierType.CONTROL_MASK:
            parts.append("<Control>")
        if state & Gdk.ModifierType.MOD1_MASK:
            parts.append("<Alt>")
        if state & (Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.MOD4_MASK):
            parts.append("<Super>")
        if state & Gdk.ModifierType.SHIFT_MASK:
            parts.append("<Shift>")

        lower_kv = Gdk.keyval_to_lower(keyval)
        key_name = Gdk.keyval_name(lower_kv)
        if not key_name:
            return ""
        return "".join(parts) + key_name

    def _on_clear_clicked(self, _btn: Gtk.Button) -> None:
        if self._on_clear_unpinned is None:
            return
        removed = self._on_clear_unpinned()
        if removed == 0:
            self._clear_status_label.set_text("No unpinned clips to clear.")
        elif removed == 1:
            self._clear_status_label.set_text("Cleared 1 unpinned clip.")
        else:
            self._clear_status_label.set_text(f"Cleared {removed} unpinned clips.")

    def _on_add_excluded_app(self, _widget: Gtk.Widget) -> None:
        raw = self._add_app_entry.get_text().strip().lower()
        if not raw:
            return
        if raw not in [a.lower() for a in self._excluded_apps]:
            self._excluded_apps.append(raw)
            self._populate_excluded_list()
        self._add_app_entry.set_text("")

    def _on_remove_excluded_app(self, _btn: Gtk.Button) -> None:
        row = self._excluded_listbox.get_selected_row()
        if row is None:
            return
        app_name = getattr(row, "app_name", None)
        if app_name in self._excluded_apps:
            self._excluded_apps.remove(app_name)
            self._populate_excluded_list()

    def build_updated_config(self) -> Config:
        """Collect all current widget values into a new Config instance."""
        hotkey = self._hotkey_entry.get_text().strip() or self._config.hotkey
        position = self._position_combo.get_active_id() or "cursor"

        return replace(
            self._config,
            hotkey=hotkey,
            auto_paste=self._auto_paste_switch.get_active(),
            position=position,
            show_preview=self._preview_switch.get_active(),
            autostart=self._autostart_switch.get_active(),
            max_history=int(self._max_history_spin.get_value_as_int()),
            max_image_mb=int(self._max_image_spin.get_value_as_int()),
            deduplicate=self._dedup_switch.get_active(),
            ignore_password_managers=self._ignore_pm_switch.get_active(),
            excluded_apps=list(self._excluded_apps),
        )

    def _on_response(self, _dialog: Gtk.Dialog, response_id: int) -> None:
        if response_id == Gtk.ResponseType.OK:
            updated = self.build_updated_config()
            if self._on_save is not None:
                self._on_save(updated)
        self.destroy()
