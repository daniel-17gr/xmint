"""Content-type detection, color parsing, and formatting utilities for xmint."""

from __future__ import annotations

import colorsys
from datetime import datetime
import json
import re
import time
from typing import Dict, Optional

from xmint.models import ContentType

# Color patterns
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

_RGB_COMMA_RE = re.compile(
    r"^rgba?\(\s*"
    r"(?P<r>\d+(?:\.\d+)?%?)\s*,\s*"
    r"(?P<g>\d+(?:\.\d+)?%?)\s*,\s*"
    r"(?P<b>\d+(?:\.\d+)?%?)"
    r"(?:\s*,\s*(?P<a>\d*(?:\.\d+)?%?))?"
    r"\s*\)$",
    re.IGNORECASE,
)

_RGB_SPACE_RE = re.compile(
    r"^rgba?\(\s*"
    r"(?P<r>\d+(?:\.\d+)?%?)\s+"
    r"(?P<g>\d+(?:\.\d+)?%?)\s+"
    r"(?P<b>\d+(?:\.\d+)?%?)"
    r"(?:\s*/\s*(?P<a>\d*(?:\.\d+)?%?))?"
    r"\s*\)$",
    re.IGNORECASE,
)

_HSL_COMMA_RE = re.compile(
    r"^hsla?\(\s*"
    r"(?P<h>-?\d+(?:\.\d+)?)(?:deg)?\s*,\s*"
    r"(?P<s>\d+(?:\.\d+)?)%\s*,\s*"
    r"(?P<l>\d+(?:\.\d+)?)%"
    r"(?:\s*,\s*(?P<a>\d*(?:\.\d+)?%?))?"
    r"\s*\)$",
    re.IGNORECASE,
)

_HSL_SPACE_RE = re.compile(
    r"^hsla?\(\s*"
    r"(?P<h>-?\d+(?:\.\d+)?)(?:deg)?\s+"
    r"(?P<s>\d+(?:\.\d+)?)%\s+"
    r"(?P<l>\d+(?:\.\d+)?)%"
    r"(?:\s*/\s*(?P<a>\d*(?:\.\d+)?%?))?"
    r"\s*\)$",
    re.IGNORECASE,
)

# URL pattern: single-line http, https, ftp, ftps, ssh, mailto
_URL_RE = re.compile(
    r"^(?:"
    r"(?:https?|ftps?|ssh)://[^\s/$.?#][^\s]*"
    r"|mailto:[^\s@]+@[^\s@]+\.[^\s@]+"
    r")$",
    re.IGNORECASE,
)

# Raw HTML markup heuristics
_HTML_DOCTYPE_RE = re.compile(r"^\s*<!DOCTYPE\s+html\b", re.IGNORECASE)
_HTML_TAG_NAMES = (
    "html|head|body|div|span|p|a|ul|ol|li|table|thead|tbody|tr|td|th|"
    "section|article|header|footer|nav|main|aside|form|input|button|label|"
    "select|option|textarea|h[1-6]|pre|code|blockquote|img|svg|canvas|"
    "script|style|meta|link|title|iframe|video|audio|figure|figcaption|strong|em|br|hr"
)
_HTML_OPEN_CLOSE_RE = re.compile(
    rf"^\s*<(?P<tag>{_HTML_TAG_NAMES})(?:\s[^>]*)?>.*</(?P=tag)\s*>\s*$",
    re.IGNORECASE | re.DOTALL,
)
_HTML_SELF_CLOSING_RE = re.compile(
    r"^\s*<(?:img|br|hr|input|meta|link)\b[^>]*/?>\s*$",
    re.IGNORECASE,
)

