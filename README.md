# xmint

A fast, native clipboard history manager built specifically for **Linux Mint Cinnamon (X11)** using GTK 3, XApp, SQLite FTS5, and python-xlib — with zero external pip dependencies.

## Features

- **Native Mint-Y Integration**: Uses GTK 3 theme variables and `XApp.StatusIcon` for seamless Mint-Y Light and Mint-Y-Dark appearance, automatically matching Cinnamon's active desktop theme.
- **Multi-Format Capture & Paste**:
  - Plain text, code snippets, URLs, and color values (`#RGB`, `#RRGGBB`, `#RRGGBBAA`, `rgb()`, `rgba()`, `hsl()`)
  - Rich HTML alongside plain text (`Enter` pastes formatted HTML; `Shift+Enter` pastes plain text)
  - Lossless PNG images with thumbnails, aspect-fit preview, and configurable size cap
  - Desktop file copies (`x-special/gnome-copied-files` / `text/uri-list` from Nemo)
- **X11 Clipboard Persistence**: Re-asserts the latest captured clip when a source application closes and drops X11 clipboard ownership.
- **Instant Full-Text Search**: SQLite WAL + FTS5 prefix index supporting inline filters:
  - `is:pinned`
  - `type:text|code|url|color|image|files|html`
  - `app:<name>`
- **Smart Auto-Paste**: Restores focus to the previous window, flushes held modifier keys, and synthesizes `Ctrl+Shift+V` for terminal emulators or `Ctrl+V` for regular apps via XTEST.
- **Inline Text Transforms**: Searchable live-preview transform view (`Ctrl+T`) with 19 built-in transforms (JSON pretty/minify, case conversions, Base64, URL encode/decode, trim/dedent/single-line, sort/unique lines, URL/email extraction).
- **Inline Quick Edit & Aliases**: Edit clip text or assign searchable aliases (`Ctrl+E`) without leaving the popup.
- **Paste Stack**: Queue multiple clips in FIFO order (`Ctrl+S`) and paste them sequentially with `Super+Shift+V` or `xmint --paste-next`.
- **Privacy Guard**: Automatically skips password-manager clipboard hints (`x-kde-passwordManagerHint`, `secret`, `application/x-bitwarden`, `x-keepass`) and excluded applications (`keepassxc`, `bitwarden`, `1password`, `seahorse`, `gcr-prompter`, `gnome-keyring`), plus one-click Pause / Incognito mode (middle-click tray icon or `xmint --pause`).

## Requirements

Designed for **Linux Mint 22.x (Ubuntu Noble) with Cinnamon on X11**. All dependencies are standard system packages (no `pip` installs required):

- `python3`
- `python3-gi`
- `gir1.2-gtk-3.0`
- `gir1.2-xapp-1.0`
- `gir1.2-keybinder-3.0`
- `python3-xlib`

On a fresh Debian/Ubuntu/Mint system, ensure they are installed with:

```bash
sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-xapp-1.0 gir1.2-keybinder-3.0 python3-xlib
```

## Installation

Clone the repository and run the installer:

```bash
git clone https://github.com/daniel-17gr/xmint.git
cd xmint
./install.sh --autostart
```

This creates:
- `~/.local/bin/xmint` (symlink to `bin/xmint`)
- `~/.local/share/applications/xmint.desktop`
- `~/.config/autostart/xmint.desktop` (when `--autostart` is passed)

Start the background daemon immediately:

```bash
xmint --daemon &
```

On Cinnamon, `xmint` automatically registers its global shortcut (`<Super>v` by default) in Cinnamon Custom Shortcuts so `Super+V` opens `xmint` cleanly without triggering the Mint Menu. On other X11 desktops, it falls back to `Keybinder 3.0`.

To uninstall:

```bash
./install.sh --uninstall
```

## CLI Usage

```text
xmint                Start the background daemon, or toggle the popup if already running
xmint --daemon       Start quietly in the system tray (no-op if already running)
xmint --toggle       Toggle the clipboard history popup
xmint --pause        Toggle clipboard capture pause (incognito mode)
xmint --paste-next   Pop and paste the next item from the Paste Stack
xmint --prefs        Open the Preferences dialog
xmint --clear        Clear unpinned clipboard history
xmint --version      Show version and exit
```

## Keyboard Shortcuts

### Global

| Shortcut | Action |
| --- | --- |
| `Super+V` | Toggle clipboard history popup (configurable in Preferences) |
| `Super+Shift+V` | Pop and paste the next item when Paste Stack is non-empty |

### Inside Popup

| Shortcut | Action |
| --- | --- |
| `Up` / `Down`, `Ctrl+K` / `Ctrl+J` / `Ctrl+N` | Navigate items |
| `Enter` | Paste selected item (preserves HTML, images, and file URIs) |
| `Shift+Enter` | Paste selected item as plain text |
| `Ctrl+C` | Copy selected item to clipboard without auto-pasting |
| `Alt+1` .. `Alt+9` | Instantly paste the 1st through 9th visible item |
| `Ctrl+P` | Pin or unpin selected item |
| `Ctrl+T` | Open inline Text Transform view |
| `Ctrl+E` | Open inline Edit & Alias view (`Ctrl+Enter` to save) |
| `Ctrl+S` | Add or remove selected item in the Paste Stack |
| `Ctrl+Space` | Toggle right-side Inspector Preview pane |
| `Tab` | Cycle quick filters (`All` -> `Pinned` -> `Images`) |
| `Delete` / `Ctrl+Delete` / `Ctrl+Backspace` | Delete selected item |
| `Esc` | Return to list, clear search query, or close popup |

### Tray Icon

- **Left-click**: Toggle clipboard popup
- **Middle-click**: Toggle Pause Capture (Incognito mode)
- **Right-click**: Context menu (Show Clipboard, Pause Capture, Clear Paste Stack, Clear Unpinned History, Preferences, Quit)

## Data & Configuration

- Config: `~/.config/xmint/config.json`
- History database: `~/.local/share/xmint/clipboard.db`
- Image blobs: `~/.local/share/xmint/blobs/`

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT License — see [LICENSE](LICENSE).
