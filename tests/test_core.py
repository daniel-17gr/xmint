"""Comprehensive unit tests for xmint core modules."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import struct
import tempfile
import time
import unittest
import zlib

import xmint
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


def _make_png(width: int = 8, height: int = 6, color: tuple = (46, 179, 152)) -> bytes:
    """Create a valid minimal RGB PNG byte string using stdlib only."""
    r, g, b = color
    raw_rows = b"".join(b"\x00" + bytes([r, g, b]) * width for _ in range(height))

    def _chunk(chunk_type: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw_rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


class TestModels(unittest.TestCase):
    def test_content_type_values(self) -> None:
        self.assertEqual(ContentType.TEXT.value, "text")
        self.assertEqual(ContentType.CODE.value, "code")
        self.assertEqual(ContentType.URL.value, "url")
        self.assertEqual(ContentType.COLOR.value, "color")
        self.assertEqual(ContentType.IMAGE.value, "image")
        self.assertEqual(ContentType.FILES.value, "files")
        self.assertEqual(ContentType.HTML.value, "html")
        self.assertTrue(isinstance(ContentType.TEXT, str))

    def test_preview_text_collapses_whitespace_and_truncates(self) -> None:
        clip = ClipItem(
            id=1,
            content_hash="abc",
            content_type=ContentType.TEXT,
            text="  Hello\t\tworld\n\n  from   Linux\r\nMint  ",
        )
        self.assertEqual(clip.preview_text(), "Hello world from Linux Mint")

        long_clip = ClipItem(
            id=2,
            content_hash="def",
            content_type=ContentType.TEXT,
            text="word " * 100,
        )
        preview = long_clip.preview_text(max_chars=30)
        self.assertLessEqual(len(preview), 30)
        self.assertTrue(preview.endswith("\u2026"))
        self.assertEqual(long_clip.preview_text(max_chars=0), "")

    def test_preview_text_fallbacks_for_image_and_files(self) -> None:
        img_clip = ClipItem(
            id=3,
            content_hash="img",
            content_type=ContentType.IMAGE,
            text="",
            image_width=1280,
            image_height=720,
        )
        self.assertEqual(img_clip.preview_text(), "Image (1280\u00d7720)")

        file_clip = ClipItem(
            id=4,
            content_hash="files",
            content_type=ContentType.FILES,
            text="",
            uris=["file:///home/user/report%20final.pdf", "file:///home/user/notes.txt"],
        )
        self.assertEqual(file_clip.preview_text(), "report final.pdf (+1 more)")


class TestConfig(unittest.TestCase):
    def test_defaults_and_path(self) -> None:
        cfg = Config()
        self.assertEqual(DEFAULT_CONFIG_PATH, Path.home() / ".config/xmint/config.json")
        self.assertEqual(cfg.hotkey, "<Super>v")
        self.assertTrue(cfg.auto_paste)
        self.assertEqual(cfg.position, "cursor")
        self.assertTrue(cfg.show_preview)
        self.assertEqual(cfg.max_history, 500)
        self.assertEqual(cfg.max_image_mb, 10)
        self.assertTrue(cfg.deduplicate)
        self.assertTrue(cfg.ignore_password_managers)
        self.assertIn("keepassxc", cfg.excluded_apps)
        self.assertIn("gnome-terminal", cfg.terminal_apps)
        self.assertEqual(cfg.popup_width, 760)
        self.assertEqual(cfg.popup_height, 480)
        self.assertFalse(cfg.autostart)

    def test_save_and_load_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "config.json"
            cfg = Config(
                hotkey="<Ctrl><Alt>v",
                auto_paste=False,
                position="center",
                show_preview=False,
                max_history=1000,
                max_image_mb=25,
                deduplicate=False,
                ignore_password_managers=False,
                excluded_apps=["keepassxc"],
                terminal_apps=["kitty", "alacritty"],
                popup_width=820,
                popup_height=540,
                autostart=True,
            )
            save_config(cfg, path)
            self.assertTrue(path.exists())
            loaded = load_config(path)
            self.assertEqual(loaded, cfg)

    def test_load_missing_corrupt_and_unknown_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does_not_exist.json"
            self.assertEqual(load_config(missing), Config())

            corrupt = Path(tmp) / "corrupt.json"
            corrupt.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(load_config(corrupt), Config())

            non_dict = Path(tmp) / "list.json"
            non_dict.write_text("[1, 2, 3]", encoding="utf-8")
            self.assertEqual(load_config(non_dict), Config())

            partial = Path(tmp) / "partial.json"
            partial.write_text(
                json.dumps(
                    {
                        "hotkey": "<Super>c",
                        "position": "invalid_pos",
                        "max_history": -5,
                        "auto_paste": "not-a-bool",
                        "future_unknown_key": 123,
                    }
                ),
                encoding="utf-8",
            )
            loaded = load_config(partial)
            self.assertEqual(loaded.hotkey, "<Super>c")
            self.assertEqual(loaded.position, "cursor")
            self.assertEqual(loaded.max_history, 500)
            self.assertTrue(loaded.auto_paste)


class TestDetector(unittest.TestCase):
    def test_parse_color_variants(self) -> None:
        c = parse_color("#2eb398")
        self.assertIsNotNone(c)
        assert c is not None
        self.assertEqual(c["hex"], "#2EB398")
        self.assertEqual(c["rgb"], "rgb(46, 179, 152)")
        self.assertEqual(c["hsl"], "hsl(168, 59%, 44%)")
        r, g, b, a = c["rgba"]  # type: ignore[misc]
        self.assertAlmostEqual(r, 46 / 255.0, places=4)
        self.assertAlmostEqual(g, 179 / 255.0, places=4)
        self.assertAlmostEqual(b, 152 / 255.0, places=4)
        self.assertAlmostEqual(a, 1.0, places=4)

        # Short hex #RGB
        short = parse_color("#f0a")
        self.assertIsNotNone(short)
        assert short is not None
        self.assertEqual(short["hex"], "#FF00AA")
        self.assertEqual(short["rgb"], "rgb(255, 0, 170)")

        # 8-digit hex with alpha
        alpha_hex = parse_color("#2EB39880")
        self.assertIsNotNone(alpha_hex)
        assert alpha_hex is not None
        self.assertEqual(alpha_hex["hex"], "#2EB39880")
        self.assertAlmostEqual(alpha_hex["rgba"][3], 128 / 255.0, places=3)  # type: ignore[index]

        # rgb() and rgba()
        rgb = parse_color("rgb(255, 128, 0)")
        self.assertIsNotNone(rgb)
        assert rgb is not None
        self.assertEqual(rgb["hex"], "#FF8000")

        rgba = parse_color("rgba(46, 179, 152, 0.5)")
        self.assertIsNotNone(rgba)
        assert rgba is not None
        self.assertAlmostEqual(rgba["rgba"][3], 0.5, places=3)  # type: ignore[index]
        self.assertTrue(str(rgba["rgb"]).startswith("rgba(46, 179, 152,"))

        # hsl() and hsla()
        hsl = parse_color("hsl(120, 100%, 50%)")
        self.assertIsNotNone(hsl)
        assert hsl is not None
        self.assertEqual(hsl["hex"], "#00FF00")
        self.assertEqual(hsl["rgb"], "rgb(0, 255, 0)")

        # Invalid colors
        self.assertIsNone(parse_color("#12345"))
        self.assertIsNone(parse_color("rgb(300, 0, 0)"))
        self.assertIsNone(parse_color("hsl(120, 150%, 50%)"))
        self.assertIsNone(parse_color("not a color"))
        self.assertIsNone(parse_color(""))

    def test_detect_content_type(self) -> None:
        self.assertEqual(detect_content_type("", has_image=True), ContentType.IMAGE)
        self.assertEqual(
            detect_content_type("/tmp/a.txt", has_uris=True), ContentType.FILES
        )
        self.assertEqual(detect_content_type("#2EB398"), ContentType.COLOR)
        self.assertEqual(
            detect_content_type("rgba(10, 20, 30, 0.8)", has_html=True),
            ContentType.COLOR,
        )
        self.assertEqual(
            detect_content_type("https://linuxmint.com/download.php"),
            ContentType.URL,
        )
        self.assertEqual(
            detect_content_type("mailto:team@example.com"), ContentType.URL
        )
        self.assertEqual(
            detect_content_type("ssh://git@github.com/linuxmint/cinnamon"),
            ContentType.URL,
        )
        self.assertEqual(
            detect_content_type("ftp://ftp.example.org/pub/file.tar.gz"),
            ContentType.URL,
        )
        self.assertEqual(
            detect_content_type('{"name": "xmint", "version": 1}'),
            ContentType.CODE,
        )
        self.assertEqual(
            detect_content_type("def greet(name):\n    return f'Hello {name}'"),
            ContentType.CODE,
        )
        self.assertEqual(
            detect_content_type("SELECT id, text FROM clips WHERE pinned = 1;"),
            ContentType.CODE,
        )
        self.assertEqual(
            detect_content_type("git commit -m 'Initial release'"),
            ContentType.CODE,
        )
        self.assertEqual(
            detect_content_type("ssh -i ~/.ssh/id_ed25519 admin@10.0.0.5"),
            ContentType.CODE,
        )
        self.assertEqual(
            detect_content_type("from pathlib import Path\nimport sqlite3"),
            ContentType.CODE,
        )
        self.assertEqual(
            detect_content_type("<div class=\"card\"><p>Hello</p></div>"),
            ContentType.HTML,
        )
        self.assertEqual(
            detect_content_type("Formatted paragraph from browser", has_html=True),
            ContentType.HTML,
        )
        self.assertEqual(
            detect_content_type("Plain everyday note about groceries."),
            ContentType.TEXT,
        )

    def test_format_relative_time(self) -> None:
        now = datetime(2026, 12, 11, 15, 0, 0).timestamp()
        self.assertEqual(format_relative_time(now - 10, now=now), "now")
        self.assertEqual(format_relative_time(now - 125, now=now), "2m")
        self.assertEqual(format_relative_time(now - 3 * 3600 - 10, now=now), "3h")
        self.assertEqual(format_relative_time(now - 5 * 86400, now=now), "5d")

        older = datetime(2026, 11, 4, 9, 0, 0).timestamp()
        self.assertEqual(format_relative_time(older, now=now), "Nov 4")

    def test_format_bytes(self) -> None:
        self.assertEqual(format_bytes(0), "0 B")
        self.assertEqual(format_bytes(412), "412 B")
        self.assertEqual(format_bytes(18842), "18.4 KB")
        self.assertEqual(format_bytes(1258291), "1.2 MB")


class TestTransforms(unittest.TestCase):
    def test_all_required_transforms_present(self) -> None:
        expected_ids = {
            "trim_whitespace",
            "dedent",
            "single_line",
            "json_pretty",
            "json_minify",
            "uppercase",
            "lowercase",
            "title_case",
            "snake_case",
            "camel_case",
            "kebab_case",
            "base64_encode",
            "base64_decode",
            "url_encode",
            "url_decode",
            "extract_urls",
            "extract_emails",
            "sort_lines",
            "unique_lines",
        }
        actual_ids = {t.id for t in TRANSFORMS}
        self.assertTrue(expected_ids.issubset(actual_ids))
        for t in TRANSFORMS:
            self.assertIsInstance(t, TransformDef)
            self.assertTrue(t.label)
            self.assertTrue(t.description)

    def test_transform_behaviors(self) -> None:
        self.assertEqual(
            apply_transform("trim_whitespace", "  hello  \n  world   \n"),
            "hello\n  world",
        )
        self.assertEqual(
            apply_transform("dedent", "    def f():\n        return 1\n"),
            "def f():\n    return 1\n",
        )
        self.assertEqual(
            apply_transform("single_line", "hello\n\t  world\n  again"),
            "hello world again",
        )
        self.assertEqual(
            apply_transform("json_pretty", '{"a":1,"b":[2,3]}'),
            '{\n  "a": 1,\n  "b": [\n    2,\n    3\n  ]\n}',
        )
        self.assertEqual(
            apply_transform("json_minify", '{\n  "a": 1,\n  "b": [2, 3]\n}'),
            '{"a":1,"b":[2,3]}',
        )
        # Invalid JSON returns original text safely
        self.assertEqual(apply_transform("json_pretty", "not json"), "not json")

        self.assertEqual(apply_transform("uppercase", "Hello Mint"), "HELLO MINT")
        self.assertEqual(apply_transform("lowercase", "Hello Mint"), "hello mint")
        self.assertEqual(
            apply_transform("title_case", "don't stop believing"),
            "Don't Stop Believing",
        )
        self.assertEqual(
            apply_transform("snake_case", "getHTTPResponseCode"),
            "get_http_response_code",
        )
        self.assertEqual(
            apply_transform("camel_case", "hello_world_test"),
            "helloWorldTest",
        )
        self.assertEqual(
            apply_transform("kebab_case", "HelloWorld API"),
            "hello-world-api",
        )
        encoded = apply_transform("base64_encode", "Linux Mint 22.3")
        self.assertEqual(encoded, "TGludXggTWludCAyMi4z")
        self.assertEqual(apply_transform("base64_decode", encoded), "Linux Mint 22.3")
        self.assertEqual(apply_transform("base64_decode", "!!!invalid!!!"), "!!!invalid!!!")

        self.assertEqual(
            apply_transform("url_encode", "hello world&x=1"),
            "hello%20world%26x%3D1",
        )
        self.assertEqual(
            apply_transform("url_decode", "hello%20world%26x%3D1"),
            "hello world&x=1",
        )
        self.assertEqual(
            apply_transform(
                "extract_urls",
                "Visit https://linuxmint.com, or (https://github.com/linuxmint/cinnamon). Repeat https://linuxmint.com!",
            ),
            "https://linuxmint.com\nhttps://github.com/linuxmint/cinnamon",
        )
        self.assertEqual(
            apply_transform(
                "extract_emails",
                "Contact alice@example.com, bob.smith@mint.org, and alice@example.com.",
            ),
            "alice@example.com\nbob.smith@mint.org",
        )
        self.assertEqual(
            apply_transform("sort_lines", "banana\nApple\ncherry"),
            "Apple\nbanana\ncherry",
        )
        self.assertEqual(
            apply_transform("unique_lines", "a\nb\na\nc\nb"),
            "a\nb\nc",
        )

        with self.assertRaises(KeyError):
            apply_transform("nonexistent_transform", "hello")

    def test_filter_transforms(self) -> None:
        self.assertEqual(len(filter_transforms("")), len(TRANSFORMS))
        json_matches = filter_transforms("json")
        self.assertEqual({t.id for t in json_matches}, {"json_pretty", "json_minify"})
        b64 = filter_transforms("base64 decode")
        self.assertEqual(b64[0].id, "base64_decode")


class TestClipStorage(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)
        self.storage = ClipStorage(
            db_path=self.tmp_path / "clipboard.db",
            blobs_dir=self.tmp_path / "blobs",
        )

    def tearDown(self) -> None:
        self.storage.close()
        self._tmpdir.cleanup()

    def test_reject_empty_and_whitespace(self) -> None:
        self.assertIsNone(self.storage.add_clip(text=""))
        self.assertIsNone(self.storage.add_clip(text="   \n\t  "))
        self.assertEqual(self.storage.count(), 0)

    def test_add_get_touch_pin_alias_update_delete(self) -> None:
        c1 = self.storage.add_clip(
            text="https://linuxmint.com",
            source_app="Firefox",
            source_wm_class="firefox",
            source_icon="firefox",
        )
        self.assertIsNotNone(c1)
        assert c1 is not None
        self.assertEqual(c1.content_type, ContentType.URL)
        self.assertEqual(c1.source_app, "Firefox")
        self.assertEqual(c1.use_count, 0)
        self.assertFalse(c1.pinned)

        c2 = self.storage.add_clip(text="Second clip", source_app="Terminal")
        assert c2 is not None

        # Recency order: c2 before c1
        items = self.storage.search()
        self.assertEqual([i.id for i in items], [c2.id, c1.id])

        # Touch bumps c1 ahead of c2 and increments use_count
        self.storage.touch(c1.id)
        c1_refreshed = self.storage.get(c1.id)
        assert c1_refreshed is not None
        self.assertEqual(c1_refreshed.use_count, 1)
        self.assertEqual([i.id for i in self.storage.search()], [c1.id, c2.id])

        # Pin toggle
        self.assertTrue(self.storage.toggle_pin(c1.id))
        self.assertTrue(self.storage.get(c1.id).pinned)  # type: ignore[union-attr]
        self.assertFalse(self.storage.toggle_pin(c1.id))
        self.assertFalse(self.storage.get(c1.id).pinned)  # type: ignore[union-attr]
        self.assertFalse(self.storage.toggle_pin(999999))

        # Set alias and search by alias
        self.storage.set_alias(c1.id, "mint-homepage")
        alias_hits = self.storage.search("mint-homepage")
        self.assertEqual([i.id for i in alias_hits], [c1.id])

        # Update text re-detects type and updates FTS5 index
        updated = self.storage.update_text(c2.id, "#2EB398")
        assert updated is not None
        self.assertEqual(updated.text, "#2EB398")
        self.assertEqual(updated.content_type, ContentType.COLOR)
        self.assertEqual([i.id for i in self.storage.search("Second")], [])
        self.assertEqual([i.id for i in self.storage.search("#2EB398")], [c2.id])

        # Delete
        self.assertTrue(self.storage.delete(c2.id))
        self.assertFalse(self.storage.delete(c2.id))
        self.assertEqual(self.storage.count(), 1)

    def test_deduplication_bumps_timestamp_and_refreshes_source(self) -> None:
        c1 = self.storage.add_clip(
            text="repeated snippet",
            source_app="Firefox",
            source_wm_class="firefox",
            source_icon="firefox",
        )
        c2 = self.storage.add_clip(text="intervening clip", source_app="Terminal")
        assert c1 is not None and c2 is not None

        c1_again = self.storage.add_clip(
            text="repeated snippet",
            source_app="VS Code",
            source_wm_class="code",
            source_icon="visual-studio-code",
            deduplicate=True,
        )
        assert c1_again is not None
        self.assertEqual(c1_again.id, c1.id)
        self.assertEqual(c1_again.source_app, "VS Code")
        self.assertEqual(c1_again.source_wm_class, "code")
        self.assertEqual(c1_again.source_icon, "visual-studio-code")
        self.assertGreater(c1_again.updated_at, c2.updated_at)
        self.assertEqual(self.storage.count(), 2)
        self.assertEqual([i.id for i in self.storage.search()], [c1.id, c2.id])

        # deduplicate=False creates a new row
        c3 = self.storage.add_clip(text="repeated snippet", deduplicate=False)
        assert c3 is not None
        self.assertNotEqual(c3.id, c1.id)
        self.assertEqual(self.storage.count(), 3)

    def test_image_blob_storage_dimensions_and_cleanup(self) -> None:
        png1 = _make_png(32, 20, (46, 179, 152))
        png2 = _make_png(16, 16, (255, 100, 50))

        img1 = self.storage.add_clip(text="", image_bytes=png1, source_app="Screenshot")
        assert img1 is not None
        self.assertEqual(img1.content_type, ContentType.IMAGE)
        self.assertEqual(img1.image_width, 32)
        self.assertEqual(img1.image_height, 20)
        self.assertEqual(img1.byte_size, len(png1))
        self.assertIsNotNone(img1.image_path)
        assert img1.image_path is not None
        blob1 = Path(img1.image_path)
        self.assertTrue(blob1.exists())
        self.assertEqual(blob1.read_bytes(), png1)

        # Second clip referencing the same blob (deduplicate=False)
        img1_dup = self.storage.add_clip(text="", image_bytes=png1, deduplicate=False)
        assert img1_dup is not None
        self.assertEqual(img1_dup.image_path, img1.image_path)

        # Deleting first row must preserve blob because second row still references it
        self.assertTrue(self.storage.delete(img1.id))
        self.assertTrue(blob1.exists())

        # Deleting second row removes orphaned blob
        self.assertTrue(self.storage.delete(img1_dup.id))
        self.assertFalse(blob1.exists())

        # clear_unpinned preserves pinned image blob and deletes unpinned image blob
        pinned_img = self.storage.add_clip(text="", image_bytes=png1)
        unpinned_img = self.storage.add_clip(text="", image_bytes=png2)
        assert pinned_img is not None and unpinned_img is not None
        self.storage.toggle_pin(pinned_img.id)

        removed = self.storage.clear_unpinned()
        self.assertEqual(removed, 1)
        self.assertTrue(Path(pinned_img.image_path).exists())  # type: ignore[arg-type]
        self.assertFalse(Path(unpinned_img.image_path).exists())  # type: ignore[arg-type]

    def test_pruning_preserves_pinned_and_cleans_blobs(self) -> None:
        png_old = _make_png(10, 10, (1, 2, 3))
        png_pinned = _make_png(12, 12, (4, 5, 6))

        pinned_clip = self.storage.add_clip(text="", image_bytes=png_pinned, max_history=3)
        assert pinned_clip is not None
        self.storage.toggle_pin(pinned_clip.id)

        old_img = self.storage.add_clip(text="", image_bytes=png_old, max_history=3)
        assert old_img is not None
        old_blob = Path(old_img.image_path)  # type: ignore[arg-type]
        self.assertTrue(old_blob.exists())

        for i in range(4):
            self.storage.add_clip(text=f"recent clip {i}", max_history=3)

        # Pinned clip + 3 newest unpinned clips remain
        self.assertEqual(self.storage.count(), 4)
        self.assertIsNotNone(self.storage.get(pinned_clip.id))
        self.assertTrue(Path(pinned_clip.image_path).exists())  # type: ignore[arg-type]
        self.assertIsNone(self.storage.get(old_img.id))
        self.assertFalse(old_blob.exists())

    def test_inline_operators_and_fts5_punctuation_safety(self) -> None:
        c_cpp = self.storage.add_clip(
            text="Modern C++20 std::vector<int> guide",
            source_app="VS Code",
            source_wm_class="code",
        )
        c_color = self.storage.add_clip(text="#2EB398", source_app="GIMP")
        c_url = self.storage.add_clip(
            text="https://github.com/linuxmint/cinnamon",
            source_app="Firefox",
        )
        c_quote = self.storage.add_clip(
            text='echo "hello/world" --flag -v 100% foo:bar',
            source_app="Terminal",
        )
        c_img = self.storage.add_clip(
            text="",
            image_bytes=_make_png(8, 8),
            source_app="Screenshot",
        )
        c_files = self.storage.add_clip(
            text="",
            uris=["file:///home/user/project/README.md"],
            source_app="Nemo",
        )
        assert all([c_cpp, c_color, c_url, c_quote, c_img, c_files])
        assert c_cpp and c_color and c_url and c_quote and c_img and c_files

        self.storage.toggle_pin(c_url.id)

        # Inline operators
        self.assertEqual([i.id for i in self.storage.search("is:pinned")], [c_url.id])
        self.assertEqual([i.id for i in self.storage.search("type:img")], [c_img.id])
        self.assertEqual([i.id for i in self.storage.search("type:image")], [c_img.id])
        self.assertEqual([i.id for i in self.storage.search("type:color")], [c_color.id])
        self.assertEqual([i.id for i in self.storage.search("type:url")], [c_url.id])
        self.assertEqual([i.id for i in self.storage.search("type:file")], [c_files.id])
        self.assertEqual([i.id for i in self.storage.search("type:files")], [c_files.id])
        self.assertEqual([i.id for i in self.storage.search('app:"VS Code"')], [c_cpp.id])
        self.assertEqual([i.id for i in self.storage.search("app:firefox cinnamon")], [c_url.id])

        # Punctuation edge cases must NEVER crash and must return accurate results
        self.assertEqual([i.id for i in self.storage.search("C++")], [c_cpp.id])
        self.assertEqual([i.id for i in self.storage.search("std::vector")], [c_cpp.id])
        self.assertEqual([i.id for i in self.storage.search("#2EB398")], [c_color.id])
        self.assertEqual([i.id for i in self.storage.search("#")], [c_color.id])
        self.assertEqual([i.id for i in self.storage.search('"')], [c_quote.id])
        self.assertEqual([i.id for i in self.storage.search("foo:bar")], [c_quote.id])
        self.assertEqual([i.id for i in self.storage.search("--flag")], [c_quote.id])
        self.assertEqual([i.id for i in self.storage.search("hello/world")], [c_quote.id])
        self.assertEqual([i.id for i in self.storage.search("100%")], [c_quote.id])

        # Torture queries with tricky FTS5 metacharacters & keywords
        for tricky in [
            ":",
            "/",
            "-",
            "---",
            "*",
            "^",
            "()",
            "AND OR NOT NEAR",
            'unbalanced "quote',
            "text:foo",
            "[]{}<>",
            "\\",
        ]:
            result = self.storage.search(tricky)
            self.assertIsInstance(result, list)

    def test_search_latency_1000_clips(self) -> None:
        # Insert 1,000 clips directly via add_clip with generous max_history
        for i in range(1000):
            if i % 25 == 0:
                txt = f"def python_helper_{i}(x):\n    return x * {i}"
            else:
                txt = f"Clipboard note number {i} for general workflow testing in Linux Mint"
            self.storage.add_clip(
                text=txt,
                source_app="Terminal" if i % 2 == 0 else "Firefox",
                deduplicate=False,
                max_history=2000,
            )

        self.assertEqual(self.storage.count(), 1000)

        # Warm up and measure search latency
        self.storage.search("python")
        t0 = time.perf_counter()
        results = self.storage.search("python", limit=100)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertEqual(len(results), 40)
        self.assertLess(
            elapsed_ms,
            20.0,
            f"FTS5 search over 1,000 clips took {elapsed_ms:.2f}ms (budget: <20ms)",
        )

        # Verify SQLite FTS5 internal integrity check passes
        self.storage._conn.execute(
            "INSERT INTO clips_fts(clips_fts) VALUES('integrity-check')"
        )

    def test_top_level_package_exports(self) -> None:
        self.assertTrue(hasattr(xmint, "__version__"))
        self.assertIs(xmint.ClipStorage, ClipStorage)
        self.assertIs(xmint.ClipItem, ClipItem)
        self.assertIs(xmint.ContentType, ContentType)
        self.assertIs(xmint.Config, Config)


if __name__ == "__main__":
    unittest.main()