# Code detection patterns
_SHEBANG_RE = re.compile(r"^#!\s*/\S+")
_CODE_DEF_RE = re.compile(
    r"^\s*(?:"
    r"(?:async\s+)?def\s+[A-Za-z_]\w*\s*\("
    r"|class\s+[A-Za-z_]\w*\s*(?:\(|:|\{|extends\b|implements\b)"
    r"|from\s+[A-Za-z_][\w.]*\s+import\s+"
    r"|import\s+(?:[A-Za-z_][\w.]*(?:\s+as\s+[A-Za-z_]\w*)?(?:\s*,\s*[A-Za-z_][\w.]*)*\s*$|[\"'\{*])"
    r"|(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+[A-Za-z_$]\w*\s*\("
    r"|(?:export\s+)?(?:const|let|var)\s+[A-Za-z_$][\w${},\s]*=\s*"
    r"|(?:export\s+)?(?:interface|type)\s+[A-Za-z_]\w*\s*(?:<[^>]+>)?\s*(?:\{|=)"
    r"|#include\s*[<\"][^>\"]+[>\"]"
    r"|package\s+[A-Za-z_][\w.]*;?\s*$"
    r"|using\s+(?:namespace\s+)?[A-Za-z_][\w.:]*;"
    r"|(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+[A-Za-z_]\w*\s*[<(]"
    r"|(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|mod)\s+[A-Za-z_]\w*\s*(?:<[^>]+>)?\s*[\{;]"
    r"|impl(?:<[^>]+>)?\s+[A-Za-z_][\w:<>]*(?:\s+for\s+[A-Za-z_][\w:<>]*)?\s*\{"
    r"|func\s+(?:\([^)]+\)\s*)?[A-Za-z_]\w*\s*\("
    r")",
    re.MULTILINE,
)

_SQL_RE = re.compile(
    r"^\s*(?:"
    r"SELECT\s+.+\s+FROM\s+[A-Za-z_`\"\[]"
    r"|INSERT\s+INTO\s+[A-Za-z_`\"\[]"
    r"|UPDATE\s+[A-Za-z_`\"\[]\S*\s+SET\s+"
    r"|DELETE\s+FROM\s+[A-Za-z_`\"\[]"
    r"|CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?(?:TABLE|INDEX|VIEW|DATABASE|TRIGGER|VIRTUAL\s+TABLE)\s+"
    r"|ALTER\s+TABLE\s+[A-Za-z_`\"\[]"
    r"|DROP\s+(?:TABLE|INDEX|VIEW|DATABASE|TRIGGER)\s+"
    r"|WITH\s+[A-Za-z_]\w*\s+AS\s*\("
    r")",
    re.IGNORECASE | re.DOTALL,
)

_SHELL_UNAMBIGUOUS_RE = re.compile(
    r"^(?:\$\s+)?"
    r"(?:"
    r"sudo\s+\S+"
    r"|git\s+(?:add|bisect|branch|checkout|cherry-pick|clean|clone|commit|config|diff|fetch|grep|init|log|merge|mv|pull|push|rebase|remote|reset|restore|revert|rm|show|stash|status|submodule|switch|tag|worktree)\b"
    r"|(?:docker|podman|kubectl|systemctl|journalctl|flatpak|gsettings|apt|apt-get|dpkg|pip|pip3|npm|npx|yarn|pnpm|cargo|rustc|python|python3|node|curl|wget|ssh|scp|rsync|tar|chmod|chown|grep|rg|sed|awk|xargs|dbus-send|xdotool|xclip|xsel)\s+\S+"
    r"|export\s+[A-Za-z_][A-Za-z0-9_]*=\S*"
    r"|(?:make|cmake|gcc|g\+\+|clang|find)\s+(?:-\S+|/\S+|\./\S+|\S+=\S+)"
    r")",
)

_SHELL_PIPE_RE = re.compile(r"(?:^|\s)(?:&&|\|\||\|)(?:\s|$)")
_SHELL_FLAG_RE = re.compile(r"\s--?[A-Za-z0-9][\w-]*")


def _parse_rgb_channel(token: str) -> Optional[int]:
    if token.endswith("%"):
        val = float(token[:-1])
        if val < 0.0 or val > 100.0:
            return None
        return round(val * 255.0 / 100.0)
    val = float(token)
    if val < 0.0 or val > 255.0:
        return None
    return round(val)


def _parse_alpha(token: Optional[str]) -> Optional[float]:
    if token is None or token == "":
        return 1.0
    if token.endswith("%"):
        val = float(token[:-1])
        if val < 0.0 or val > 100.0:
            return None
        return val / 100.0
    val = float(token)
    if val < 0.0 or val > 1.0:
        return None
    return val


