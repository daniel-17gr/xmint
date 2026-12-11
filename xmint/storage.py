"""SQLite + FTS5 persistent clipboard storage for xmint."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import tempfile
import threading
import time
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

from xmint.detector import detect_content_type
from xmint.models import ClipItem, ContentType

DEFAULT_DATA_DIR = Path.home() / ".local/share/xmint"
DEFAULT_DB_PATH = DEFAULT_DATA_DIR / "clipboard.db"
DEFAULT_BLOBS_DIR = DEFAULT_DATA_DIR / "blobs"

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_TYPE_ALIASES: Dict[str, ContentType] = {
    "img": ContentType.IMAGE,
    "image": ContentType.IMAGE,
    "images": ContentType.IMAGE,
    "url": ContentType.URL,
    "urls": ContentType.URL,
    "link": ContentType.URL,
    "links": ContentType.URL,
    "color": ContentType.COLOR,
    "colors": ContentType.COLOR,
    "colour": ContentType.COLOR,
    "file": ContentType.FILES,
    "files": ContentType.FILES,
    "path": ContentType.FILES,
    "paths": ContentType.FILES,
    "code": ContentType.CODE,
    "text": ContentType.TEXT,
    "txt": ContentType.TEXT,
    "plain": ContentType.TEXT,
    "html": ContentType.HTML,
    "rich": ContentType.HTML,
}

_QUERY_TOKEN_RE = re.compile(r'app:(?:"([^"]+)"|\'([^\']+)\')|(\S+)', re.IGNORECASE)
_FTS_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_PURE_WORD_RE = re.compile(r"^[^\W_]+$", re.UNICODE)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS clips (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    content_hash    TEXT NOT NULL,
    content_type    TEXT NOT NULL,
    text            TEXT NOT NULL DEFAULT '',
    html            TEXT,
    image_path      TEXT,
    image_width     INTEGER NOT NULL DEFAULT 0,
    image_height    INTEGER NOT NULL DEFAULT 0,
    byte_size       INTEGER NOT NULL DEFAULT 0,
    uris_json       TEXT NOT NULL DEFAULT '[]',
    source_app      TEXT NOT NULL DEFAULT '',
    source_wm_class TEXT NOT NULL DEFAULT '',
    source_icon     TEXT NOT NULL DEFAULT '',
    pinned          INTEGER NOT NULL DEFAULT 0,
    alias           TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    use_count       INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_clips_updated_at
    ON clips(updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_clips_content_hash
    ON clips(content_hash);
CREATE INDEX IF NOT EXISTS idx_clips_content_type
    ON clips(content_type, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_clips_pinned
    ON clips(pinned, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_clips_image_path
    ON clips(image_path) WHERE image_path IS NOT NULL;

CREATE VIRTUAL TABLE IF NOT EXISTS clips_fts USING fts5(
    text,
    alias,
    source_app,
    content='clips',
    content_rowid='id',
    tokenize='unicode61 remove_diacritics 2',
    prefix='2 3'
);

CREATE TRIGGER IF NOT EXISTS clips_ai AFTER INSERT ON clips BEGIN
    INSERT INTO clips_fts(rowid, text, alias, source_app)
    VALUES (new.id, new.text, new.alias, new.source_app);
END;

CREATE TRIGGER IF NOT EXISTS clips_ad AFTER DELETE ON clips BEGIN
    INSERT INTO clips_fts(clips_fts, rowid, text, alias, source_app)
    VALUES ('delete', old.id, old.text, old.alias, old.source_app);
END;

CREATE TRIGGER IF NOT EXISTS clips_au AFTER UPDATE OF text, alias, source_app ON clips BEGIN
    INSERT INTO clips_fts(clips_fts, rowid, text, alias, source_app)
    VALUES ('delete', old.id, old.text, old.alias, old.source_app);
    INSERT INTO clips_fts(rowid, text, alias, source_app)
    VALUES (new.id, new.text, new.alias, new.source_app);
END;
"""

_CLIP_COLUMNS = (
    "c.id, c.content_hash, c.content_type, c.text, c.html, c.image_path, "
    "c.image_width, c.image_height, c.byte_size, c.uris_json, c.source_app, "
    "c.source_wm_class, c.source_icon, c.pinned, c.alias, c.created_at, "
    "c.updated_at, c.use_count"
)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _uri_to_display_path(uri: str) -> str:
    parsed = urlparse(uri)
    if parsed.scheme == "file":
        return unquote(parsed.path)
    return uri


