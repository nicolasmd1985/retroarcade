"""SQLite + FTS5 database layer with 1G1R support and Internet Archive collection index cache."""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from retrovault.data.models import FilterMode, GameEntry, SystemCounts

logger = logging.getLogger("retrovault.database")

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    system_id TEXT NOT NULL,
    title TEXT NOT NULL,
    clean_title TEXT NOT NULL,
    canonical_title TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL,
    extension TEXT NOT NULL,
    source_id TEXT NOT NULL,
    download_url TEXT NOT NULL,
    region TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    crc32 TEXT NOT NULL DEFAULT '',
    md5 TEXT NOT NULL DEFAULT '',
    sha1 TEXT NOT NULL DEFAULT '',
    is_primary_1g1r INTEGER NOT NULL DEFAULT 1,
    is_non_retail INTEGER NOT NULL DEFAULT 0,
    genre TEXT NOT NULL DEFAULT '',
    local_path TEXT,
    local_size_bytes INTEGER NOT NULL DEFAULT 0,
    is_favorite INTEGER NOT NULL DEFAULT 0,
    boxart_path TEXT,
    play_count INTEGER NOT NULL DEFAULT 0,
    last_played TEXT,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(system_id, clean_title)
);

CREATE INDEX IF NOT EXISTS idx_games_system ON games(system_id);
CREATE INDEX IF NOT EXISTS idx_games_downloaded ON games(system_id, local_path);
CREATE INDEX IF NOT EXISTS idx_games_favorite ON games(system_id, is_favorite);