def _format_alpha(alpha: float) -> str:
    formatted = f"{alpha:.3f}".rstrip("0").rstrip(".")
    return formatted if formatted else "0"


def _build_color_dict(r: int, g: int, b: int, a: float) -> Dict[str, object]:
    r = max(0, min(255, r))
    g = max(0, min(255, g))
    b = max(0, min(255, b))
    a = max(0.0, min(1.0, a))

    r_f = r / 255.0
    g_f = g / 255.0
    b_f = b / 255.0

    # colorsys uses HLS order: (hue, lightness, saturation)
    h_f, l_f, s_f = colorsys.rgb_to_hls(r_f, g_f, b_f)
    h_deg = round(h_f * 360.0) % 360
    s_pct = round(s_f * 100.0)
    l_pct = round(l_f * 100.0)

    a_byte = round(a * 255.0)
    if a_byte >= 255:
        hex_str = f"#{r:02X}{g:02X}{b:02X}"
        rgb_str = f"rgb({r}, {g}, {b})"
        hsl_str = f"hsl({h_deg}, {s_pct}%, {l_pct}%)"
        a_out = 1.0
    else:
        a_str = _format_alpha(a)
        hex_str = f"#{r:02X}{g:02X}{b:02X}{a_byte:02X}"
        rgb_str = f"rgba({r}, {g}, {b}, {a_str})"
        hsl_str = f"hsla({h_deg}, {s_pct}%, {l_pct}%, {a_str})"
        a_out = a

    return {
        "hex": hex_str,
        "rgb": rgb_str,
        "hsl": hsl_str,
        "rgba": (r_f, g_f, b_f, a_out),
    }


def parse_color(text: str) -> Optional[Dict[str, object]]:
    """Parse CSS hex, rgb/rgba, or hsl/hsla color strings.

    Returns a dict with keys ``hex``, ``rgb``, ``hsl``, and ``rgba`` (4-tuple of
    0.0..1.0 floats for Cairo), or ``None`` if ``text`` is not a valid color.
    """
    if not text or not isinstance(text, str):
        return None
    s = text.strip()
    if not s or len(s) > 64 or "\n" in s or "\r" in s:
        return None

    # Hex: #RGB, #RGBA, #RRGGBB, #RRGGBBAA
    if _HEX_COLOR_RE.match(s):
        digits = s[1:]
        if len(digits) == 3:
            r = int(digits[0] * 2, 16)
            g = int(digits[1] * 2, 16)
            b = int(digits[2] * 2, 16)
            a = 1.0
        elif len(digits) == 4:
            r = int(digits[0] * 2, 16)
            g = int(digits[1] * 2, 16)
            b = int(digits[2] * 2, 16)
            a = int(digits[3] * 2, 16) / 255.0
        elif len(digits) == 6:
            r = int(digits[0:2], 16)
            g = int(digits[2:4], 16)
            b = int(digits[4:6], 16)
            a = 1.0
        else:
            r = int(digits[0:2], 16)
            g = int(digits[2:4], 16)
            b = int(digits[4:6], 16)
            a = int(digits[6:8], 16) / 255.0
        return _build_color_dict(r, g, b, a)

    # rgb(...) / rgba(...)
    m = _RGB_COMMA_RE.match(s) or _RGB_SPACE_RE.match(s)
    if m:
        r = _parse_rgb_channel(m.group("r"))
        g = _parse_rgb_channel(m.group("g"))
        b = _parse_rgb_channel(m.group("b"))
        a = _parse_alpha(m.group("a"))
        if r is None or g is None or b is None or a is None:
            return None
        return _build_color_dict(r, g, b, a)

    # hsl(...) / hsla(...)
    m = _HSL_COMMA_RE.match(s) or _HSL_SPACE_RE.match(s)
    if m:
        h = float(m.group("h")) % 360.0
        sat = float(m.group("s"))
        light = float(m.group("l"))
        a = _parse_alpha(m.group("a"))
        if sat < 0.0 or sat > 100.0 or light < 0.0 or light > 100.0 or a is None:
            return None
        r_f, g_f, b_f = colorsys.hls_to_rgb(h / 360.0, light / 100.0, sat / 100.0)
        return _build_color_dict(round(r_f * 255.0), round(g_f * 255.0), round(b_f * 255.0), a)

    return None


