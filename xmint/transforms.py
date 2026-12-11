"""Built-in text transformations for xmint."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
import re
import textwrap
from typing import Callable, Dict, List, Tuple
from urllib.parse import quote, unquote

_TITLE_WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
_ACRONYM_SPLIT_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_SPLIT_RE = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM_RE = re.compile(r"[^A-Za-z0-9]+")

_EXTRACT_URL_RE = re.compile(r"(?:https?|ftps?|ssh)://[^\s<>\"']+", re.IGNORECASE)
_EXTRACT_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


@dataclass(frozen=True)
class TransformDef:
    """Definition of an inline clipboard text transform."""

    id: str
    label: str
    description: str
    fn: Callable[[str], str]


def _trim_whitespace(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def _dedent(text: str) -> str:
    return textwrap.dedent(text)


def _single_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _json_pretty(text: str) -> str:
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return text
    return json.dumps(parsed, indent=2, ensure_ascii=False)


def _json_minify(text: str) -> str:
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return text
    return json.dumps(parsed, separators=(",", ":"), ensure_ascii=False)


def _uppercase(text: str) -> str:
    return text.upper()


def _lowercase(text: str) -> str:
    return text.lower()


def _title_case(text: str) -> str:
    return _TITLE_WORD_RE.sub(
        lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(),
        text,
    )


def _split_words(line: str) -> List[str]:
    spaced = _ACRONYM_SPLIT_RE.sub(r"\1 \2", line)
    spaced = _CAMEL_SPLIT_RE.sub(r"\1 \2", spaced)
    return [tok for tok in _NON_ALNUM_RE.split(spaced) if tok]


def _apply_per_line(text: str, fn: Callable[[str], str]) -> str:
    if "\n" not in text:
        return fn(text)
    return "\n".join(fn(line) for line in text.splitlines())


def _snake_case(text: str) -> str:
    def _conv(line: str) -> str:
        words = _split_words(line)
        return "_".join(w.lower() for w in words)

    return _apply_per_line(text, _conv)


def _camel_case(text: str) -> str:
    def _conv(line: str) -> str:
        words = _split_words(line)
        if not words:
            return ""
        head = words[0].lower()
        tail = "".join(w[0].upper() + w[1:].lower() for w in words[1:])
        return head + tail

    return _apply_per_line(text, _conv)


def _kebab_case(text: str) -> str:
    def _conv(line: str) -> str:
        words = _split_words(line)
        return "-".join(w.lower() for w in words)

    return _apply_per_line(text, _conv)


def _base64_encode(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _base64_decode(text: str) -> str:
    compact = re.sub(r"\s+", "", text)
    if not compact or len(compact) % 4 == 1:
        return text
    padded = compact + "=" * (-len(compact) % 4)
    try:
        raw = base64.b64decode(padded, validate=True)
        return raw.decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return text


def _url_encode(text: str) -> str:
    return quote(text, safe="")


def _url_decode(text: str) -> str:
    return unquote(text)


def _clean_extracted_url(url: str) -> str:
    while url and url[-1] in ".,;:!?":
        url = url[:-1]
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1]
    while url.endswith("]") and url.count("]") > url.count("["):
        url = url[:-1]
    return url


def _extract_urls(text: str) -> str:
    seen: Dict[str, None] = {}
    for match in _EXTRACT_URL_RE.finditer(text):
        cleaned = _clean_extracted_url(match.group(0))
        if cleaned:
            seen[cleaned] = None
    return "\n".join(seen.keys())


def _extract_emails(text: str) -> str:
    seen: Dict[str, None] = {}
    for match in _EXTRACT_EMAIL_RE.finditer(text):
        seen[match.group(0)] = None
    return "\n".join(seen.keys())


def _sort_lines(text: str) -> str:
    lines = text.splitlines()
    return "\n".join(sorted(lines, key=lambda line: (line.casefold(), line)))


def _unique_lines(text: str) -> str:
    return "\n".join(dict.fromkeys(text.splitlines()))


TRANSFORMS: List[TransformDef] = [
    TransformDef(
        id="trim_whitespace",
        label="Trim Whitespace",
        description="Remove leading, trailing, and end-of-line spaces",
        fn=_trim_whitespace,
    ),
    TransformDef(
        id="dedent",
        label="Dedent",
        description="Remove common leading indentation from lines",
        fn=_dedent,
    ),
    TransformDef(
        id="single_line",
        label="Single Line",
        description="Collapse line breaks and repeated whitespace into one line",
        fn=_single_line,
    ),
    TransformDef(
        id="json_pretty",
        label="Pretty-Print JSON",
        description="Format JSON with 2-space indentation",
        fn=_json_pretty,
    ),
    TransformDef(
        id="json_minify",
        label="Minify JSON",
        description="Compact JSON onto a single line without extra spaces",
        fn=_json_minify,
    ),
    TransformDef(
        id="uppercase",
        label="UPPERCASE",
        description="Convert all characters to uppercase",
        fn=_uppercase,
    ),
    TransformDef(
        id="lowercase",
        label="lowercase",
        description="Convert all characters to lowercase",
        fn=_lowercase,
    ),
    TransformDef(
        id="title_case",
        label="Title Case",
        description="Capitalize the first letter of each word",
        fn=_title_case,
    ),
    TransformDef(
        id="snake_case",
        label="snake_case",
        description="Convert words or identifiers to snake_case",
        fn=_snake_case,
    ),
    TransformDef(
        id="camel_case",
        label="camelCase",
        description="Convert words or identifiers to camelCase",
        fn=_camel_case,
    ),
    TransformDef(
        id="kebab_case",
        label="kebab-case",
        description="Convert words or identifiers to kebab-case",
        fn=_kebab_case,
    ),
    TransformDef(
        id="base64_encode",
        label="Base64 Encode",
        description="Encode UTF-8 text as Base64",
        fn=_base64_encode,
    ),
    TransformDef(
        id="base64_decode",
        label="Base64 Decode",
        description="Decode Base64 text back to UTF-8",
        fn=_base64_decode,
    ),
    TransformDef(
        id="url_encode",
        label="URL Encode",
        description="Percent-encode text for URLs",
        fn=_url_encode,
    ),
    TransformDef(
        id="url_decode",
        label="URL Decode",
        description="Decode percent-encoded URL text",
        fn=_url_decode,
    ),
    TransformDef(
        id="extract_urls",
        label="Extract URLs",
        description="Extract unique URLs, one per line",
        fn=_extract_urls,
    ),
    TransformDef(
        id="extract_emails",
        label="Extract Emails",
        description="Extract unique email addresses, one per line",
        fn=_extract_emails,
    ),
    TransformDef(
        id="sort_lines",
        label="Sort Lines",
        description="Sort lines alphabetically",
        fn=_sort_lines,
    ),
    TransformDef(
        id="unique_lines",
        label="Unique Lines",
        description="Remove duplicate lines while preserving order",
        fn=_unique_lines,
    ),
]

_TRANSFORMS_BY_ID: Dict[str, TransformDef] = {t.id: t for t in TRANSFORMS}


def apply_transform(transform_id: str, text: str) -> str:
    """Apply the named transform to text. Raises KeyError for unknown transform IDs."""
    transform = _TRANSFORMS_BY_ID.get(transform_id)
    if transform is None:
        raise KeyError(f"Unknown transform: {transform_id}")
    return transform.fn(text)


def filter_transforms(query: str) -> List[TransformDef]:
    """Filter TRANSFORMS by a case-insensitive query over id, label, and description."""
    q = (query or "").strip().lower()
    if not q:
        return list(TRANSFORMS)

    tokens = q.split()
    scored: List[Tuple[int, int, TransformDef]] = []
    for idx, t in enumerate(TRANSFORMS):
        tid = t.id.lower()
        tid_spaced = tid.replace("_", " ")
        label = t.label.lower()
        desc = t.description.lower()
        haystack = f"{tid} {tid_spaced} {label} {desc}"

        if not all(tok in haystack for tok in tokens):
            continue

        if label.startswith(q) or tid.startswith(q) or tid_spaced.startswith(q):
            rank = 0
        elif q in label or q in tid or q in tid_spaced:
            rank = 1
        elif all(tok in f"{tid} {tid_spaced} {label}" for tok in tokens):
            rank = 2
        else:
            rank = 3
        scored.append((rank, idx, t))

    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored]
