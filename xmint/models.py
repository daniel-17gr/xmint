"""Data models for xmint clipboard manager."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import os
import re
from typing import List, Optional
from urllib.parse import unquote, urlparse

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s+")


class ContentType(str, Enum):
    """Supported clipboard item content categories."""

    TEXT = "text"
    CODE = "code"
    URL = "url"
    COLOR = "color"
    IMAGE = "image"
    FILES = "files"
    HTML = "html"


def _uri_basename(uri: str) -> str:
    """Return a clean human-readable filename from a file URI or path."""
    parsed = urlparse(uri)
    path = unquote(parsed.path) if parsed.scheme == "file" else uri
    path = path.rstrip("/")
    name = os.path.basename(path)
    return name or path or uri


@dataclass
class ClipItem:
    """Represents a single captured clipboard entry."""

    id: int
    content_hash: str
    content_type: ContentType
    text: str
    html: Optional[str] = None
    image_path: Optional[str] = None
    image_width: int = 0
    image_height: int = 0
    byte_size: int = 0
    uris: List[str] = field(default_factory=list)
    source_app: str = ""
    source_wm_class: str = ""
    source_icon: str = ""
    pinned: bool = False
    alias: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    use_count: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.content_type, ContentType):
            self.content_type = ContentType(self.content_type)

    def preview_text(self, max_chars: int = 160) -> str:
        """Return a single-line preview string with collapsed whitespace."""
        if max_chars <= 0:
            return ""

        raw = self.text or ""
        if raw.strip():
            # Slice a bounded prefix first so huge pastes stay instant.
            leading_stripped = raw.lstrip()
            window = max(max_chars * 4, 512)
            truncated_input = len(leading_stripped) > window
            snippet = leading_stripped[:window]
            snippet = _CONTROL_RE.sub("", snippet)
            collapsed = _WHITESPACE_RE.sub(" ", snippet).strip()
            if len(collapsed) > max_chars:
                if max_chars == 1:
                    return "\u2026"
                return collapsed[: max_chars - 1].rstrip() + "\u2026"
            if truncated_input and len(collapsed) < max_chars:
                if max_chars == 1:
                    return "\u2026"
                return collapsed + "\u2026"
            if truncated_input:
                if max_chars == 1:
                    return "\u2026"
                return collapsed[: max_chars - 1].rstrip() + "\u2026"
            return collapsed

        if self.content_type == ContentType.IMAGE:
            if self.image_width > 0 and self.image_height > 0:
                fallback = f"Image ({self.image_width}\u00d7{self.image_height})"
            else:
                fallback = "Image"
        elif self.content_type == ContentType.FILES and self.uris:
            first = _uri_basename(self.uris[0])
            if len(self.uris) == 1:
                fallback = first
            else:
                fallback = f"{first} (+{len(self.uris) - 1} more)"
        else:
            fallback = ""

        if len(fallback) > max_chars:
            if max_chars == 1:
                return "\u2026"
            return fallback[: max_chars - 1].rstrip() + "\u2026"
        return fallback
