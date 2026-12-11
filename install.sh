#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_SRC="$SCRIPT_DIR/bin/xmint"
DESKTOP_SRC="$SCRIPT_DIR/data/xmint.desktop"

LOCAL_BIN_DIR="$HOME/.local/bin"
LOCAL_APP_DIR="$HOME/.local/share/applications"
AUTOSTART_DIR="$HOME/.config/autostart"

BIN_DEST="$LOCAL_BIN_DIR/xmint"
DESKTOP_DEST="$LOCAL_APP_DIR/xmint.desktop"
AUTOSTART_DEST="$AUTOSTART_DIR/xmint.desktop"

INSTALL_AUTOSTART=0
UNINSTALL=0

usage() {
    cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Install xmint into ~/.local/bin and ~/.local/share/applications.

Options:
  --autostart   Also install ~/.config/autostart/xmint.desktop (starts daemon on login)
  --uninstall   Remove installed symlinks and desktop entries
  -h, --help    Show this help message
EOF
}

for arg in "$@"; do
    case "$arg" in
        --autostart)
            INSTALL_AUTOSTART=1
            ;;
        --uninstall)
            UNINSTALL=1
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            usage >&2
            exit 1
            ;;
    esac
done

if [[ "$UNINSTALL" -eq 1 ]]; then
    rm -f "$BIN_DEST" "$DESKTOP_DEST" "$AUTOSTART_DEST"
    PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" python3 - <<'PY' >/dev/null 2>&1 || true
from xmint.x11_bridge import X11Bridge
X11Bridge.unregister_cinnamon_shortcut("xmint")
X11Bridge.unregister_cinnamon_shortcut("xmint Paste Stack")
PY
    if command -v update-desktop-database >/dev/null 2>&1 && [[ -d "$LOCAL_APP_DIR" ]]; then
        update-desktop-database "$LOCAL_APP_DIR" >/dev/null 2>&1 || true
    fi
    echo "Removed xmint launcher, desktop entries, and Cinnamon shortcut."
    exit 0
fi

# Verify runtime dependencies on Linux Mint / Ubuntu Noble.
python3 - <<'PY' || {
import sys
missing = []
try:
    import gi
    for ns, ver in (("Gtk", "3.0"), ("Gdk", "3.0"), ("GdkX11", "3.0"), ("XApp", "1.0"), ("Keybinder", "3.0")):
        try:
            gi.require_version(ns, ver)
        except ValueError:
            missing.append(f"{ns}-{ver}")
except ImportError:
    missing.append("python3-gi")

try:
    import Xlib  # noqa: F401
except ImportError:
    missing.append("python3-xlib")

if missing:
    print("Missing required system libraries: " + ", ".join(missing), file=sys.stderr)
    print("Install with: sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-xapp-1.0 gir1.2-keybinder-3.0 python3-xlib", file=sys.stderr)
    sys.exit(1)
PY
    exit 1
}

chmod +x "$BIN_SRC"
mkdir -p "$LOCAL_BIN_DIR" "$LOCAL_APP_DIR"

ln -sfn "$BIN_SRC" "$BIN_DEST"

sed "s|^Exec=.*$|Exec=$BIN_DEST|" "$DESKTOP_SRC" > "$DESKTOP_DEST"

if [[ "$INSTALL_AUTOSTART" -eq 1 ]]; then
    mkdir -p "$AUTOSTART_DIR"
    {
        sed "s|^Exec=.*$|Exec=$BIN_DEST --daemon|" "$DESKTOP_SRC"
        echo "X-GNOME-Autostart-enabled=true"
    } > "$AUTOSTART_DEST"
    PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" python3 - <<'PY'
from xmint.config import load_config, save_config
cfg = load_config()
if not cfg.autostart:
    cfg.autostart = True
    save_config(cfg)
PY
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$LOCAL_APP_DIR" >/dev/null 2>&1 || true
fi

echo "Installed xmint:"
echo "  Binary:      $BIN_DEST -> $BIN_SRC"
echo "  Application: $DESKTOP_DEST"
if [[ "$INSTALL_AUTOSTART" -eq 1 ]]; then
    echo "  Autostart:   $AUTOSTART_DEST"
fi

case ":${PATH}:" in
    *":${LOCAL_BIN_DIR}:"*) ;;
    *)
        echo "Note: $LOCAL_BIN_DIR is not in your PATH. Add it in ~/.profile or run $BIN_DEST directly."
        ;;
esac