def _looks_like_html_markup(s: str) -> bool:
    if "<" not in s or ">" not in s:
        return False
    if _HTML_DOCTYPE_RE.match(s):
        return True
    if _HTML_OPEN_CLOSE_RE.match(s):
        return True
    if _HTML_SELF_CLOSING_RE.match(s):
        return True
    return False


def _looks_like_json(s: str) -> bool:
    if len(s) < 2 or len(s) > 200_000:
        return False
    if not ((s[0] == "{" and s[-1] == "}") or (s[0] == "[" and s[-1] == "]")):
        return False
    try:
        parsed = json.loads(s)
    except (ValueError, TypeError):
        return False
    return isinstance(parsed, (dict, list))


def _looks_like_code(s: str) -> bool:
    if _looks_like_json(s):
        return True
    if _SHEBANG_RE.match(s):
        return True
    if _CODE_DEF_RE.search(s):
        return True
    if _SQL_RE.match(s):
        return True

    lines = s.splitlines()
    first_line = lines[0].strip() if lines else ""
    if _SHELL_UNAMBIGUOUS_RE.match(first_line):
        return True
    if len(lines) == 1 and _SHELL_PIPE_RE.search(first_line) and _SHELL_FLAG_RE.search(first_line):
        return True

    # Structural multi-signal scoring for arbitrary code snippets
    score = 0
    if "{" in s and "}" in s:
        score += 1
    if re.search(r";\s*$", s, re.MULTILINE):
        score += 1
    if re.search(r"=>|->|::|!==|===|!=|==|&&|\|\|", s):
        score += 1
    if re.search(r"\b[A-Za-z_]\w*\s*\([^()\n]{0,80}\)", s):
        score += 1
    if re.search(r"^\s{2,}\S|^\t+\S", s, re.MULTILINE):
        score += 1
    if re.search(r"^\s*(?://|/\*|\*/|if\s*\(|for\s*\(|while\s*\(|return\s+)", s, re.MULTILINE):
        score += 1
    if re.search(r"^\s*[A-Za-z_]\w*\s*=\s*[^=\s]", s, re.MULTILINE):
        score += 1

    # Require stronger evidence on single-line snippets so prose isn't misclassified
    threshold = 3 if len(lines) > 1 else 4
    return score >= threshold


def detect_content_type(
    text: str,
    *,
    has_image: bool = False,
    has_uris: bool = False,
    has_html: bool = False,
) -> ContentType:
    """Detect the best ContentType for clipboard content."""
    if has_image:
        return ContentType.IMAGE
    if has_uris:
        return ContentType.FILES

    s = (text or "").strip()
    if not s:
        return ContentType.HTML if has_html else ContentType.TEXT

    if parse_color(s) is not None:
        return ContentType.COLOR

    if "\n" not in s and "\r" not in s and _URL_RE.match(s):
        return ContentType.URL

    if _looks_like_html_markup(s):
        return ContentType.HTML

    if _looks_like_code(s):
        return ContentType.CODE

    if has_html:
        return ContentType.HTML

    return ContentType.TEXT


def format_relative_time(ts: float, now: Optional[float] = None) -> str:
    """Format a Unix timestamp concisely relative to now (e.g. 'now', '2m', '3h', '5d', 'Dec 11')."""
    if now is None:
        now = time.time()
    diff = now - ts
    if diff < 60:
        return "now"
    if diff < 3600:
        return f"{int(diff // 60)}m"
    if diff < 86400:
        return f"{int(diff // 3600)}h"
    if diff < 7 * 86400:
        return f"{int(diff // 86400)}d"

    dt = datetime.fromtimestamp(ts)
    now_dt = datetime.fromtimestamp(now)
    if dt.year == now_dt.year:
        return f"{dt.strftime('%b')} {dt.day}"
    return f"{dt.strftime('%b')} {dt.day}, {dt.year}"


def format_bytes(n: int) -> str:
    """Format a byte count into a human-readable string (e.g. '412 B', '18.4 KB', '1.2 MB')."""
    if n <= 0:
        return "0 B"
    if n < 1024:
        return f"{int(n)} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 * 1024 * 1024):.1f} GB"