def _probe_image_dimensions(image_bytes: bytes) -> Tuple[int, int]:
    """Return (width, height) from PNG header or PIL fallback, or (0, 0)."""
    if (
        len(image_bytes) >= 24
        and image_bytes[:8] == _PNG_SIGNATURE
        and image_bytes[12:16] == b"IHDR"
    ):
        try:
            w, h = struct.unpack(">II", image_bytes[16:24])
            return int(w), int(h)
        except struct.error:
            pass

    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(image_bytes)) as img:
            w, h = img.size
            return int(w), int(h)
    except Exception:
        return 0, 0


def _compute_text_hash(text: str) -> str:
    return hashlib.sha256(("text:" + text).encode("utf-8")).hexdigest()


def _compute_files_hash(uris: Sequence[str]) -> str:
    return hashlib.sha256(("files:" + "\n".join(uris)).encode("utf-8")).hexdigest()


def _compute_image_hash(image_bytes: bytes) -> str:
    return hashlib.sha256(b"image:" + image_bytes).hexdigest()


def _row_to_clip(row: sqlite3.Row) -> ClipItem:
    raw_uris = row[9]
    if not raw_uris or raw_uris == "[]":
        uris = []
    else:
        try:
            parsed = json.loads(raw_uris)
            uris = [str(u) for u in parsed] if isinstance(parsed, list) else []
        except (ValueError, TypeError):
            uris = []

    return ClipItem(
        id=int(row[0]),
        content_hash=row[1],
        content_type=ContentType(row[2]),
        text=row[3],
        html=row[4],
        image_path=row[5],
        image_width=int(row[6]),
        image_height=int(row[7]),
        byte_size=int(row[8]),
        uris=uris,
        source_app=row[10],
        source_wm_class=row[11],
        source_icon=row[12],
        pinned=bool(row[13]),
        alias=row[14],
        created_at=float(row[15]),
        updated_at=float(row[16]),
        use_count=int(row[17]),
    )


def _parse_search_query(
    query: str,
) -> Tuple[bool, Optional[ContentType], bool, List[str], List[str]]:
    """Parse inline search operators from query string.

    Returns (is_pinned, parsed_type, type_conflict, app_filters, free_terms).
    """
    is_pinned = False
    parsed_type: Optional[ContentType] = None
    type_conflict = False
    app_filters: List[str] = []
    free_terms: List[str] = []

    for match in _QUERY_TOKEN_RE.finditer(query or ""):
        quoted_app = match.group(1) or match.group(2)
        if quoted_app is not None:
            cleaned = quoted_app.strip()
            if cleaned:
                app_filters.append(cleaned)
            continue

        token = match.group(3)
        if not token:
            continue
        low = token.lower()

        if low == "is:pinned":
            is_pinned = True
            continue

        if low.startswith("type:"):
            raw_type = low[5:]
            mapped = _TYPE_ALIASES.get(raw_type)
            if mapped is not None:
                if parsed_type is not None and parsed_type != mapped:
                    type_conflict = True
                parsed_type = mapped
                continue

        if low.startswith("app:") and len(token) > 4:
            app_val = token[4:].strip()
            if app_val:
                app_filters.append(app_val)
                continue

        free_terms.append(token)

    return is_pinned, parsed_type, type_conflict, app_filters, free_terms


