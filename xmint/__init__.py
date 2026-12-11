"""xmint — Native Linux Mint Cinnamon clipboard manager core package."""

from __future__ import annotations

from xmint.config import Config, DEFAULT_CONFIG_PATH, load_config, save_config
from xmint.detector import (
    detect_content_type,
    format_bytes,
    format_relative_time,
    parse_color,
)
from xmint.models import ClipItem, ContentType
from xmint.storage import ClipStorage
from xmint.transforms import (
    TRANSFORMS,
    TransformDef,
    apply_transform,
    filter_transforms,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "ClipItem",
    "ClipStorage",
    "Config",
    "ContentType",
    "DEFAULT_CONFIG_PATH",
    "TRANSFORMS",
    "TransformDef",
    "apply_transform",
    "detect_content_type",
    "filter_transforms",
    "format_bytes",
    "format_relative_time",
    "load_config",
    "parse_color",
    "save_config",
]
