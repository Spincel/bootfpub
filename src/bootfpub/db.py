"""Capa de persistencia SQLite para fuentes, borradores, categorías y filtros de palabras."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from bootfpub.editorial import (
    DEFAULT_SLOGAN,
    DEFAULT_WORD_FILTERS,
    detect_category,
    detect_category_with_confidence,
    format_editorial_post,
)
from bootfpub.models import (
    DailyRoutine,
    DraftPost,
    DraftStatus,
    ExtractedContent,
    LogoBankEntry,
    PostCategory,
    Source,
    SourceType,
    WordFilterRule,
)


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
        """Crea tablas, aplica migraciones suaves y siembra filtros por defecto."""
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                url TEXT NOT NULL UNIQUE,
                enabled INTEGER NOT NULL DEFAULT 1,
                auto_publish INTEGER NOT NULL DEFAULT 0,
                include_attribution INTEGER NOT NULL DEFAULT 0,
                default_category TEXT NOT NULL DEFAULT 'auto',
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
                raw_body TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'noticia',
                include_attribution INTEGER NOT NULL DEFAULT 0,
                category_uncertain INTEGER NOT NULL DEFAULT 0,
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
                edit_mode TEXT NOT NULL DEFAULT 'text',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS word_filters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                word TEXT NOT NULL UNIQUE,
                replacement TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS blocked_users (
                user_id INTEGER PRIMARY KEY,
                reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS submissions_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS logo_bank (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_name TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL,
                box_1000_json TEXT NOT NULL,
                dhash TEXT NOT NULL UNIQUE,
                image_path TEXT NOT NULL,
                action TEXT NOT NULL DEFAULT 'cover',
                description TEXT NOT NULL DEFAULT '',
                hits INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_dialog_state (
                user_id INTEGER PRIMARY KEY,
                flow TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS daily_routines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                daily_time TEXT NOT NULL,
                topic TEXT NOT NULL DEFAULT '',
                media_paths_json TEXT NOT NULL DEFAULT '[]',
                caption TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                last_run_date TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status);
            CREATE INDEX IF NOT EXISTS idx_sources_enabled ON sources(enabled);
            CREATE INDEX IF NOT EXISTS idx_submissions_user_time ON submissions_log(user_id, created_at);
            """
        )

        # Migraciones seguras para bases de datos existentes
        self._ensure_column("sources", "default_category", "TEXT NOT NULL DEFAULT 'auto'")
        self._ensure_column("sources", "include_attribution", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("drafts", "raw_body", "TEXT NOT NULL DEFAULT ''")
        self._ensure_column("drafts", "category", "TEXT NOT NULL DEFAULT 'noticia'")
        self._ensure_column("drafts", "include_attribution", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("drafts", "category_uncertain", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("drafts", "single_photo_only", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column("drafts", "source_published_at", "TEXT")
        self._ensure_column("drafts", "event_cluster_id", "TEXT")
        self._ensure_column("drafts", "scheduled_for", "TEXT")
        self._ensure_column("user_edit_state", "edit_mode", "TEXT NOT NULL DEFAULT 'text'")

        existing_filters = self._conn.execute("SELECT COUNT(*) FROM word_filters").fetchone()[0]
        if existing_filters == 0:
            self._conn.executemany(
                "INSERT OR IGNORE INTO word_filters (word, replacement, enabled) VALUES (?, ?, 1)",
                DEFAULT_WORD_FILTERS,
            )

        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_drafts_cluster ON drafts(event_cluster_id)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_drafts_scheduled ON drafts(status, scheduled_for)")
        self._conn.commit()

    def _ensure_column(self, table: str, column: str, definition: str) -> None:
        cols = {
            row["name"]
            for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in cols:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    # --- Diccionario de palabras protegidas ---

    def list_word_filters(self, only_enabled: bool = False) -> list[WordFilterRule]:
        query = "SELECT * FROM word_filters"
        if only_enabled:
            query += " WHERE enabled = 1"
        query += " ORDER BY word ASC"
        rows = self._conn.execute(query).fetchall()
        return [
            WordFilterRule(
                id=int(r["id"]),
                word=str(r["word"]),
                replacement=str(r["replacement"]),
                enabled=bool(r["enabled"]),
            )
            for r in rows
        ]

    def add_word_filter(self, word: str, replacement: str) -> WordFilterRule:
        clean_word = word.strip().lower()
        clean_repl = replacement.strip()
        self._conn.execute(
            """
            INSERT INTO word_filters (word, replacement, enabled)
            VALUES (?, ?, 1)
            ON CONFLICT(word) DO UPDATE SET replacement = excluded.replacement, enabled = 1
            """,
            (clean_word, clean_repl),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT * FROM word_filters WHERE word = ?",
            (clean_word,),
        ).fetchone()
        return WordFilterRule(
            id=int(row["id"]),
            word=str(row["word"]),
            replacement=str(row["replacement"]),
            enabled=bool(row["enabled"]),
        )

    def delete_word_filter(self, filter_id: int) -> bool:
        cur = self._conn.execute("DELETE FROM word_filters WHERE id = ?", (filter_id,))
        self._conn.commit()
        return cur.rowcount > 0

    # --- Fuentes ---

    def add_source(
        self,
        name: str,
        source_type: SourceType,
        url: str,
        auto_publish: bool = False,
        include_attribution: bool = False,
        default_category: PostCategory = PostCategory.AUTO,
    ) -> Source:
        """Agrega una nueva fuente RSS o de Facebook."""
        now = _utc_now_iso()
        cur = self._conn.execute(
            """
            INSERT INTO sources (
                name, source_type, url, enabled, auto_publish,
                include_attribution, default_category, created_at
            )
            VALUES (?, ?, ?, 1, ?, ?, ?, ?)
            """,
            (
                name.strip(),
                source_type.value,
                url.strip(),
                int(auto_publish),
                int(include_attribution),
                default_category.value,
                now,
            ),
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

    def toggle_source_attribution(self, source_id: int, include_attribution: bool) -> bool:
        cur = self._conn.execute(
            "UPDATE sources SET include_attribution = ? WHERE id = ?",
            (int(include_attribution), source_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def update_source_category(self, source_id: int, category: PostCategory) -> bool:
        cur = self._conn.execute(
            "UPDATE sources SET default_category = ? WHERE id = ?",
            (category.value, source_id),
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
        include_attribution: bool = False,
        custom_caption: str | None = None,
        category: PostCategory | None = None,
        slogan: str = DEFAULT_SLOGAN,
    ) -> DraftPost:
        """Crea un borrador aplicando enfoque por categoría, estilo propio y filtro de palabras."""
        chosen_cat = category or content.category or PostCategory.AUTO
        uncertain = False
        if chosen_cat == PostCategory.AUTO:
            chosen_cat, confident = detect_category_with_confidence(content.title, content.body)
            uncertain = not confident

        filters = self.list_word_filters(only_enabled=True)
        if custom_caption is not None:
            from bootfpub.editorial import apply_word_filter

            text_with_slogan = custom_caption.strip()
            if slogan.strip() and slogan.strip() not in text_with_slogan:
                text_with_slogan = f"{text_with_slogan}\n\n{slogan.strip()}".strip()
            caption = apply_word_filter(text_with_slogan, filters)
        else:
            caption = format_editorial_post(
                title=content.title,
                body=content.body,
                category=chosen_cat,
                source_name=content.source_name,
                source_url=content.source_url,
                link_url=content.link_url,
                filters=filters,
                include_attribution=include_attribution,
                slogan=slogan,
                seed=content.external_id,
            )

        now = _utc_now_iso()
        cur = self._conn.execute(
            """
            INSERT INTO drafts (
                source_id, external_id, source_name, source_url, title, raw_body, category,
                include_attribution, category_uncertain, source_published_at, caption, link_url,
                image_urls_json, local_media_paths_json, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source_id,
                content.external_id,
                content.source_name,
                content.source_url,
                content.title,
                content.body,
                chosen_cat.value,
                int(include_attribution),
                int(uncertain),
                content.source_published_at,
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
        from bootfpub.editorial import apply_word_filter

        filters = self.list_word_filters(only_enabled=True)
        filtered_caption = apply_word_filter(new_caption.strip(), filters)
        self._conn.execute(
            "UPDATE drafts SET caption = ? WHERE id = ?",
            (filtered_caption, draft_id),
        )
        self._conn.commit()
        return self.get_draft(draft_id)

    def update_draft_category(
        self,
        draft_id: int,
        category: PostCategory,
        include_attribution: bool | None = None,
        slogan: str = DEFAULT_SLOGAN,
    ) -> DraftPost | None:
        """Cambia la categoría (y opcionalmente referencia) del borrador y regenera el texto."""
        draft = self.get_draft(draft_id)
        if not draft:
            return None
        use_attribution = draft.include_attribution if include_attribution is None else include_attribution
        filters = self.list_word_filters(only_enabled=True)
        effective_cat = category if category != PostCategory.AUTO else detect_category(draft.title, draft.raw_body)
        new_caption = format_editorial_post(
            title=draft.title,
            body=draft.raw_body or draft.caption,
            category=effective_cat,
            source_name=draft.source_name,
            source_url=draft.source_url,
            link_url=draft.link_url,
            filters=filters,
            include_attribution=use_attribution,
            slogan=slogan,
            seed=draft.external_id,
        )
        self._conn.execute(
            "UPDATE drafts SET category = ?, include_attribution = ?, category_uncertain = 0, caption = ? WHERE id = ?",
            (effective_cat.value, int(use_attribution), new_caption, draft_id),
        )
        self._conn.commit()
        return self.get_draft(draft_id)

    def toggle_draft_single_photo(self, draft_id: int) -> DraftPost | None:
        """Alterna entre publicar todas las fotos adjuntas o solo la primera."""
        draft = self.get_draft(draft_id)
        if not draft:
            return None
        next_val = 0 if draft.single_photo_only else 1
        self._conn.execute(
            "UPDATE drafts SET single_photo_only = ? WHERE id = ?",
            (next_val, draft_id),
        )
        self._conn.commit()
        return self.get_draft(draft_id)

    def replace_draft_photo(self, draft_id: int, new_local_path: str) -> DraftPost | None:
        """Reemplaza las fotos del borrador por una nueva imagen limpia."""
        draft = self.get_draft(draft_id)
        if not draft:
            return None
        self._conn.execute(
            "UPDATE drafts SET local_media_paths_json = ?, image_urls_json = '[]', single_photo_only = 0 WHERE id = ?",
            (json.dumps([new_local_path]), draft_id),
        )
        self._conn.commit()
        return self.get_draft(draft_id)

    def clear_draft_media(self, draft_id: int) -> DraftPost | None:
        """Quita las imágenes o videos del borrador para publicar solo texto o reemplazarlas."""
        draft = self.get_draft(draft_id)
        if not draft:
            return None
        self._conn.execute(
            "UPDATE drafts SET local_media_paths_json = '[]', image_urls_json = '[]', single_photo_only = 0 WHERE id = ?",
            (draft_id,),
        )
        self._conn.commit()
        return self.get_draft(draft_id)

    def list_recent_drafts_for_clustering(self, hours: int = 36, limit: int = 80) -> list[DraftPost]:
        from datetime import timedelta

        cutoff = (datetime.now(UTC) - timedelta(hours=hours)).isoformat(timespec="seconds")
        rows = self._conn.execute(
            """
            SELECT * FROM drafts
            WHERE created_at >= ? AND status != ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (cutoff, DraftStatus.FAILED.value, limit),
        ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def set_draft_cluster(self, draft_id: int, cluster_id: str) -> None:
        self._conn.execute(
            "UPDATE drafts SET event_cluster_id = ? WHERE id = ?",
            (cluster_id, draft_id),
        )
        self._conn.commit()

    def list_cluster_drafts(self, cluster_id: str) -> list[DraftPost]:
        rows = self._conn.execute(
            "SELECT * FROM drafts WHERE event_cluster_id = ? ORDER BY id ASC",
            (cluster_id,),
        ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def discard_cluster_pending_others(self, cluster_id: str, keep_draft_id: int) -> int:
        cur = self._conn.execute(
            """
            UPDATE drafts
            SET status = ?
            WHERE event_cluster_id = ? AND id != ? AND status = ?
            """,
            (DraftStatus.DISCARDED.value, cluster_id, keep_draft_id, DraftStatus.PENDING.value),
        )
        self._conn.commit()
        return cur.rowcount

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

    def schedule_draft(self, draft_id: int, scheduled_for_iso: str) -> DraftPost | None:
        self._conn.execute(
            """
            UPDATE drafts
            SET status = ?, scheduled_for = ?, error_message = NULL
            WHERE id = ?
            """,
            (DraftStatus.SCHEDULED.value, scheduled_for_iso, draft_id),
        )
        self._conn.commit()
        return self.get_draft(draft_id)

    def list_due_scheduled_drafts(self, now_iso: str | None = None, limit: int = 10) -> list[DraftPost]:
        cutoff = now_iso or _utc_now_iso()
        rows = self._conn.execute(
            """
            SELECT * FROM drafts
            WHERE status = ? AND scheduled_for IS NOT NULL AND scheduled_for <= ?
            ORDER BY scheduled_for ASC, id ASC
            LIMIT ?
            """,
            (DraftStatus.SCHEDULED.value, cutoff, limit),
        ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def list_scheduled_drafts(self, limit: int = 30) -> list[DraftPost]:
        rows = self._conn.execute(
            """
            SELECT * FROM drafts
            WHERE status = ?
            ORDER BY scheduled_for ASC, id ASC
            LIMIT ?
            """,
            (DraftStatus.SCHEDULED.value, limit),
        ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def get_latest_publish_or_scheduled_iso(self) -> tuple[str | None, str | None]:
        pub_row = self._conn.execute(
            """
            SELECT published_at FROM drafts
            WHERE status = ? AND published_at IS NOT NULL
            ORDER BY published_at DESC LIMIT 1
            """,
            (DraftStatus.PUBLISHED.value,),
        ).fetchone()
        sched_row = self._conn.execute(
            """
            SELECT scheduled_for FROM drafts
            WHERE status = ? AND scheduled_for IS NOT NULL
            ORDER BY scheduled_for DESC LIMIT 1
            """,
            (DraftStatus.SCHEDULED.value,),
        ).fetchone()
        return (
            str(pub_row["published_at"]) if pub_row and pub_row["published_at"] else None,
            str(sched_row["scheduled_for"]) if sched_row and sched_row["scheduled_for"] else None,
        )

    # --- Rutinas diarias programadas ---

    def create_daily_routine(
        self,
        *,
        kind: str,
        daily_time: str,
        topic: str = "",
        media_paths: list[str] | None = None,
        caption: str = "",
    ) -> DailyRoutine:
        cur = self._conn.execute(
            """
            INSERT INTO daily_routines (kind, daily_time, topic, media_paths_json, caption, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (
                kind.strip().lower(),
                daily_time.strip(),
                topic.strip(),
                json.dumps(media_paths or []),
                caption.strip(),
                _utc_now_iso(),
            ),
        )
        self._conn.commit()
        return self.get_daily_routine(int(cur.lastrowid))  # type: ignore[return-value]

    def get_daily_routine(self, routine_id: int) -> DailyRoutine | None:
        row = self._conn.execute("SELECT * FROM daily_routines WHERE id = ?", (routine_id,)).fetchone()
        return self._row_to_routine(row) if row else None

    def list_daily_routines(self, only_enabled: bool = False) -> list[DailyRoutine]:
        query = "SELECT * FROM daily_routines"
        if only_enabled:
            query += " WHERE enabled = 1"
        query += " ORDER BY daily_time ASC, id ASC"
        return [self._row_to_routine(r) for r in self._conn.execute(query).fetchall()]

    def toggle_daily_routine(self, routine_id: int, enabled: bool) -> bool:
        cur = self._conn.execute(
            "UPDATE daily_routines SET enabled = ? WHERE id = ?",
            (int(enabled), routine_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def delete_daily_routine(self, routine_id: int) -> bool:
        cur = self._conn.execute("DELETE FROM daily_routines WHERE id = ?", (routine_id,))
        self._conn.commit()
        return cur.rowcount > 0

    def mark_routine_ran(self, routine_id: int, run_date: str) -> None:
        self._conn.execute(
            "UPDATE daily_routines SET last_run_date = ? WHERE id = ?",
            (run_date, routine_id),
        )
        self._conn.commit()

    # --- Asistentes / estados de diálogo en Telegram ---

    def set_dialog_state(self, user_id: int, flow: str, payload: dict[str, object] | None = None) -> None:
        self._conn.execute(
            """
            INSERT INTO user_dialog_state (user_id, flow, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                flow = excluded.flow,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (user_id, flow, json.dumps(payload or {}), _utc_now_iso()),
        )
        self._conn.commit()

    def get_dialog_state(self, user_id: int) -> tuple[str, dict[str, object]] | None:
        row = self._conn.execute(
            "SELECT flow, payload_json FROM user_dialog_state WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except ValueError:
            payload = {}
        return str(row["flow"]), payload if isinstance(payload, dict) else {}

    def clear_dialog_state(self, user_id: int) -> None:
        self._conn.execute("DELETE FROM user_dialog_state WHERE user_id = ?", (user_id,))
        self._conn.commit()

    # --- Estado de edición en Telegram ---

    def set_editing_draft(self, user_id: int, draft_id: int, mode: str = "text") -> None:
        self._conn.execute(
            """
            INSERT INTO user_edit_state (user_id, draft_id, edit_mode, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                draft_id = excluded.draft_id,
                edit_mode = excluded.edit_mode,
                updated_at = excluded.updated_at
            """,
            (user_id, draft_id, mode, _utc_now_iso()),
        )
        self._conn.commit()

    def get_editing_state(self, user_id: int) -> tuple[int, str] | None:
        row = self._conn.execute(
            "SELECT draft_id, edit_mode FROM user_edit_state WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        mode = str(row["edit_mode"]) if "edit_mode" in row.keys() and row["edit_mode"] else "text"
        return int(row["draft_id"]), mode

    def get_editing_draft_id(self, user_id: int) -> int | None:
        state = self.get_editing_state(user_id)
        return state[0] if state else None

    def clear_editing_draft(self, user_id: int) -> None:
        self._conn.execute("DELETE FROM user_edit_state WHERE user_id = ?", (user_id,))
        self._conn.commit()

    # --- Buzón ciudadano y control anti-spam ---

    def is_user_blocked(self, user_id: int) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM blocked_users WHERE user_id = ? LIMIT 1",
            (user_id,),
        ).fetchone()
        return row is not None

    def block_user(self, user_id: int, reason: str = "") -> None:
        self._conn.execute(
            """
            INSERT INTO blocked_users (user_id, reason, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET reason = excluded.reason
            """,
            (user_id, reason.strip(), _utc_now_iso()),
        )
        self._conn.commit()

    def unblock_user(self, user_id: int) -> bool:
        cur = self._conn.execute("DELETE FROM blocked_users WHERE user_id = ?", (user_id,))
        self._conn.commit()
        return cur.rowcount > 0

    def record_submission(self, user_id: int) -> None:
        self._conn.execute(
            "INSERT INTO submissions_log (user_id, created_at) VALUES (?, ?)",
            (user_id, _utc_now_iso()),
        )
        self._conn.commit()

    def count_recent_submissions(self, user_id: int, minutes: int = 60) -> int:
        from datetime import timedelta

        cutoff = (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        row = self._conn.execute(
            "SELECT COUNT(*) FROM submissions_log WHERE user_id = ? AND created_at >= ?",
            (user_id, cutoff),
        ).fetchone()
        return int(row[0]) if row else 0

    # --- Banco de logos de terceros ---

    def list_logo_bank(self) -> list[LogoBankEntry]:
        rows = self._conn.execute(
            "SELECT * FROM logo_bank ORDER BY hits DESC, id DESC"
        ).fetchall()
        return [self._row_to_logo_bank(r) for r in rows]

    def get_logo_bank_entry(self, logo_id: int) -> LogoBankEntry | None:
        row = self._conn.execute("SELECT * FROM logo_bank WHERE id = ?", (logo_id,)).fetchone()
        return self._row_to_logo_bank(row) if row else None

    def add_or_hit_logo_bank(
        self,
        *,
        source_name: str,
        location: str,
        box_1000: list[int],
        dhash: str,
        image_path: str,
        action: str = "cover",
        description: str = "",
    ) -> LogoBankEntry:
        existing = self._conn.execute(
            "SELECT id FROM logo_bank WHERE dhash = ?",
            (dhash,),
        ).fetchone()
        if existing:
            self._conn.execute(
                "UPDATE logo_bank SET hits = hits + 1 WHERE id = ?",
                (int(existing["id"]),),
            )
            self._conn.commit()
            return self.get_logo_bank_entry(int(existing["id"]))  # type: ignore[return-value]

        cur = self._conn.execute(
            """
            INSERT INTO logo_bank (
                source_name, location, box_1000_json, dhash, image_path, action, description, hits, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                source_name.strip(),
                location,
                json.dumps(box_1000),
                dhash,
                image_path,
                action,
                description.strip(),
                _utc_now_iso(),
            ),
        )
        self._conn.commit()
        return self.get_logo_bank_entry(int(cur.lastrowid))  # type: ignore[return-value]

    def increment_logo_hit(self, logo_id: int) -> None:
        self._conn.execute("UPDATE logo_bank SET hits = hits + 1 WHERE id = ?", (logo_id,))
        self._conn.commit()

    def delete_logo_bank_entry(self, logo_id: int) -> bool:
        entry = self.get_logo_bank_entry(logo_id)
        if not entry:
            return False
        cur = self._conn.execute("DELETE FROM logo_bank WHERE id = ?", (logo_id,))
        self._conn.commit()
        try:
            p = Path(entry.image_path)
            if p.is_file():
                p.unlink()
        except OSError:
            pass
        return cur.rowcount > 0

    @staticmethod
    def _row_to_logo_bank(row: sqlite3.Row) -> LogoBankEntry:
        return LogoBankEntry(
            id=int(row["id"]),
            source_name=str(row["source_name"]),
            location=str(row["location"]),
            box_1000=json.loads(row["box_1000_json"]),
            dhash=str(row["dhash"]),
            image_path=str(row["image_path"]),
            action=str(row["action"]),
            description=str(row["description"]),
            hits=int(row["hits"]),
            created_at=str(row["created_at"]),
        )

    # --- Conversores ---

    @staticmethod
    def _row_to_source(row: sqlite3.Row) -> Source:
        raw_cat = row["default_category"] if "default_category" in row.keys() else "auto"
        try:
            default_cat = PostCategory(raw_cat)
        except ValueError:
            default_cat = PostCategory.AUTO
        return Source(
            id=int(row["id"]),
            name=str(row["name"]),
            source_type=SourceType(row["source_type"]),
            url=str(row["url"]),
            enabled=bool(row["enabled"]),
            auto_publish=bool(row["auto_publish"]),
            include_attribution=bool(row["include_attribution"]) if "include_attribution" in row.keys() else False,
            default_category=default_cat,
            last_checked_at=row["last_checked_at"],
            created_at=str(row["created_at"]),
        )

    @staticmethod
    def _row_to_draft(row: sqlite3.Row) -> DraftPost:
        raw_cat = row["category"] if "category" in row.keys() else "noticia"
        try:
            cat = PostCategory(raw_cat)
        except ValueError:
            cat = PostCategory.NOTICIA
        return DraftPost(
            id=int(row["id"]),
            source_id=row["source_id"],
            external_id=str(row["external_id"]),
            source_name=str(row["source_name"]),
            source_url=row["source_url"],
            title=row["title"],
            raw_body=str(row["raw_body"]) if "raw_body" in row.keys() else "",
            category=cat,
            include_attribution=bool(row["include_attribution"]) if "include_attribution" in row.keys() else False,
            category_uncertain=bool(row["category_uncertain"]) if "category_uncertain" in row.keys() else False,
            single_photo_only=bool(row["single_photo_only"]) if "single_photo_only" in row.keys() else False,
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
            source_published_at=row["source_published_at"] if "source_published_at" in row.keys() else None,
            event_cluster_id=row["event_cluster_id"] if "event_cluster_id" in row.keys() else None,
            scheduled_for=row["scheduled_for"] if "scheduled_for" in row.keys() else None,
        )

    @staticmethod
    def _row_to_routine(row: sqlite3.Row) -> DailyRoutine:
        return DailyRoutine(
            id=int(row["id"]),
            kind=str(row["kind"]),
            daily_time=str(row["daily_time"]),
            topic=str(row["topic"] or ""),
            media_paths=json.loads(row["media_paths_json"] or "[]"),
            caption=str(row["caption"] or ""),
            enabled=bool(row["enabled"]),
            last_run_date=row["last_run_date"],
            created_at=str(row["created_at"]),
        )
