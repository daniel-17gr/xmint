"""Native GTK3 UI package and shared visual helpers for xmint."""

from __future__ import annotations

import os
import re
from collections import OrderedDict
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, Gtk

from xmint.models import ContentType

_CSS_LOADED = False
_CSS_PROVIDER: Optional[Gtk.CssProvider] = None
_THEME_WATCHERS: List[Gio.Settings] = []
_THEME_WATCHING = False
_ICON_CACHE: dict[Tuple[str, ...], str] = {}
_HAS_ICON_CACHE: dict[str, bool] = {}
_THUMB_CACHE: "OrderedDict[Tuple[str, int, int], Optional[GdkPixbuf.Pixbuf]]" = OrderedDict()
_THUMB_CACHE_MAX = 160

_DARK_THEME_NAME_RE = re.compile(r"(?:^|[-_:\s])dark(?:$|[-_:\s])", re.IGNORECASE)

_THEME_SCHEMA_CHECKS: Tuple[Tuple[str, str, str], ...] = (
    ("org.cinnamon.desktop.interface", "gtk-theme", "theme_name"),
    ("org.cinnamon.theme", "name", "theme_name"),
    ("org.x.apps.portal", "color-scheme", "color_scheme"),
    ("org.gnome.desktop.interface", "color-scheme", "color_scheme"),
    ("org.gnome.desktop.interface", "gtk-theme", "theme_name"),
)

# Verified Mint-Y / Adwaita / hicolor symbolic icon fallback chains.
CONTENT_TYPE_ICONS: dict[ContentType, Tuple[str, ...]] = {
    ContentType.TEXT: ("text-x-generic-symbolic",),
    ContentType.CODE: ("utilities-terminal-symbolic", "text-x-generic-symbolic"),
    ContentType.URL: ("insert-link-symbolic", "text-x-generic-symbolic"),
    ContentType.COLOR: ("color-select-symbolic", "applications-graphics-symbolic"),
    ContentType.IMAGE: ("image-x-generic-symbolic",),
    ContentType.FILES: ("folder-symbolic",),
    ContentType.HTML: ("text-x-generic-symbolic",),
}

CONTENT_TYPE_LABELS: dict[ContentType, str] = {
    ContentType.TEXT: "Text",
    ContentType.CODE: "Code",
    ContentType.URL: "Link",
    ContentType.COLOR: "Color",
    ContentType.IMAGE: "Image",
    ContentType.FILES: "Files",
    ContentType.HTML: "Rich Text",
}


def _is_dark_theme_name(name: str) -> bool:
    """Return True if a GTK/Cinnamon theme name indicates a dark variant."""
    return bool(name and _DARK_THEME_NAME_RE.search(name.strip()))


def detect_prefer_dark_theme() -> Optional[bool]:
    """Detect whether Cinnamon/desktop prefers a dark GTK3 theme.

    Returns None when GTK_THEME is explicitly set in the environment so explicit
    overrides (such as GTK_THEME=Mint-Y or GTK_THEME=Mint-Y-Dark) are respected.
    """
    if os.environ.get("GTK_THEME", "").strip():
        return None

    source = Gio.SettingsSchemaSource.get_default()
    if source is None:
        return False

    for schema_id, key, mode in _THEME_SCHEMA_CHECKS:
        schema = source.lookup(schema_id, True)
        if schema is None or not schema.has_key(key):
            continue
        try:
            settings = Gio.Settings.new(schema_id)
            value = str(settings.get_string(key) or "").strip()
        except Exception:
            continue

        if mode == "color_scheme":
            if value.lower() == "prefer-dark":
                return True
        elif _is_dark_theme_name(value):
            return True

    return False


def _ensure_theme_watchers() -> None:
    """Watch Cinnamon/GTK theme settings so live theme switches apply immediately."""
    global _THEME_WATCHING
    if _THEME_WATCHING:
        return
    _THEME_WATCHING = True

    if os.environ.get("GTK_THEME", "").strip():
        return

    source = Gio.SettingsSchemaSource.get_default()
    if source is None:
        return

    seen_schemas: set[str] = set()
    for schema_id, _key, _mode in _THEME_SCHEMA_CHECKS:
        if schema_id in seen_schemas:
            continue
        schema = source.lookup(schema_id, True)
        if schema is None:
            continue
        seen_schemas.add(schema_id)
        try:
            gsettings = Gio.Settings.new(schema_id)
            gsettings.connect("changed", _on_system_theme_changed)
            _THEME_WATCHERS.append(gsettings)
        except Exception:
            continue


def _on_system_theme_changed(_settings: Gio.Settings, key: str) -> None:
    if key in ("gtk-theme", "name", "color-scheme", "icon-theme"):
        reset_icon_cache()
        sync_system_theme(reload_css=True)


def sync_system_theme(*, reload_css: bool = False) -> bool:
    """Apply automatic dark-theme preference from Cinnamon/desktop settings."""
    _ensure_theme_watchers()
    gtk_settings = Gtk.Settings.get_default()
    if gtk_settings is None:
        return False

    prefer_dark = detect_prefer_dark_theme()
    if prefer_dark is not None:
        current = bool(gtk_settings.get_property("gtk-application-prefer-dark-theme"))
        if current != prefer_dark:
            gtk_settings.set_property("gtk-application-prefer-dark-theme", prefer_dark)
            reload_css = True

    if reload_css and _CSS_LOADED:
        _reload_css_provider()

    return bool(gtk_settings.get_property("gtk-application-prefer-dark-theme"))