CREATE VIRTUAL TABLE IF NOT EXISTS games_fts USING fts5(
    title,
    clean_title,
    system_id,
    region,
    description,
    content='games',
    content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS games_ai AFTER INSERT ON games BEGIN
    INSERT INTO games_fts(rowid, title, clean_title, system_id, region, description)
    VALUES (new.id, new.title, new.clean_title, new.system_id, new.region, new.description);
END;

CREATE TRIGGER IF NOT EXISTS games_ad AFTER DELETE ON games BEGIN
    INSERT INTO games_fts(games_fts, rowid, title, clean_title, system_id, region, description)
    VALUES ('delete', old.id, old.title, old.clean_title, old.system_id, old.region, old.description);
END;

CREATE TRIGGER IF NOT EXISTS games_au AFTER UPDATE ON games BEGIN
    INSERT INTO games_fts(games_fts, rowid, title, clean_title, system_id, region, description)
    VALUES ('delete', old.id, old.title, old.clean_title, old.system_id, old.region, old.description);
    INSERT INTO games_fts(rowid, title, clean_title, system_id, region, description)
    VALUES (new.id, new.title, new.clean_title, new.system_id, new.region, new.description);
END;

CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS archive_collections (
    identifier TEXT PRIMARY KEY,
    system_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL,
    file_count INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_archive_collections_sys ON archive_collections(system_id);

CREATE TABLE IF NOT EXISTS archive_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identifier TEXT NOT NULL,
    system_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    clean_name TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    extension TEXT NOT NULL,
    download_url TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    crc32 TEXT NOT NULL DEFAULT '',
    md5 TEXT NOT NULL DEFAULT '',
    sha1 TEXT NOT NULL DEFAULT '',
    is_private INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY(identifier) REFERENCES archive_collections(identifier) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_archive_files_sys_canon ON archive_files(system_id, canonical_name);
CREATE INDEX IF NOT EXISTS idx_archive_files_sys_clean ON archive_files(system_id, clean_name);
CREATE INDEX IF NOT EXISTS idx_archive_files_crc ON archive_files(crc32);
CREATE INDEX IF NOT EXISTS idx_archive_files_md5 ON archive_files(md5);
CREATE INDEX IF NOT EXISTS idx_archive_files_sha1 ON archive_files(sha1);
"""

_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("canonical_title", "TEXT NOT NULL DEFAULT ''"),
    ("crc32", "TEXT NOT NULL DEFAULT ''"),
    ("md5", "TEXT NOT NULL DEFAULT ''"),
    ("sha1", "TEXT NOT NULL DEFAULT ''"),
    ("is_primary_1g1r", "INTEGER NOT NULL DEFAULT 1"),
    ("is_non_retail", "INTEGER NOT NULL DEFAULT 0"),
    ("genre", "TEXT NOT NULL DEFAULT ''"),
)

_FTS_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)

_SELECT_GAME_COLS = """
    g.id, g.system_id, g.title, g.clean_title, g.canonical_title, g.filename, g.extension,
    g.source_id, g.download_url, g.region, g.size_bytes, g.description,
    g.crc32, g.md5, g.sha1, g.is_primary_1g1r, g.is_non_retail, g.genre,
    g.local_path, g.local_size_bytes, g.is_favorite, g.boxart_path,
    g.play_count, g.last_played
"""


@dataclass(frozen=True)
class CachedArchiveFile:
    """A cached file record from an Internet Archive collection."""

    identifier: str
    system_id: str
    filename: str
    clean_name: str
    canonical_name: str
    extension: str
    download_url: str
    size_bytes: int = 0
    crc32: str = ""
    md5: str = ""
    sha1: str = ""
    is_private: bool = False


def build_fts5_query(raw_query: str) -> str:
    """Convert arbitrary user text into a safe FTS5 prefix-match query."""
    tokens = _FTS_TOKEN_RE.findall(raw_query.strip())
    if not tokens:
        return ""
    return " AND ".join(f'"{tok}"*' for tok in tokens)


class Database:
    """Thread-safe wrapper around SQLite + FTS5 for RetroVault."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=20.0,
        )
        self._conn.row_factory = sqlite3.Row
        self.initialize()

    def initialize(self) -> None:
        """Create tables, FTS5 virtual table, triggers, and run non-destructive migrations."""
        with self._conn:
            self._conn.executescript(SCHEMA_SQL)
            existing_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(games)").fetchall()
            }
            for col_name, col_def in _MIGRATION_COLUMNS:
                if col_name not in existing_cols:
                    self._conn.execute(f"ALTER TABLE games ADD COLUMN {col_name} {col_def}")
            af_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(archive_files)").fetchall()
            }
            if "is_private" not in af_cols:
                self._conn.execute(
                    "ALTER TABLE archive_files ADD COLUMN is_private INTEGER NOT NULL DEFAULT 0"
                )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_games_1g1r "
                "ON games(system_id, is_primary_1g1r, is_non_retail)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_games_canonical ON games(system_id, canonical_title)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_games_genre ON games(system_id, genre)"
            )

    def close(self) -> None:
        self._conn.close()

    def total_games(self, only_1g1r: bool = False) -> int:
        if only_1g1r:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM games WHERE is_primary_1g1r = 1 AND is_non_retail = 0"
            ).fetchone()
        else:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM games").fetchone()
        return int(row["cnt"]) if row else 0

    def get_existing_extensions(self, system_id: str) -> dict[str, str]:
        """Return mapping clean_title -> extension for games already indexed in a system."""
        rows = self._conn.execute(
            "SELECT clean_title, extension FROM games WHERE system_id = ?",
            (system_id,),
        ).fetchall()
        return {str(r["clean_title"]): str(r["extension"]).lower() for r in rows}

    def count_games_by_source(self, source_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM games WHERE source_id = ?", (source_id,)
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def upsert_games(self, games: Iterable[GameEntry]) -> int:
        """Insert or update catalog entries while preserving local user state."""
        sql = """
        INSERT INTO games (
            system_id, title, clean_title, canonical_title, filename, extension, source_id,
            download_url, region, size_bytes, description,
            crc32, md5, sha1, is_primary_1g1r, is_non_retail, genre, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(system_id, clean_title) DO UPDATE SET
            title = excluded.title,
            canonical_title = CASE
                WHEN excluded.canonical_title != '' THEN excluded.canonical_title
                ELSE games.canonical_title
            END,
            filename = excluded.filename,
            extension = excluded.extension,
            source_id = excluded.source_id,
            download_url = CASE
                WHEN excluded.download_url != '' THEN excluded.download_url
                ELSE games.download_url
            END,
            region = CASE
                WHEN excluded.region != '' THEN excluded.region
                ELSE games.region
            END,
            size_bytes = CASE
                WHEN excluded.size_bytes > 0 THEN excluded.size_bytes
                ELSE games.size_bytes
            END,
            description = CASE
                WHEN excluded.description != '' THEN excluded.description
                ELSE games.description
            END,
            crc32 = CASE
                WHEN excluded.crc32 != '' THEN excluded.crc32
                ELSE games.crc32
            END,
            md5 = CASE
                WHEN excluded.md5 != '' THEN excluded.md5
                ELSE games.md5
            END,
            sha1 = CASE
                WHEN excluded.sha1 != '' THEN excluded.sha1
                ELSE games.sha1
            END,
            is_primary_1g1r = excluded.is_primary_1g1r,
            is_non_retail = excluded.is_non_retail,
            genre = CASE
                WHEN excluded.genre != '' THEN excluded.genre
                ELSE games.genre
            END,
            updated_at = excluded.updated_at
        """
        now = datetime.now(timezone.utc).isoformat()
        rows = [
            (
                g.system_id,
                g.title,
                g.clean_title,
                g.canonical_title or g.clean_title,
                g.filename,
                g.extension.lower(),
                g.source_id,
                g.download_url,
                g.region,
                int(g.size_bytes),
                g.description,
                g.crc32.lower(),
                g.md5.lower(),
                g.sha1.lower(),
                1 if g.is_primary_1g1r else 0,
                1 if g.is_non_retail else 0,
                g.genre,
                now,
            )
            for g in games
        ]
        if not rows:
            return 0
        with self._conn:
            self._conn.executemany(sql, rows)
        return len(rows)

    def query_games(
        self,
        system_id: str | None = None,
        filter_mode: FilterMode = FilterMode.ALL,
        search_query: str = "",
        only_1g1r: bool = False,
        genre: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[GameEntry]:
        """Search and filter games using FTS5 with optional 1G1R clean catalog mode and genre filter."""
        fts_expr = build_fts5_query(search_query)
        params: list[object] = []
        where_clauses: list[str] = []

        if fts_expr:
            from_sql = "FROM games g JOIN games_fts f ON g.id = f.rowid"
            where_clauses.append("games_fts MATCH ?")
            params.append(fts_expr)
            order_sql = "ORDER BY bm25(games_fts), g.title COLLATE NOCASE ASC"
        else:
            from_sql = "FROM games g"
            order_sql = "ORDER BY g.title COLLATE NOCASE ASC"

        if system_id and system_id != "all":
            where_clauses.append("g.system_id = ?")
            params.append(system_id)

        if genre:
            where_clauses.append("g.genre = ?")
            params.append(genre)

        if filter_mode == FilterMode.DOWNLOADED:
            where_clauses.append("g.local_path IS NOT NULL AND g.local_path != ''")
        elif filter_mode == FilterMode.FAVORITES:
            where_clauses.append("g.is_favorite = 1")
        elif only_1g1r:
            where_clauses.append("g.is_primary_1g1r = 1 AND g.is_non_retail = 0")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        limit_sql = ""
        if limit is not None:
            limit_sql = "LIMIT ? OFFSET ?"
            params.extend([int(limit), int(offset)])

        sql = f"""
        SELECT {_SELECT_GAME_COLS}
        {from_sql}
        {where_sql}
        {order_sql}
        {limit_sql}
        """
        cursor = self._conn.execute(sql, params)
        return [self._row_to_game(r) for r in cursor.fetchall()]

    def get_game(self, game_id: int) -> GameEntry | None:
        row = self._conn.execute(
            f"SELECT {_SELECT_GAME_COLS} FROM games g WHERE g.id = ?",
            (game_id,),
        ).fetchone()
        return self._row_to_game(row) if row else None

    def get_all_system_games(self, system_id: str) -> list[GameEntry]:
        rows = self._conn.execute(
            f"SELECT {_SELECT_GAME_COLS} FROM games g WHERE g.system_id = ?",
            (system_id,),
        ).fetchall()
        return [self._row_to_game(r) for r in rows]

    def apply_1g1r_updates(self, updates: list[tuple[str, int, int, int]]) -> None:
        """Batch-update (canonical_title, is_primary_1g1r, is_non_retail, id) without touching FTS5."""
        if not updates:
            return
        with self._conn:
            self._conn.executemany(
                "UPDATE games SET canonical_title = ?, is_primary_1g1r = ?, is_non_retail = ? "
                "WHERE id = ?",
                updates,
            )

    def set_download_url(
        self,
        game_id: int,
        url: str,
        filename: str | None = None,
        extension: str | None = None,
        size_bytes: int = 0,
    ) -> None:
        """Persist a resolved download URL and optional better filename/extension on a game."""
        with self._conn:
            if filename and extension:
                self._conn.execute(
                    """
                    UPDATE games
                    SET download_url = ?,
                        filename = ?,
                        extension = ?,
                        size_bytes = CASE WHEN ? > 0 THEN ? ELSE size_bytes END
                    WHERE id = ?
                    """,
                    (url, filename, extension.lower(), int(size_bytes), int(size_bytes), game_id),
                )
            else:
                self._conn.execute(
                    "UPDATE games SET download_url = ? WHERE id = ?",
                    (url, game_id),
                )

    def set_local_rom(self, game_id: int, local_path: Path | None, size_bytes: int = 0) -> None:
        """Record or clear the locally cached ROM file for a game."""
        path_str = str(local_path) if local_path else None
        actual_size = size_bytes
        if local_path and actual_size <= 0 and local_path.is_file():
            actual_size = local_path.stat().st_size
        with self._conn:
            self._conn.execute(
                "UPDATE games SET local_path = ?, local_size_bytes = ? WHERE id = ?",
                (path_str, int(actual_size if path_str else 0), game_id),
            )

    def set_favorite(self, game_id: int, is_favorite: bool) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE games SET is_favorite = ? WHERE id = ?",
                (1 if is_favorite else 0, game_id),
            )

    def toggle_favorite(self, game_id: int) -> bool:
        game = self.get_game(game_id)
        if not game:
            return False
        new_state = not game.is_favorite
        self.set_favorite(game_id, new_state)
        return new_state

    def set_boxart_path(self, game_id: int, boxart_path: Path | None) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE games SET boxart_path = ? WHERE id = ?",
                (str(boxart_path) if boxart_path else None, game_id),
            )

    def record_play(self, game_id: int) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._conn:
            self._conn.execute(
                "UPDATE games SET play_count = play_count + 1, last_played = ? WHERE id = ?",
                (now, game_id),
            )

    def get_system_counts(self, only_1g1r: bool = False) -> dict[str, SystemCounts]:
        """Return total, downloaded, favorite counts and disk usage grouped by system."""
        total_expr = (
            "SUM(CASE WHEN is_primary_1g1r = 1 AND is_non_retail = 0 THEN 1 ELSE 0 END)"
            if only_1g1r
            else "COUNT(*)"
        )
        rows = self._conn.execute(
            f"""
            SELECT
                system_id,
                {total_expr} AS total,
                SUM(CASE WHEN local_path IS NOT NULL AND local_path != '' THEN 1 ELSE 0 END) AS downloaded,
                SUM(CASE WHEN is_favorite = 1 THEN 1 ELSE 0 END) AS favorites,
                SUM(CASE WHEN local_path IS NOT NULL AND local_path != '' THEN local_size_bytes ELSE 0 END) AS cache_bytes
            FROM games
            GROUP BY system_id
            """
        ).fetchall()
        result: dict[str, SystemCounts] = {}
        for r in rows:
            result[r["system_id"]] = SystemCounts(
                system_id=r["system_id"],
                total=int(r["total"] or 0),
                downloaded=int(r["downloaded"] or 0),
                favorites=int(r["favorites"] or 0),
                cache_bytes=int(r["cache_bytes"] or 0),
            )
        return result

    def get_genre_counts(self, system_id: str, only_1g1r: bool = False) -> dict[str, int]:
        """Return per-genre game counts for a given system (used for PC genre sublist)."""
        extra_where = "AND is_primary_1g1r = 1 AND is_non_retail = 0" if only_1g1r else ""
        rows = self._conn.execute(
            f"""
            SELECT genre, COUNT(*) AS cnt
            FROM games
            WHERE system_id = ? AND genre != '' {extra_where}
            GROUP BY genre
            """,
            (system_id,),
        ).fetchall()
        return {str(r["genre"]): int(r["cnt"] or 0) for r in rows}

    def verify_local_files(self) -> int:
        """Clear stale local_path records whose files were removed from disk."""
        rows = self._conn.execute(
            "SELECT id, local_path FROM games WHERE local_path IS NOT NULL AND local_path != ''"
        ).fetchall()
        cleared = 0
        to_clear: list[tuple[int]] = []
        for row in rows:
            if not Path(row["local_path"]).is_file():
                to_clear.append((int(row["id"]),))
                cleared += 1
        if to_clear:
            with self._conn:
                self._conn.executemany(
                    "UPDATE games SET local_path = NULL, local_size_bytes = 0 WHERE id = ?",
                    to_clear,
                )
        return cleared

    def delete_games_by_source(self, source_id: str) -> int:
        """Remove non-downloaded catalog entries belonging to a source."""
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM games WHERE source_id = ? AND (local_path IS NULL OR local_path = '')",
                (source_id,),
            )
            return cur.rowcount

    # --- Internet Archive Collection Cache ---

    def has_cached_archive_collection(self, identifier: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM archive_collections WHERE identifier = ?", (identifier,)
        ).fetchone()
        return row is not None

    def get_cached_archive_identifiers(self, system_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT identifier FROM archive_collections WHERE system_id = ? ORDER BY fetched_at DESC",
            (system_id,),
        ).fetchall()
        return [str(r["identifier"]) for r in rows]

    def cache_archive_collection(
        self,
        identifier: str,
        system_id: str,
        title: str,
        files: list[CachedArchiveFile],
    ) -> int:
        """Store discovered Internet Archive collection file index in SQLite."""
        now = datetime.now(timezone.utc).isoformat()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO archive_collections(identifier, system_id, title, fetched_at, file_count)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(identifier) DO UPDATE SET
                    system_id = excluded.system_id,
                    title = excluded.title,
                    fetched_at = excluded.fetched_at,
                    file_count = excluded.file_count
                """,
                (identifier, system_id, title, now, len(files)),
            )
            self._conn.execute("DELETE FROM archive_files WHERE identifier = ?", (identifier,))
            if files:
                self._conn.executemany(
                    """
                    INSERT INTO archive_files(
                        identifier, system_id, filename, clean_name, canonical_name,
                        extension, download_url, size_bytes, crc32, md5, sha1, is_private
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            f.identifier,
                            f.system_id,
                            f.filename,
                            f.clean_name,
                            f.canonical_name,
                            f.extension.lower(),
                            f.download_url,
                            int(f.size_bytes),
                            f.crc32.lower(),
                            f.md5.lower(),
                            f.sha1.lower(),
                            1 if f.is_private else 0,
                        )
                        for f in files
                    ],
                )
        return len(files)

    def find_cached_archive_files(
        self,
        system_id: str,
        clean_name: str = "",
        canonical_name: str = "",
        filename: str = "",
        crc32: str = "",
        md5: str = "",
        sha1: str = "",
        exact_filename_only: bool = False,
        exclude_identifiers: set[str] | None = None,
    ) -> list[CachedArchiveFile]:
        """Lookup cached Internet Archive files by hash, exact filename (Arcade/FBNeo), or name."""
        excluded = exclude_identifiers or set()

        def _filter_rows(rows: list[sqlite3.Row]) -> list[CachedArchiveFile]:
            items = [self._row_to_archive_file(r) for r in rows]
            if excluded:
                items = [i for i in items if i.identifier not in excluded]
            # Always prioritize public (non-private) files first!
            items.sort(key=lambda i: (1 if i.is_private else 0, i.filename.lower()))
            return items

        # 1. Exact filename match ONLY for Arcade/FBNeo shortnames (e.g. kof98.zip);
        # for disc systems (Redump .iso DATs), let extension priority pick .rvz/.chd over .iso!
        if exact_filename_only and filename:
            rows = self._conn.execute(
                "SELECT * FROM archive_files WHERE system_id = ? AND LOWER(filename) = ?",
                (system_id, filename.lower()),
            ).fetchall()
            filtered = _filter_rows(rows)
            if filtered:
                return filtered

        # 2. Hash matches (most authoritative)
        for col, val in (("sha1", sha1.lower()), ("md5", md5.lower()), ("crc32", crc32.lower())):
            if val:
                rows = self._conn.execute(
                    f"SELECT * FROM archive_files WHERE system_id = ? AND {col} = ?",
                    (system_id, val),
                ).fetchall()
                filtered = _filter_rows(rows)
                if filtered:
                    return filtered

        # For Arcade/FBNeo romsets, NEVER fall back to loose title matching (causes "Romset is unknown")
        if exact_filename_only:
            return []

        # 3. Exact clean name match
        if clean_name:
            rows = self._conn.execute(
                "SELECT * FROM archive_files WHERE system_id = ? AND clean_name = ?",
                (system_id, clean_name.lower()),
            ).fetchall()
            filtered = _filter_rows(rows)
            if filtered:
                return filtered

        # 4. Canonical title match (e.g. matches .rvz or .zip variant of the same game)
        if canonical_name:
            canon_low = canonical_name.lower()
            rows = self._conn.execute(
                "SELECT * FROM archive_files WHERE system_id = ? AND canonical_name = ?",
                (system_id, canon_low),
            ).fetchall()
            filtered = _filter_rows(rows)
            if filtered:
                return filtered

            # 5. Known No-Intro series-subtitle alias fallback (e.g. Neo Geo Pocket
            # "Neo 21 - Pocket Casino Series" <-> "Neo 21 - Real Casino Series" or
            # "Baseball Stars Color - Pocket Sports Series" <-> "Baseball Stars Color")
            series_suffixes = (
                " pocket casino series",
                " real casino series",
                " pocket fighting series",
                " pocket sports series",
            )
            base_title = ""
            for sfx in series_suffixes:
                if canon_low.endswith(sfx):
                    base_title = canon_low[: -len(sfx)].strip()
                    break
            if base_title and len(base_title) >= 4:
                alias_candidates = [base_title] + [f"{base_title}{sfx}" for sfx in series_suffixes]
                placeholders = ",".join("?" for _ in alias_candidates)
                rows = self._conn.execute(
                    f"SELECT * FROM archive_files WHERE system_id = ? AND canonical_name IN ({placeholders})",
                    (system_id, *alias_candidates),
                ).fetchall()
                filtered = _filter_rows(rows)
                if filtered:
                    return filtered

        return []

    def clear_download_url(self, game_id: int) -> None:
        """Clear a cached/stale download URL so the resolver searches fresh sources next time."""
        with self._conn:
            self._conn.execute("UPDATE games SET download_url = '' WHERE id = ?", (game_id,))

    def find_cached_archive_bios(
        self, filename: str, md5: str = "", only_public: bool = False
    ) -> list[CachedArchiveFile]:
        """Lookup cached Internet Archive BIOS files by MD5 and filename, public files first."""
        priv_clause = " AND is_private = 0" if only_public else ""
        results: list[CachedArchiveFile] = []
        seen_urls: set[str] = set()

        if md5:
            rows = self._conn.execute(
                f"SELECT * FROM archive_files WHERE md5 = ?{priv_clause} ORDER BY is_private ASC",
                (md5.lower(),),
            ).fetchall()
            for r in rows:
                item = self._row_to_archive_file(r)
                if item.download_url not in seen_urls:
                    seen_urls.add(item.download_url)
                    results.append(item)

        target_lower = filename.lower()
        target_stem = Path(filename).stem.lower()
        rows = self._conn.execute(
            f"""
            SELECT * FROM archive_files
            WHERE (LOWER(filename) = ?
               OR (extension IN ('.zip', '.7z') AND LOWER(clean_name) = ?))
               {priv_clause}
            ORDER BY is_private ASC, CASE WHEN LOWER(filename) = ? THEN 0 ELSE 1 END
            """,
            (target_lower, target_stem, target_lower),
        ).fetchall()
        for r in rows:
            item = self._row_to_archive_file(r)
            if item.download_url not in seen_urls:
                seen_urls.add(item.download_url)
                results.append(item)
        return results

    def clear_archive_cache_for_system(self, system_id: str) -> None:
        """Remove cached archive_collections/archive_files entries for a system (e.g. '_bios')."""
        with self._conn:
            self._conn.execute(
                "DELETE FROM archive_collections WHERE system_id = ?", (system_id,)
            )

    def get_meta(self, key: str, default: str = "") -> str:
        row = self._conn.execute("SELECT value FROM metadata WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO metadata(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    @staticmethod
    def _row_to_game(row: sqlite3.Row) -> GameEntry:
        return GameEntry(
            id=int(row["id"]),
            system_id=str(row["system_id"]),
            title=str(row["title"]),
            clean_title=str(row["clean_title"]),
            canonical_title=str(row["canonical_title"] or row["clean_title"]),
            filename=str(row["filename"]),
            extension=str(row["extension"]),
            source_id=str(row["source_id"]),
            download_url=str(row["download_url"]),
            region=str(row["region"]),
            size_bytes=int(row["size_bytes"] or 0),
            description=str(row["description"]),
            crc32=str(row["crc32"] or ""),
            md5=str(row["md5"] or ""),
            sha1=str(row["sha1"] or ""),
            is_primary_1g1r=bool(row["is_primary_1g1r"]),
            is_non_retail=bool(row["is_non_retail"]),
            genre=str(row["genre"] or "") if "genre" in row.keys() else "",
            local_path=row["local_path"],
            local_size_bytes=int(row["local_size_bytes"] or 0),
            is_favorite=bool(row["is_favorite"]),
            boxart_path=row["boxart_path"],
            play_count=int(row["play_count"] or 0),
            last_played=row["last_played"],
        )

    @staticmethod
    def _row_to_archive_file(row: sqlite3.Row) -> CachedArchiveFile:
        return CachedArchiveFile(
            identifier=str(row["identifier"]),
            system_id=str(row["system_id"]),
            filename=str(row["filename"]),
            clean_name=str(row["clean_name"]),
            canonical_name=str(row["canonical_name"]),
            extension=str(row["extension"]),
            download_url=str(row["download_url"]),
            size_bytes=int(row["size_bytes"] or 0),
            crc32=str(row["crc32"] or ""),
            md5=str(row["md5"] or ""),
            sha1=str(row["sha1"] or ""),
            is_private=bool(row["is_private"]) if "is_private" in row.keys() else False,
        )
