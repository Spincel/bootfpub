"""Aplicación web Starlette para gestionar fuentes y borradores desde el navegador."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlencode

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.models import DraftPost, SourceType
from bootfpub.publishers.facebook_graph import FacebookPagePublisher, FacebookPublishError
from bootfpub.scheduler import SourceMonitorService
from bootfpub.web.templates import render_dashboard

logger = logging.getLogger(__name__)


def _redirect_with_flash(
    message: str,
    kind: str = "info",
    status: str | None = None,
) -> RedirectResponse:
    params: dict[str, str] = {"msg": message, "kind": kind}
    if status:
        params["status"] = status
    return RedirectResponse(url=f"/?{urlencode(params)}", status_code=303)


def create_web_app(
    settings: Settings,
    db: Database,
    publisher: FacebookPagePublisher,
    monitor: SourceMonitorService,
    telegram_controller: Any = None,
    telegram_bot: Any = None,
) -> Starlette:
    """Construye la app web local conectada a la base de datos y servicios de bootfpub."""

    async def dashboard(request: Request) -> HTMLResponse:
        status = request.query_params.get("status")
        msg = request.query_params.get("msg")
        kind = request.query_params.get("kind", "info")
        sources = db.list_sources()
        drafts = db.list_drafts(limit=30)
        html = render_dashboard(
            settings=settings,
            sources=sources,
            drafts=drafts,
            status_filter=status,
            flash_message=msg,
            flash_kind=kind,
        )
        return HTMLResponse(content=html)

    async def add_source(request: Request) -> RedirectResponse:
        form = await request.form()
        clean_name = str(form.get("name") or "").strip()
        clean_url = str(form.get("url") or "").strip()
        raw_type = str(form.get("source_type") or "").strip()
        auto_publish = str(form.get("auto_publish") or "") == "true"

        if not clean_name or not clean_url.startswith(("http://", "https://")):
            return _redirect_with_flash("Ingresa un nombre y una URL válida (http:// o https://).", "error")

        existing = db.get_source_by_url(clean_url)
        if existing:
            return _redirect_with_flash(
                f"Esa URL ya está registrada como #{existing.id} ({existing.name}).",
                "error",
            )

        try:
            src_type = SourceType(raw_type)
        except ValueError:
            return _redirect_with_flash("Tipo de fuente inválido.", "error")

        created = db.add_source(
            name=clean_name,
            source_type=src_type,
            url=clean_url,
            auto_publish=auto_publish,
        )
        return _redirect_with_flash(f"Fuente #{created.id} ({created.name}) agregada.")

    async def toggle_source(request: Request) -> RedirectResponse:
        source_id = int(request.path_params["source_id"])
        src = db.get_source(source_id)
        if not src:
            return _redirect_with_flash(f"No existe la fuente #{source_id}.", "error")
        db.toggle_source(source_id, not src.enabled)
        estado = "activada" if not src.enabled else "pausada"
        return _redirect_with_flash(f"Fuente #{source_id} ({src.name}) {estado}.")

    async def toggle_auto(request: Request) -> RedirectResponse:
        source_id = int(request.path_params["source_id"])
        src = db.get_source(source_id)
        if not src:
            return _redirect_with_flash(f"No existe la fuente #{source_id}.", "error")
        db.toggle_source_auto_publish(source_id, not src.auto_publish)
        modo = "auto-publicar" if not src.auto_publish else "aprobación en Telegram"
        return _redirect_with_flash(f"Fuente #{source_id} ({src.name}) cambiada a {modo}.")

    async def delete_source(request: Request) -> RedirectResponse:
        source_id = int(request.path_params["source_id"])
        if not db.delete_source(source_id):
            return _redirect_with_flash(f"No existe la fuente #{source_id}.", "error")
        return _redirect_with_flash(f"Fuente #{source_id} eliminada.")

    async def check_sources_now(request: Request) -> RedirectResponse:
        chat_id = settings.telegram_admin_chat_id or (
            settings.telegram_allowed_user_ids[0] if settings.telegram_allowed_user_ids else None
        )

        async def notify_draft(draft: DraftPost) -> None:
            if telegram_controller and telegram_bot and chat_id:
                await telegram_controller.send_draft_preview(telegram_bot, chat_id, draft)

        async def notify_alert(text: str) -> None:
            if telegram_bot and chat_id:
                await telegram_bot.send_message(chat_id=chat_id, text=text)

        summary = await monitor.poll_all_sources(
            on_new_draft=notify_draft,
            on_alert=notify_alert,
        )
        msg = (
            f"Revisión completada: {summary.checked_sources} fuente(s), "
            f"{len(summary.new_drafts)} borrador(es) nuevo(s), "
            f"{len(summary.auto_published)} auto-publicado(s), "
            f"{len(summary.errors)} error(es)."
        )
        kind = "error" if summary.errors and not summary.new_drafts else "info"
        return _redirect_with_flash(msg, kind=kind)

    async def update_caption(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        form = await request.form()
        caption = str(form.get("caption") or "")
        if not db.update_draft_caption(draft_id, caption):
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        return _redirect_with_flash(f"Texto actualizado para el borrador #{draft_id}.")

    async def publish_draft(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        form = await request.form()
        caption_val = form.get("caption")
        if isinstance(caption_val, str) and caption_val.strip():
            db.update_draft_caption(draft_id, caption_val)

        draft = db.get_draft(draft_id)
        if not draft:
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        try:
            fb_id = await publisher.publish_draft(draft)
        except FacebookPublishError as exc:
            db.mark_draft_failed(draft_id, str(exc))
            return _redirect_with_flash(f"Error publicando #{draft_id}: {exc}", "error")

        db.mark_draft_published(draft_id, fb_id)
        label = "Simulado (DRY_RUN)" if settings.dry_run else "Publicado en Facebook"
        return _redirect_with_flash(f"{label}: borrador #{draft_id} -> {fb_id}")

    async def discard_draft(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        if not db.mark_draft_discarded(draft_id):
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        return _redirect_with_flash(f"Borrador #{draft_id} descartado.")

    routes = [
        Route("/", dashboard, methods=["GET"]),
        Route("/sources", add_source, methods=["POST"]),
        Route("/sources/check", check_sources_now, methods=["POST"]),
        Route("/sources/{source_id:int}/toggle", toggle_source, methods=["POST"]),
        Route("/sources/{source_id:int}/auto", toggle_auto, methods=["POST"]),
        Route("/sources/{source_id:int}/delete", delete_source, methods=["POST"]),
        Route("/drafts/{draft_id:int}/caption", update_caption, methods=["POST"]),
        Route("/drafts/{draft_id:int}/publish", publish_draft, methods=["POST"]),
        Route("/drafts/{draft_id:int}/discard", discard_draft, methods=["POST"]),
    ]
    return Starlette(routes=routes)
