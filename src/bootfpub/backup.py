"""Sistema de respaldos portables (SQLite + JSON + Markdown + media) para bootfpub."""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.models import DraftPost, DraftStatus

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class BackupResult:
    """Resumen de un archivo de respaldo generado."""

    zip_path: Path
    total_drafts: int
    published_count: int
    media_count: int
    size_bytes: int
    includes_media: bool
    created_at: str


def _draft_to_dict(draft: DraftPost) -> dict[str, object]:
    return {
        "id": draft.id,
        "source_id": draft.source_id,
        "external_id": draft.external_id,
        "source_name": draft.source_name,
        "source_url": draft.source_url,
        "category": draft.category.value,
        "title": draft.title,
        "caption": draft.caption,
        "raw_body": draft.raw_body,
        "link_url": draft.link_url,
        "status": draft.status.value,
        "fb_post_id": draft.fb_post_id,
        "source_published_at": draft.source_published_at,
        "created_at": draft.created_at,
        "published_at": draft.published_at,
        "local_media_paths": draft.local_media_paths,
        "image_urls": draft.image_urls,
    }


def _render_markdown_archive(published: list[DraftPost]) -> str:
    lines = [
        "# Respaldo histórico de publicaciones — Zumbido Informativo",
        "",
        f"Generado: {datetime.now(UTC).isoformat(timespec='seconds')}",
        f"Total publicadas: {len(published)}",
        "",
        "---",
        "",
    ]
    for d in published:
        title = (d.title or "").strip() or next((ln.strip() for ln in d.caption.splitlines() if ln.strip()), f"Nota #{d.id}")
        lines.append(f"## #{d.id} · {title}")
        lines.append(f"- **Categoría:** {d.category.value} | **Fuente:** {d.source_name}")
        if d.published_at:
            lines.append(f"- **Publicado:** {d.published_at}")
        if d.fb_post_id:
            lines.append(f"- **ID Facebook:** {d.fb_post_id}")
        if d.source_url:
            lines.append(f"- **Origen URL:** {d.source_url}")
        lines.append("")
        lines.append(d.caption.strip() or d.raw_body.strip())
        lines.append("")
        lines.append("---")
        lines.append("")
    return "\n".join(lines)


def _rotate_old_backups(backups_dir: Path, keep_latest: int = 15) -> None:
    files = sorted(
        backups_dir.glob("respaldo_zumbido_*.zip"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for stale in files[keep_latest:]:
        stale.unlink(missing_ok=True)


def create_full_backup(
    settings: Settings,
    db: Database,
    *,
    include_media: bool = True,
    keep_latest: int = 15,
) -> BackupResult:
    """Genera un ZIP consistente con SQLite, JSON, Markdown y medios publicados."""
    backups_dir = settings.db_file.parent / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(UTC)
    stamp = now.strftime("%Y%m%d_%H%M%S")
    suffix = "" if include_media else "_compacto"
    zip_path = backups_dir / f"respaldo_zumbido_{stamp}{suffix}.zip"

    all_drafts = db.list_drafts(limit=5000)
    published = [d for d in all_drafts if d.status == DraftStatus.PUBLISHED]
    sources = db.list_sources()

    temp_dir = Path(tempfile.mkdtemp(prefix="bootfpub_bkp_"))
    media_count = 0
    try:
        db_copy_path = temp_dir / "bootfpub.db"
        if settings.db_file.is_file():
            with sqlite3.connect(settings.db_file) as src_conn, sqlite3.connect(db_copy_path) as dst_conn:
                src_conn.backup(dst_conn)

        json_payload = {
            "generated_at": now.isoformat(timespec="seconds"),
            "fb_page_id": settings.fb_page_id,
            "web_site_domain": settings.web_site_domain,
            "sources": [
                {
                    "id": s.id,
                    "name": s.name,
                    "type": s.source_type.value,
                    "url": s.url,
                    "enabled": s.enabled,
                    "default_category": s.default_category.value,
                }
                for s in sources
            ],
            "published_posts": [_draft_to_dict(d) for d in published],
            "all_drafts_count": len(all_drafts),
        }

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if db_copy_path.is_file():
                zf.write(db_copy_path, arcname="bootfpub.db")
            zf.writestr(
                "publicaciones_publicadas.json",
                json.dumps(json_payload, ensure_ascii=False, indent=2),
            )
            zf.writestr("publicaciones_publicadas.md", _render_markdown_archive(published))

            if include_media:
                seen_arc: set[str] = set()
                web_media_dir = Path(settings.web_repo_path).resolve() / "public" / "media"
                for d in published:
                    for idx, raw_p in enumerate(d.local_media_paths):
                        src = Path(raw_p)
                        if not src.is_file() and web_media_dir.is_dir():
                            alt = web_media_dir / f"nota_{d.id}_{idx}{src.suffix.lower() or '.jpg'}"
                            if alt.is_file():
                                src = alt
                        if src.is_file():
                            arcname = f"media/nota_{d.id}_{idx}_{src.name}"
                            if arcname not in seen_arc:
                                seen_arc.add(arcname)
                                zf.write(src, arcname=arcname)
                                media_count += 1

        _rotate_old_backups(backups_dir, keep_latest=keep_latest)
        return BackupResult(
            zip_path=zip_path,
            total_drafts=len(all_drafts),
            published_count=len(published),
            media_count=media_count,
            size_bytes=zip_path.stat().st_size,
            includes_media=include_media,
            created_at=now.isoformat(timespec="seconds"),
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