class ClipStorage:
    """Thread-safe SQLite + FTS5 storage backend for clipboard history."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        blobs_dir: Optional[Path] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._closed = False
        self._last_ts: float = 0.0
        self._temp_blobs_dir = False

        if db_path is None:
            self.db_path = DEFAULT_DB_PATH
        else:
            self.db_path = Path(db_path)

        is_memory = str(self.db_path) == ":memory:"
        if not is_memory:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        if blobs_dir is not None:
            self.blobs_dir = Path(blobs_dir)
        elif not is_memory:
            self.blobs_dir = self.db_path.parent / "blobs"
        else:
            self.blobs_dir = Path(tempfile.mkdtemp(prefix="xmint_blobs_"))
            self._temp_blobs_dir = True

        self.blobs_dir.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
        )
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA temp_store = MEMORY")
            self._conn.execute("PRAGMA cache_size = -16000")
            self._conn.execute("PRAGMA busy_timeout = 5000")
            self._conn.executescript(_SCHEMA_SQL)
            row = self._conn.execute("SELECT MAX(updated_at) FROM clips").fetchone()
            if row and row[0] is not None:
                self._last_ts = float(row[0])

    def _now(self) -> float:
        now = time.time()
        if now <= self._last_ts:
            now = self._last_ts + 1e-5
        self._last_ts = now
        return now

    def _write_blob(self, content_hash: str, image_bytes: bytes) -> str:
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        blob_path = self.blobs_dir / f"{content_hash}.png"
        if blob_path.exists():
            return str(blob_path)

        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(self.blobs_dir),
                prefix=f".{content_hash}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(image_bytes)
                handle.flush()
            os.replace(tmp_path, blob_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        return str(blob_path)

    def _cleanup_orphaned_blobs_locked(self, candidate_paths: Iterable[Optional[str]]) -> None:
        unique_paths = {p for p in candidate_paths if p}
        if not unique_paths:
            return
        blobs_root = self.blobs_dir.resolve()
        for path_str in unique_paths:
            row = self._conn.execute(
                "SELECT 1 FROM clips WHERE image_path = ? LIMIT 1",
                (path_str,),
            ).fetchone()
            if row is not None:
                continue
            try:
                p = Path(path_str).resolve()
                if p.parent == blobs_root:
                    p.unlink(missing_ok=True)
            except OSError:
                pass

    def _prune_locked(self, max_history: int) -> None:
        if max_history <= 0:
            return
        rows = self._conn.execute(
            """
            SELECT id, image_path FROM clips
            WHERE pinned = 0
            ORDER BY updated_at DESC, id DESC
            LIMIT -1 OFFSET ?
            """,
            (max_history,),
        ).fetchall()
        if not rows:
            return

        ids = [r[0] for r in rows]
        blobs = [r[1] for r in rows if r[1]]
        placeholders = ",".join("?" for _ in ids)
        self._conn.execute(f"DELETE FROM clips WHERE id IN ({placeholders})", ids)
        self._cleanup_orphaned_blobs_locked(blobs)

    def add_clip(
        self,
        *,
        text: str = "",
        content_type: Optional[ContentType] = None,
        html: Optional[str] = None,
        image_bytes: Optional[bytes] = None,
        image_width: int = 0,
        image_height: int = 0,
        uris: Optional[List[str]] = None,
        source_app: str = "",
        source_wm_class: str = "",
        source_icon: str = "",
        deduplicate: bool = True,
        max_history: int = 500,
    ) -> Optional[ClipItem]:
        """Store a new clipboard entry, deduplicating and pruning as configured."""
        raw_text = text or ""
        uris_list = [u.strip() for u in (uris or []) if isinstance(u, str) and u.strip()]
        has_image = bool(image_bytes)
        has_uris = bool(uris_list)
        has_html = bool(html and html.strip())

        if not has_image and not has_uris and not raw_text.strip():
            return None

        if has_uris and not raw_text.strip():
            raw_text = "\n".join(_uri_to_display_path(u) for u in uris_list)

        if content_type is None:
            resolved_type = detect_content_type(
                raw_text,
                has_image=has_image,
                has_uris=has_uris,
                has_html=has_html,
            )
        else:
            resolved_type = (
                content_type
                if isinstance(content_type, ContentType)
                else ContentType(content_type)
            )

        image_path: Optional[str] = None
        if has_image:
            assert image_bytes is not None
            content_hash = _compute_image_hash(image_bytes)
            if image_width <= 0 or image_height <= 0:
                probed_w, probed_h = _probe_image_dimensions(image_bytes)
                if image_width <= 0:
                    image_width = probed_w
                if image_height <= 0:
                    image_height = probed_h
            byte_size = len(image_bytes)
        elif has_uris:
            content_hash = _compute_files_hash(uris_list)
            byte_size = len(raw_text.encode("utf-8"))
        else:
            content_hash = _compute_text_hash(raw_text)
            byte_size = len(raw_text.encode("utf-8"))

        uris_json = json.dumps(uris_list, ensure_ascii=False)

        with self._lock:
            now = self._now()

            if deduplicate:
                existing = self._conn.execute(
                    f"SELECT {_CLIP_COLUMNS} FROM clips c "
                    "WHERE c.content_hash = ? "
                    "ORDER BY c.updated_at DESC, c.id DESC LIMIT 1",
                    (content_hash,),
                ).fetchone()
                if existing is not None:
                    clip = _row_to_clip(existing)
                    new_app = source_app if source_app else clip.source_app
                    new_wm = source_wm_class if source_wm_class else clip.source_wm_class
                    new_icon = source_icon if source_icon else clip.source_icon
                    new_html = html if html is not None else clip.html

                    if has_image and image_bytes is not None and not clip.image_path:
                        image_path = self._write_blob(content_hash, image_bytes)
                    else:
                        image_path = clip.image_path

                    with self._conn:
                        self._conn.execute(
                            """
                            UPDATE clips
                            SET updated_at = ?,
                                source_app = ?,
                                source_wm_class = ?,
                                source_icon = ?,
                                html = ?,
                                image_path = ?
                            WHERE id = ?
                            """,
                            (now, new_app, new_wm, new_icon, new_html, image_path, clip.id),
                        )
                        self._prune_locked(max_history)
                    return self.get(clip.id)

            if has_image and image_bytes is not None:
                image_path = self._write_blob(content_hash, image_bytes)

            with self._conn:
                cursor = self._conn.execute(
                    """
                    INSERT INTO clips (
                        content_hash, content_type, text, html, image_path,
                        image_width, image_height, byte_size, uris_json,
                        source_app, source_wm_class, source_icon,
                        pinned, alias, created_at, updated_at, use_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?, ?, 0)
                    """,
                    (
                        content_hash,
                        resolved_type.value,
                        raw_text,
                        html,
                        image_path,
                        int(image_width),
                        int(image_height),
                        int(byte_size),
                        uris_json,
                        source_app,
                        source_wm_class,
                        source_icon,
                        now,
                        now,
                    ),
                )
                clip_id = int(cursor.lastrowid)
                self._prune_locked(max_history)

            return self.get(clip_id)

    def _run_search_query(
        self,
        *,
        where_clauses: List[str],
        params: List[object],
        fts_expr: Optional[str],
        like_terms: List[str],
        limit: int,
        offset: int,
    ) -> List[ClipItem]:
        clauses = list(where_clauses)
        query_params = list(params)

        if fts_expr:
            from_sql = "FROM clips c JOIN clips_fts ON clips_fts.rowid = c.id"
            clauses.append("clips_fts MATCH ?")
            query_params.append(fts_expr)
        else:
            from_sql = "FROM clips c"

        for term in like_terms:
            pattern = f"%{_escape_like(term.lower())}%"
            clauses.append(
                "(LOWER(c.text) LIKE ? ESCAPE '\\' "
                "OR LOWER(c.alias) LIKE ? ESCAPE '\\' "
                "OR LOWER(c.source_app) LIKE ? ESCAPE '\\')"
            )
            query_params.extend([pattern, pattern, pattern])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT {_CLIP_COLUMNS} {from_sql} "
            f"{where_sql} "
            "ORDER BY c.updated_at DESC, c.id DESC "
            "LIMIT ? OFFSET ?"
        )
        query_params.extend([max(0, int(limit)), max(0, int(offset))])
        rows = self._conn.execute(sql, query_params).fetchall()
        return [_row_to_clip(r) for r in rows]

    def search(
        self,
        query: str = "",
        *,
        content_type: Optional[ContentType] = None,
        pinned_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> List[ClipItem]:
        """Search clipboard items with inline operators and safe FTS5 prefix matching."""
        q_pinned, q_type, type_conflict, app_filters, free_terms = _parse_search_query(query)

        if type_conflict:
            return []

        effective_pinned = pinned_only or q_pinned

        if content_type is not None and not isinstance(content_type, ContentType):
            content_type = ContentType(content_type)

        if content_type is not None and q_type is not None and content_type != q_type:
            return []
        effective_type = content_type or q_type

        where_clauses: List[str] = []
        params: List[object] = []

        if effective_pinned:
            where_clauses.append("c.pinned = 1")
        if effective_type is not None:
            where_clauses.append("c.content_type = ?")
            params.append(effective_type.value)
        for app_sub in app_filters:
            pattern = f"%{_escape_like(app_sub.lower())}%"
            where_clauses.append(
                "(LOWER(c.source_app) LIKE ? ESCAPE '\\' "
                "OR LOWER(c.source_wm_class) LIKE ? ESCAPE '\\')"
            )
            params.extend([pattern, pattern])

        fts_tokens: List[str] = []
        punct_terms: List[str] = []
        for term in free_terms:
            words = _FTS_WORD_RE.findall(term)
            fts_tokens.extend(words)
            if not _PURE_WORD_RE.match(term):
                punct_terms.append(term)

        # Deduplicate FTS tokens preserving order while keeping expression compact.
        unique_fts_tokens = list(dict.fromkeys(fts_tokens))
        fts_expr = (
            " ".join(f'"{tok}"*' for tok in unique_fts_tokens)
            if unique_fts_tokens
            else None
        )

        with self._lock:
            if not free_terms:
                return self._run_search_query(
                    where_clauses=where_clauses,
                    params=params,
                    fts_expr=None,
                    like_terms=[],
                    limit=limit,
                    offset=offset,
                )

            if fts_expr:
                try:
                    results = self._run_search_query(
                        where_clauses=where_clauses,
                        params=params,
                        fts_expr=fts_expr,
                        like_terms=punct_terms,
                        limit=limit,
                        offset=offset,
                    )
                    if results or not punct_terms:
                        return results
                except sqlite3.OperationalError:
                    pass

            # Fallback to safe LIKE matching for punctuation-only or mid-word queries.
            return self._run_search_query(
                where_clauses=where_clauses,
                params=params,
                fts_expr=None,
                like_terms=free_terms,
                limit=limit,
                offset=offset,
            )

    def get(self, clip_id: int) -> Optional[ClipItem]:
        """Fetch a single clip by ID."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_CLIP_COLUMNS} FROM clips c WHERE c.id = ?",
                (int(clip_id),),
            ).fetchone()
            return _row_to_clip(row) if row is not None else None

    def toggle_pin(self, clip_id: int) -> bool:
        """Toggle the pinned state of a clip and return its new state."""
        with self._lock:
            row = self._conn.execute(
                "SELECT pinned FROM clips WHERE id = ?",
                (int(clip_id),),
            ).fetchone()
            if row is None:
                return False
            new_state = 0 if row[0] else 1
            with self._conn:
                self._conn.execute(
                    "UPDATE clips SET pinned = ? WHERE id = ?",
                    (new_state, int(clip_id)),
                )
            return bool(new_state)

    def update_text(self, clip_id: int, new_text: str) -> Optional[ClipItem]:
        """Update the text of an existing clip and re-index it for search."""
        with self._lock:
            existing = self.get(clip_id)
            if existing is None:
                return None

            if existing.content_type in (ContentType.IMAGE, ContentType.FILES):
                with self._conn:
                    self._conn.execute(
                        "UPDATE clips SET text = ? WHERE id = ?",
                        (new_text, int(clip_id)),
                    )
            else:
                new_hash = _compute_text_hash(new_text)
                new_type = detect_content_type(
                    new_text,
                    has_image=False,
                    has_uris=False,
                    has_html=False,
                )
                new_size = len(new_text.encode("utf-8"))
                with self._conn:
                    self._conn.execute(
                        """
                        UPDATE clips
                        SET text = ?,
                            html = NULL,
                            content_hash = ?,
                            content_type = ?,
                            byte_size = ?
                        WHERE id = ?
                        """,
                        (
                            new_text,
                            new_hash,
                            new_type.value,
                            new_size,
                            int(clip_id),
                        ),
                    )
            return self.get(clip_id)

    def set_alias(self, clip_id: int, alias: str) -> None:
        """Set or clear a searchable alias for a clip."""
        cleaned = (alias or "").strip()
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "UPDATE clips SET alias = ? WHERE id = ?",
                    (cleaned, int(clip_id)),
                )

    def touch(self, clip_id: int) -> None:
        """Bump a clip's recency timestamp and increment its use counter."""
        with self._lock:
            now = self._now()
            with self._conn:
                self._conn.execute(
                    "UPDATE clips SET updated_at = ?, use_count = use_count + 1 WHERE id = ?",
                    (now, int(clip_id)),
                )

    def delete(self, clip_id: int) -> bool:
        """Delete a clip by ID and clean up its image blob if unreferenced."""
        with self._lock:
            row = self._conn.execute(
                "SELECT image_path FROM clips WHERE id = ?",
                (int(clip_id),),
            ).fetchone()
            if row is None:
                return False
            image_path = row[0]
            with self._conn:
                self._conn.execute("DELETE FROM clips WHERE id = ?", (int(clip_id),))
                self._cleanup_orphaned_blobs_locked([image_path])
            return True

    def clear_unpinned(self) -> int:
        """Delete all unpinned clips and clean up orphaned image blobs."""
        with self._lock:
            blob_rows = self._conn.execute(
                "SELECT DISTINCT image_path FROM clips WHERE pinned = 0 AND image_path IS NOT NULL"
            ).fetchall()
            candidate_blobs = [r[0] for r in blob_rows]
            with self._conn:
                cursor = self._conn.execute("DELETE FROM clips WHERE pinned = 0")
                deleted = int(cursor.rowcount)
                self._cleanup_orphaned_blobs_locked(candidate_blobs)
            return deleted

    def count(self) -> int:
        """Return the total number of stored clips."""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM clips").fetchone()
            return int(row[0]) if row else 0

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True

    def __enter__(self) -> "ClipStorage":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()