def _reload_css_provider() -> bool:
    """Load or re-attach xmint's semantic GTK3 stylesheet on the default screen."""
    global _CSS_LOADED, _CSS_PROVIDER
    screen = Gdk.Screen.get_default()
    if screen is None:
        return False

    css_path = Path(__file__).with_name("style.css")
    if not css_path.is_file():
        return False

    if _CSS_PROVIDER is not None:
        Gtk.StyleContext.remove_provider_for_screen(screen, _CSS_PROVIDER)

    provider = Gtk.CssProvider()
    provider.load_from_path(str(css_path))
    Gtk.StyleContext.add_provider_for_screen(
        screen,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
    _CSS_PROVIDER = provider
    _CSS_LOADED = True
    return True


def load_css() -> bool:
    """Sync Cinnamon dark-theme preference and load xmint's GTK3 stylesheet once."""
    sync_system_theme(reload_css=False)
    if _CSS_LOADED:
        return True
    return _reload_css_provider()


def _theme_has_icon(name: str) -> bool:
    """Cached wrapper around Gtk.IconTheme.has_icon for fast row creation."""
    cached = _HAS_ICON_CACHE.get(name)
    if cached is not None:
        return cached
    theme = Gtk.IconTheme.get_default()
    exists = bool(theme is not None and theme.has_icon(name))
    _HAS_ICON_CACHE[name] = exists
    return exists


def resolve_icon_name(
    candidates: Iterable[str],
    fallback: str = "text-x-generic-symbolic",
) -> str:
    """Return the first icon name present in the active Gtk.IconTheme."""
    names = tuple(c for c in candidates if c)
    cache_key = names + (fallback,)
    cached = _ICON_CACHE.get(cache_key)
    if cached is not None:
        return cached

    theme = Gtk.IconTheme.get_default()
    if theme is None:
        return names[0] if names else fallback

    for name in names:
        if _theme_has_icon(name):
            _ICON_CACHE[cache_key] = name
            return name

    if _theme_has_icon(fallback):
        _ICON_CACHE[cache_key] = fallback
        return fallback

    return fallback


def reset_icon_cache() -> None:
    """Clear cached icon resolutions (e.g. if icon theme changes)."""
    _ICON_CACHE.clear()
    _HAS_ICON_CACHE.clear()


def make_symbolic_icon(
    candidates: Iterable[str],
    pixel_size: int = 16,
    fallback: str = "text-x-generic-symbolic",
) -> Gtk.Image:
    """Create a crisp Gtk.Image from verified symbolic icon candidates."""
    name = resolve_icon_name(candidates, fallback=fallback)
    img = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.MENU)
    img.set_pixel_size(pixel_size)
    return img


def make_app_or_type_icon(
    source_icon: str,
    content_type: ContentType,
    pixel_size: int = 16,
) -> Gtk.Image:
    """Return the 16px source app icon if valid, else the content-type symbolic icon."""
    if source_icon:
        if os.path.isabs(source_icon) and os.path.isfile(source_icon):
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    source_icon, pixel_size, pixel_size, True
                )
                return Gtk.Image.new_from_pixbuf(pb)
            except Exception:
                pass
        elif _theme_has_icon(source_icon):
            img = Gtk.Image.new_from_icon_name(source_icon, Gtk.IconSize.MENU)
            img.set_pixel_size(pixel_size)
            return img

    type_icons = CONTENT_TYPE_ICONS.get(content_type, ("text-x-generic-symbolic",))
    return make_symbolic_icon(type_icons, pixel_size=pixel_size)


def make_mime_icon_for_path(path: str, pixel_size: int = 16) -> Gtk.Image:
    """Create a crisp native 16px symbolic MIME icon for a local filesystem path."""
    if os.path.isdir(path):
        return make_symbolic_icon(("folder-symbolic",), pixel_size=pixel_size)

    content_type, _uncertain = Gio.content_type_guess(path, None)
    if content_type and content_type != "application/octet-stream":
        theme = Gtk.IconTheme.get_default()
        for getter in (
            Gio.content_type_get_symbolic_icon,
            Gio.content_type_get_icon,
        ):
            gicon = getter(content_type)
            if (
                gicon is not None
                and theme is not None
                and theme.lookup_by_gicon(gicon, pixel_size, 0) is not None
            ):
                img = Gtk.Image.new_from_gicon(gicon, Gtk.IconSize.MENU)
                img.set_pixel_size(pixel_size)
                return img

    return make_symbolic_icon(("text-x-generic-symbolic",), pixel_size=pixel_size)


def load_thumbnail_pixbuf(
    image_path: Optional[str],
    max_width: int,
    max_height: int,
) -> Optional[GdkPixbuf.Pixbuf]:
    """Load and LRU-cache an aspect-ratio-preserving scaled GdkPixbuf."""
    if not image_path or not os.path.isfile(image_path):
        return None

    key = (image_path, max_width, max_height)
    if key in _THUMB_CACHE:
        _THUMB_CACHE.move_to_end(key)
        return _THUMB_CACHE[key]

    pixbuf: Optional[GdkPixbuf.Pixbuf] = None
    try:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
            image_path, max_width, max_height, True
        )
    except Exception:
        pixbuf = None

    _THUMB_CACHE[key] = pixbuf
    while len(_THUMB_CACHE) > _THUMB_CACHE_MAX:
        _THUMB_CACHE.popitem(last=False)
    return pixbuf


def __getattr__(name: str):
    if name == "PopupWindow":
        from xmint.ui.popup import PopupWindow

        return PopupWindow
    if name == "PrefsDialog":
        from xmint.ui.prefs import PrefsDialog

        return PrefsDialog
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
