"""Capa de persistencia SQLite para fuentes, cola de borradores y control de duplicados."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from bootfpub.models import DraftPost, DraftStatus, ExtractedContent, Source, SourceType


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Database:
    """Gestiona la base de datos SQLite del bot."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self.init_schema()

    def close(self) -> None:
        self._conn.close()

    def init_schema(self) -> None:
        """Crea las tablas e índices si no existen."""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                url TEXT NOT NULL UNIQUE,
                enabled INTEGER NOT NULL DEFAULT 1,
                auto_publish INTEGER NOT NULL DEFAULT 0,
                last_checked_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id INTEGER REFERENCES sources(id) ON DELETE SET NULL,
                external_id TEXT NOT NULL UNIQUE,
                source_name TEXT NOT NULL,
                source_url TEXT,
                title TEXT,
                caption TEXT NOT NULL,
                link_url TEXT,
                image_urls_json TEXT NOT NULL DEFAULT '[]',
                local_media_paths_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pending',
                telegram_chat_id INTEGER,
                telegram_message_id INTEGER,
                fb_post_id TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL,
                published_at TEXT
            );

            CREATE TABLE IF NOT EXISTS user_edit_state (
                user_id INTEGER PRIMARY KEY,
                draft_id INTEGER NOT NULL REFERENCES drafts(id) ON DELETE CASCADE,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status);
            CREATE INDEX IF NOT EXISTS idx_sources_enabled ON sources(enabled);
            """
        )
        self._conn.commit()

    # --- Fuentes ---

    def add_source(
        self,
        name: str,
        source_type: SourceType,
        url: str,
        auto_publish: bool = False,
    ) -> Source:
        """Agrega una nueva fuente RSS o de Facebook."""
        now = _utc_now_iso()
        cur = self._conn.execute(
            """
            INSERT INTO sources (name, source_type, url, enabled, auto_publish, created_at)
            VALUES (?, ?, ?, 1, ?, ?)
            """,
            (name.strip(), source_type.value, url.strip(), int(auto_publish), now),
        )
        self._conn.commit()
        return self.get_source(int(cur.lastrowid))  # type: ignore[return-value]

    def get_source(self, source_id: int) -> Source | None:
        row = self._conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
        return self._row_to_source(row) if row else None

    def get_source_by_url(self, url: str) -> Source | None:
        row = self._conn.execute("SELECT * FROM sources WHERE url = ?", (url.strip(),)).fetchone()
        return self._row_to_source(row) if row else None

    def list_sources(self, only_enabled: bool = False) -> list[Source]:
        query = "SELECT * FROM sources"
        if only_enabled:
            query += " WHERE enabled = 1"
        query += " ORDER BY id ASC"
        rows = self._conn.execute(query).fetchall()
        return [self._row_to_source(r) for r in rows]

    def toggle_source(self, source_id: int, enabled: bool) -> bool:
        cur = self._conn.execute(
            "UPDATE sources SET enabled = ? WHERE id = ?",
            (int(enabled), source_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def toggle_source_auto_publish(self, source_id: int, auto_publish: bool) -> bool:
        cur = self._conn.execute(
            "UPDATE sources SET auto_publish = ? WHERE id = ?",
            (int(auto_publish), source_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def delete_source(self, source_id: int) -> bool:
        cur = self._conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        self._conn.commit()
        return cur.rowcount > 0

    def mark_source_checked(self, source_id: int) -> None:
        self._conn.execute(
            "UPDATE sources SET last_checked_at = ? WHERE id = ?",
            (_utc_now_iso(), source_id),
        )
        self._conn.commit()

    # --- Borradores y deduplicación ---

    def has_external_id(self, external_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM drafts WHERE external_id = ? LIMIT 1",
            (external_id,),
        ).fetchone()
        return row is not None

    def create_draft(
        self,
        content: ExtractedContent,
        source_id: int | None = None,
        include_attribution: bool = True,
        custom_caption: str | None = None,
    ) -> DraftPost:
        """Crea un borrador en cola a partir de contenido extraído."""
        caption = custom_caption if custom_caption is not None else content.build_caption(include_attribution)
        now = _utc_now_iso()
        cur = self._conn.execute(
            """
            INSERT INTO drafts (
                source_id, external_id, source_name, source_url, title,
                caption, link_url, image_urls_json, local_media_paths_json,
                status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source_id,
                content.external_id,
                content.source_name,
                content.source_url,
                content.title,
                caption,
                content.link_url,
                json.dumps(content.image_urls),
                json.dumps(content.local_media_paths),
                DraftStatus.PENDING.value,
                now,
            ),
        )
        self._conn.commit()
        return self.get_draft(int(cur.lastrowid))  # type: ignore[return-value]

    def get_draft(self, draft_id: int) -> DraftPost | None:
        row = self._conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        return self._row_to_draft(row) if row else None

    def list_drafts(self, status: DraftStatus | None = None, limit: int = 20) -> list[DraftPost]:
        if status is None:
            rows = self._conn.execute(
                "SELECT * FROM drafts ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM drafts WHERE status = ? ORDER BY id DESC LIMIT ?",
                (status.value, limit),
            ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def set_draft_telegram_message(self, draft_id: int, chat_id: int, message_id: int) -> None:
        self._conn.execute(
            "UPDATE drafts SET telegram_chat_id = ?, telegram_message_id = ? WHERE id = ?",
            (chat_id, message_id, draft_id),
        )
        self._conn.commit()

    def update_draft_caption(self, draft_id: int, new_caption: str) -> DraftPost | None:
        self._conn.execute(
            "UPDATE drafts SET caption = ? WHERE id = ?",
            (new_caption.strip(), draft_id),
        )
        self._conn.commit()
        return self.get_draft(draft_id)

    def mark_draft_published(self, draft_id: int, fb_post_id: str) -> DraftPost | None:
        self._conn.execute(
            """
            UPDATE drafts
            SET status = ?, fb_post_id = ?, error_message = NULL, published_at = ?
            WHERE id = ?
            """,
            (DraftStatus.PUBLISHED.value, fb_post_id, _utc_now_iso(), draft_id),
        )
        self._conn.commit()
        return self.get_draft(draft_id)

    def mark_draft_discarded(self, draft_id: int) -> DraftPost | None:
        self._conn.execute(
            "UPDATE drafts SET status = ? WHERE id = ?",
            (DraftStatus.DISCARDED.value, draft_id),
        )
        self._conn.commit()
        return self.get_draft(draft_id)

    def mark_draft_failed(self, draft_id: int, error_message: str) -> DraftPost | None:
        self._conn.execute(
            "UPDATE drafts SET status = ?, error_message = ? WHERE id = ?",
            (DraftStatus.FAILED.value, error_message, draft_id),
        )
        self._conn.commit()
        return self.get_draft(draft_id)

    # --- Estado de edición en Telegram ---

    def set_editing_draft(self, user_id: int, draft_id: int) -> None:
        self._conn.execute(
            """
            INSERT INTO user_edit_state (user_id, draft_id, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET draft_id = excluded.draft_id, updated_at = excluded.updated_at
            """,
            (user_id, draft_id, _utc_now_iso()),
        )
        self._conn.commit()

    def get_editing_draft_id(self, user_id: int) -> int | None:
        row = self._conn.execute(
            "SELECT draft_id FROM user_edit_state WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return int(row["draft_id"]) if row else None

    def clear_editing_draft(self, user_id: int) -> None:
        self._conn.execute("DELETE FROM user_edit_state WHERE user_id = ?", (user_id,))
        self._conn.commit()

    # --- Conversores ---

    @staticmethod
    def _row_to_source(row: sqlite3.Row) -> Source:
        return Source(
            id=int(row["id"]),
            name=str(row["name"]),
            source_type=SourceType(row["source_type"]),
            url=str(row["url"]),
            enabled=bool(row["enabled"]),
            auto_publish=bool(row["auto_publish"]),
            last_checked_at=row["last_checked_at"],
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _row_to_draft(row: sqlite3.Row) -> DraftPost:
        return DraftPost(
            id=int(row["id"]),
            source_id=row["source_id"],
            external_id=str(row["external_id"]),
            source_name=str(row["source_name"]),
            source_url=row["source_url"],
            title=row["title"],
            caption=str(row["caption"]),
            link_url=row["link_url"],
            image_urls=json.loads(row["image_urls_json"]),
            local_media_paths=json.loads(row["local_media_paths_json"]),
            status=DraftStatus(row["status"]),
            telegram_chat_id=row["telegram_chat_id"],
            telegram_message_id=row["telegram_message_id"],
            fb_post_id=row["fb_post_id"],
            error_message=row["error_message"],
            created_at=str(row["created_at"]),
            published_at=row["published_at"],
        )
