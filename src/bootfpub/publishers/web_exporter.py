"""Exportador automático de notas publicadas hacia el repositorio del portal web (Vercel)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.models import DraftPost, DraftStatus

logger = logging.getLogger(__name__)

_VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
_HEADER_PREFIX_RE = re.compile(r"^[^\w\n]{0,4}[A-ZÁÉÍÓÚÑ\s]{3,40}\|\s*")


@dataclass(slots=True)
class WebSyncResult:
    """Resultado de exportar publicaciones y sincronizar con Git."""

    exported_count: int
    committed: bool = False
    pushed: bool = False
    message: str = ""


def _slugify(text: str, draft_id: int) -> str:
    normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", normalized.lower()).strip("-")
    base = cleaned[:64].strip("-") or "nota"
    return f"{base}-{draft_id}"


def _extract_article_structure(draft: DraftPost, slogan: str) -> tuple[str, str, list[str]]:
    """Convierte un borrador publicado en titular, entradilla y párrafos de portal web."""
    lines = [line.strip() for line in draft.caption.splitlines()]

    # Filtrar líneas de cierre/atribución/eslogan del formato de Facebook
    filtered_lines: list[str] = []
    for line in lines:
        if not line:
            if filtered_lines and filtered_lines[-1] != "":
                filtered_lines.append("")
            continue
        if slogan and line == slogan.strip():
            continue
        if line.startswith("ℹ️ Vía:"):
            continue
        if re.match(r"^[^\w\n]{0,4}#[A-Za-zÁÉÍÓÚáéíóúÑñ0-9_]+$", line):
            continue
        if any(
            marker in line
            for marker in (
                "Seguimos dando puntual seguimiento",
                "Comparte esta nota para mantener",
                "Te leemos en los comentarios",
                "Preservemos la memoria",
                "Deja tu comentario",
                "Sigue toda la cobertura deportiva",
                "Toma precauciones si transitas",
                "Información en proceso; actualizaremos",
                "Más cobertura de México y Nayarit",
                "Impulsemos el talento",
                "¿Piensas asistir?",
                "¿Pasa algo similar en tu colonia?",
                "La Audiencia Zumba: tu reporte también es noticia.",
            )
        ):
            continue
        filtered_lines.append(line)

    raw_blocks = [b.strip() for b in "\n".join(filtered_lines).split("\n\n") if b.strip()]
    first_block = raw_blocks[0] if raw_blocks else (draft.title or "Nota informativa")
    clean_headline = _HEADER_PREFIX_RE.sub("", first_block).strip()
    if draft.title and len(draft.title.strip()) >= 8:
        clean_headline = draft.title.strip()

    body_blocks = raw_blocks[1:] if len(raw_blocks) > 1 else []
    # Quitar frases de transición editorial cortas que terminan en ':'
    paragraphs: list[str] = []
    for block in body_blocks:
        sub_lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if sub_lines and sub_lines[0].endswith(":") and len(sub_lines[0]) < 80:
            lower_lead = sub_lines[0].lower()
            if not any(tag in lower_lead for tag in ("canales oficiales", "difundida por")):
                sub_lines = sub_lines[1:]
        joined = " ".join(sub_lines).strip()
        if joined:
            paragraphs.append(joined)

    if not paragraphs and draft.raw_body.strip():
        paragraphs = [p.strip() for p in draft.raw_body.splitlines() if p.strip()]

    if not paragraphs and clean_headline:
        paragraphs = [clean_headline]

    lead = paragraphs[0] if paragraphs else clean_headline
    if len(lead) > 220:
        lead = f"{lead[:217].rstrip()}..."

    return clean_headline, lead, paragraphs


class WebPortalExporter:
    """Exporta notas publicadas a JSON/media y sincroniza por Git para despliegue en Vercel."""

    def __init__(self, settings: Settings, db: Database) -> None:
        self.settings = settings
        self.db = db
        self._lock = asyncio.Lock()

    @property
    def repo_dir(self) -> Path:
        return Path(self.settings.web_repo_path).resolve()

    def export_posts(self) -> int:
        """Genera data/posts.json y copia medios locales al repositorio del portal web."""
        repo = self.repo_dir
        if not repo.exists():
            raise FileNotFoundError(f"No existe la carpeta del portal web: {repo}")

        data_file = repo / "data" / "posts.json"
        media_dir = repo / "public" / "media"
        data_file.parent.mkdir(parents=True, exist_ok=True)
        media_dir.mkdir(parents=True, exist_ok=True)

        published = self.db.list_drafts(status=DraftStatus.PUBLISHED, limit=200)
        articles: list[dict[str, object]] = []

        for draft in published:
            if (draft.fb_post_id or "").startswith("dryrun_") and not self.settings.dry_run:
                continue
            title, lead, paragraphs = _extract_article_structure(draft, self.settings.page_slogan)
            slug = _slugify(title, draft.id)

            media_entries: list[dict[str, str]] = []
            image_count = 0
            for idx, src_str in enumerate(draft.local_media_paths):
                src_path = Path(src_str)
                if not src_path.is_file():
                    continue
                ext = src_path.suffix.lower() or ".jpg"
                media_type = "video" if ext in _VIDEO_EXTENSIONS else "image"
                if media_type == "image":
                    if draft.single_photo_only and image_count >= 1:
                        continue
                    image_count += 1
                target_name = f"post-{draft.id}-{idx}{ext}"
                target_path = media_dir / target_name
                if not target_path.exists() or target_path.stat().st_size != src_path.stat().st_size:
                    shutil.copy2(src_path, target_path)
                media_entries.append({"type": media_type, "url": f"/media/{target_name}"})

            if not media_entries:
                for img_url in draft.image_urls[:2]:
                    if "fbcdn" not in img_url and "scontent" not in img_url:
                        media_entries.append({"type": "image", "url": img_url})

            articles.append(
                {
                    "id": draft.id,
                    "slug": slug,
                    "title": title,
                    "lead": lead,
                    "paragraphs": paragraphs,
                    "category": draft.category.value,
                    "publishedAt": draft.published_at or draft.created_at,
                    "fbPostId": draft.fb_post_id,
                    "media": media_entries,
                    "slogan": self.settings.page_slogan,
                }
            )

        existing_site = {}
        existing_posts = None
        if data_file.is_file():
            try:
                old_json = json.loads(data_file.read_text(encoding="utf-8"))
                existing_site = dict(old_json.get("site") or {})
                existing_posts = old_json.get("posts")
            except ValueError:
                pass

        site_obj = {
            "name": "Zumbido Informativo",
            "tagline": "Zumbando la Noticia en Nayarit y México",
            "domain": self.settings.web_site_domain.rstrip("/"),
            "facebookPageUrl": f"https://www.facebook.com/{self.settings.fb_page_id or '1511578112037084'}",
        }
        old_site_cmp = {k: v for k, v in existing_site.items() if k != "updatedAt"}
        if existing_posts == articles and old_site_cmp == site_obj and "updatedAt" in existing_site:
            site_obj["updatedAt"] = existing_site["updatedAt"]
        else:
            site_obj["updatedAt"] = datetime.now(UTC).isoformat(timespec="seconds")

        payload = {
            "site": site_obj,
            "posts": articles,
        }
        data_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return len(articles)

    def _git_sync_blocking(self, commit_message: str) -> WebSyncResult:
        count = self.export_posts()
        repo = self.repo_dir
        if not (repo / ".git").exists():
            return WebSyncResult(
                exported_count=count,
                message="Exportado localmente (la carpeta web aún no tiene repositorio git).",
            )

        status_proc = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        )
        if not status_proc.stdout.strip():
            return WebSyncResult(
                exported_count=count,
                committed=False,
                pushed=False,
                message="Sin cambios nuevos para subir al portal web.",
            )

        if not self.settings.web_auto_push:
            return WebSyncResult(
                exported_count=count,
                message="Exportado al portal web (WEB_AUTO_PUSH=false).",
            )

        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, capture_output=True, text=True)
        commit_proc = subprocess.run(
            ["git", "-C", str(repo), "commit", "-m", commit_message],
            capture_output=True,
            text=True,
            check=False,
        )
        if commit_proc.returncode != 0:
            return WebSyncResult(
                exported_count=count,
                message=f"No se pudo hacer commit en portal web: {commit_proc.stderr.strip()}",
            )

        remotes = subprocess.run(
            ["git", "-C", str(repo), "remote"],
            capture_output=True,
            text=True,
            check=False,
        )
        if not remotes.stdout.strip():
            return WebSyncResult(
                exported_count=count,
                committed=True,
                pushed=False,
                message="Commit creado localmente; falta configurar el repositorio remoto en GitHub.",
            )

        push_proc = subprocess.run(
            ["git", "-C", str(repo), "push", "-u", "origin", "main"],
            capture_output=True,
            text=True,
            check=False,
        )
        if push_proc.returncode != 0:
            return WebSyncResult(
                exported_count=count,
                committed=True,
                pushed=False,
                message=f"Commit local listo, pero falló git push: {push_proc.stderr.strip()}",
            )

        return WebSyncResult(
            exported_count=count,
            committed=True,
            pushed=True,
            message=f"Portal web actualizado y enviado a GitHub/Vercel ({count} notas).",
        )

    async def sync_and_push(self, commit_message: str | None = None) -> WebSyncResult:
        """Exporta artículos y hace commit+push al repositorio web de forma segura."""
        async with self._lock:
            msg = commit_message or "chore: actualizar publicaciones del portal web"
            try:
                return await asyncio.to_thread(self._git_sync_blocking, msg)
            except Exception as exc:
                logger.exception("Error sincronizando portal web")
                return WebSyncResult(exported_count=0, message=f"Error en sincronización web: {exc}")
