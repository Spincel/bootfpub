"""Aplicación web Starlette para gestionar fuentes, enfoques, filtros y borradores."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from bootfpub.backup import create_full_backup
from bootfpub.config import Settings, update_env_values
from bootfpub.content_scheduler import (
    compute_next_occurrence_utc,
    compute_spaced_slot_utc,
    format_local_schedule,
    parse_local_time_hhmm,
)
from bootfpub.db import Database
from bootfpub.extractors.source_discovery import (
    SourceDiscoveryError,
    discover_source_from_url,
)
from bootfpub.media_watermark import DEFAULT_LOGO_PATH, crop_image_top
from bootfpub.image_creator import create_editorial_image
from bootfpub.models import DraftPost, PostCategory, SourceType
from bootfpub.publishers.facebook_graph import FacebookPagePublisher, FacebookPublishError
from bootfpub.publishers.publish_flow import publish_draft_with_fallback
from bootfpub.publishers.web_exporter import WebPortalExporter
from bootfpub.qr_generator import generate_branded_qr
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
    web_exporter: WebPortalExporter | None = None,
    env_path: Path = Path(".env"),
) -> Starlette:
    """Construye la app web local conectada a la base de datos y servicios de bootfpub."""

    async def dashboard(request: Request) -> HTMLResponse:
        status = request.query_params.get("status")
        msg = request.query_params.get("msg")
        kind = request.query_params.get("kind", "info")
        sources = db.list_sources()
        drafts = db.list_drafts(limit=40)
        word_filters = db.list_word_filters()
        logo_bank = db.list_logo_bank()
        routines = db.list_daily_routines()
        html = render_dashboard(
            settings=settings,
            sources=sources,
            drafts=drafts,
            word_filters=word_filters,
            logo_bank=logo_bank,
            routines=routines,
            status_filter=status,
            flash_message=msg,
            flash_kind=kind,
        )
        return HTMLResponse(content=html)

    async def add_source(request: Request) -> RedirectResponse:
        form = await request.form()
        raw_name = str(form.get("name") or "").strip()
        raw_url = str(form.get("url") or "").strip()
        raw_type = str(form.get("source_type") or "auto").strip()
        raw_cat = str(form.get("default_category") or PostCategory.AUTO.value).strip()
        auto_publish = str(form.get("auto_publish") or "") == "true"
        include_attribution = str(form.get("include_attribution") or "") == "true"

        if not raw_url.startswith(("http://", "https://")):
            return _redirect_with_flash("Ingresa una URL válida que empiece con http:// o https://.", "error")

        try:
            default_cat = PostCategory(raw_cat)
        except ValueError:
            default_cat = PostCategory.AUTO

        preferred = raw_type if raw_type in (SourceType.FACEBOOK.value, SourceType.RSS.value) else None
        if preferred is None or not raw_name:
            try:
                discovered = await discover_source_from_url(raw_url, preferred_type=preferred)
                final_name = raw_name or discovered.name
                final_type = SourceType(preferred) if preferred else discovered.source_type
                final_url = discovered.url
            except SourceDiscoveryError as exc:
                return _redirect_with_flash(str(exc), "error")
        else:
            final_name = raw_name
            final_type = SourceType(preferred)
            final_url = raw_url

        existing = db.get_source_by_url(final_url)
        if existing:
            return _redirect_with_flash(
                f"Esa URL ya está registrada como #{existing.id} ({existing.name}).",
                "error",
            )

        created = db.add_source(
            name=final_name,
            source_type=final_type,
            url=final_url,
            auto_publish=auto_publish,
            include_attribution=include_attribution,
            default_category=default_cat,
        )
        return _redirect_with_flash(
            f"Fuente #{created.id} ({created.name}) agregada como {created.source_type.value.upper()}."
        )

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

    async def toggle_attribution(request: Request) -> RedirectResponse:
        source_id = int(request.path_params["source_id"])
        src = db.get_source(source_id)
        if not src:
            return _redirect_with_flash(f"No existe la fuente #{source_id}.", "error")
        db.toggle_source_attribution(source_id, not src.include_attribution)
        estado = "con referencia de fuente" if not src.include_attribution else "sin referencia de fuente"
        return _redirect_with_flash(f"Fuente #{source_id} ({src.name}) configurada {estado}.")

    async def update_source_category(request: Request) -> RedirectResponse:
        source_id = int(request.path_params["source_id"])
        form = await request.form()
        raw_cat = str(form.get("default_category") or PostCategory.AUTO.value)
        try:
            category = PostCategory(raw_cat)
        except ValueError:
            return _redirect_with_flash("Categoría inválida.", "error")
        if not db.update_source_category(source_id, category):
            return _redirect_with_flash(f"No existe la fuente #{source_id}.", "error")
        return _redirect_with_flash(f"Enfoque actualizado para la fuente #{source_id}.")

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

        async def notify_trending(draft: DraftPost, matched_sources: list[str]) -> None:
            if telegram_controller and telegram_bot and chat_id:
                await telegram_controller.send_trending_published_notice(
                    telegram_bot,
                    chat_id,
                    draft,
                    matched_sources,
                )

        summary = await monitor.poll_all_sources(
            on_new_draft=notify_draft,
            on_alert=notify_alert,
            on_trending_published=notify_trending,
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
        return _redirect_with_flash(f"Texto actualizado (con filtro aplicado) para el borrador #{draft_id}.")

    async def update_draft_category(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        form = await request.form()
        raw_cat = str(form.get("category") or PostCategory.NOTICIA.value)
        include_attr = str(form.get("include_attribution") or "") == "true"
        try:
            category = PostCategory(raw_cat)
        except ValueError:
            return _redirect_with_flash("Categoría inválida.", "error")
        updated = db.update_draft_category(
            draft_id,
            category,
            include_attribution=include_attr,
            slogan=settings.page_slogan,
        )
        if not updated:
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        return _redirect_with_flash(f"Borrador #{draft_id} redactado con enfoque {category.value}.")

    async def publish_draft(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        form = await request.form()
        caption_val = form.get("caption")
        if isinstance(caption_val, str) and caption_val.strip():
            db.update_draft_caption(draft_id, caption_val)

        draft = db.get_draft(draft_id)
        if not draft:
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        outcome = await publish_draft_with_fallback(
            db,
            publisher,
            draft,
            web_exporter=web_exporter,
            commit_msg=f"feat: publicar nota #{draft_id}",
        )
        if not outcome.published_anywhere:
            return _redirect_with_flash(
                f"Error publicando #{draft_id}: {outcome.fb_error or outcome.web_error}",
                "error",
            )
        badge = outcome.badge(has_web=web_exporter is not None)
        label = "Simulado (DRY_RUN)" if settings.dry_run else badge
        return _redirect_with_flash(f"{label} · Borrador #{draft_id}")

    async def generate_draft_image(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        draft = db.get_draft(draft_id)
        if not draft:
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        first_line = next((ln.strip() for ln in draft.caption.splitlines() if ln.strip()), "")
        out_path = settings.downloads_path / f"ai_draft_{draft_id}.jpg"
        await create_editorial_image(
            headline=draft.title or first_line or draft.source_name,
            summary=draft.raw_body or draft.caption,
            category=draft.category,
            output_path=out_path,
            settings=settings,
        )
        db.replace_draft_photo(draft_id, str(out_path))
        return _redirect_with_flash(f"Imagen editorial creada con las especificaciones para borrador #{draft_id}.")

    async def publish_draft_web(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        form = await request.form()
        caption_val = form.get("caption")
        if isinstance(caption_val, str) and caption_val.strip():
            db.update_draft_caption(draft_id, caption_val)

        draft = db.get_draft(draft_id)
        if not draft:
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")

        web_id = f"web_only_{draft_id}"
        db.mark_draft_published(draft_id, web_id)
        if web_exporter:
            asyncio.create_task(web_exporter.sync_and_push(f"feat: publicar nota #{draft_id} en portal web"))
            return _redirect_with_flash(f"Publicado en el portal web (sin FB): borrador #{draft_id}")
        return _redirect_with_flash(
            f"Marcado para portal web (#{draft_id}), aunque WEB_REPO_PATH no está configurado."
        )

    async def check_fb_page(request: Request) -> RedirectResponse:
        ok, message = await publisher.verify_page_access()
        if not ok:
            message += " → Para actualizarla, abre la pestaña «📲 Respaldo, FB y Filtros», genera un token nuevo hoy en Graph API Explorer y pégalo en «🔌 Conectar / Cambiar Página de Facebook»."
        return _redirect_with_flash(message, "info" if ok else "error")

    async def connect_fb_page(request: Request) -> RedirectResponse:
        form = await request.form()
        token = str(form.get("page_token") or "").strip()
        page_hint = str(form.get("page_hint") or "").strip()
        try:
            page_id, page_name, page_token = await publisher.resolve_page_connection(
                token,
                page_hint,
                app_id=settings.fb_app_id,
                app_secret=settings.fb_app_secret,
            )
        except FacebookPublishError as exc:
            err_txt = str(exc)
            if "190" in err_txt or "invalidated" in err_txt.lower():
                err_txt = (
                    "Ese token ya venció o pertenece a la sesión anterior. "
                    "En Graph API Explorer pulsa primero «Generate Access Token» / «Obtener token de página» "
                    "(marcando pages_show_list y pages_manage_posts), selecciona 'Zumbido Noticias' y copia el token NUEVO."
                )
            return _redirect_with_flash(f"No se pudo conectar la Página de Facebook: {err_txt}", "error")

        publisher.page_id = page_id
        publisher.access_token = page_token
        settings.fb_page_id = page_id
        settings.fb_page_access_token = page_token
        if env_path.is_file():
            update_env_values(
                {"FB_PAGE_ID": page_id, "FB_PAGE_ACCESS_TOKEN": page_token},
                env_path=env_path,
            )
        return _redirect_with_flash(
            f"✅ Página conectada: '{page_name}' (ID: {page_id}). Token guardado y activo."
        )

    async def republish_draft_fb(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        draft = db.get_draft(draft_id)
        if not draft:
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        try:
            new_fb_id = await publisher.publish_draft(draft)
        except FacebookPublishError as exc:
            return _redirect_with_flash(f"No se pudo re-publicar #{draft_id} en FB: {exc}", "error")
        db.mark_draft_published(draft_id, new_fb_id)
        if web_exporter:
            asyncio.create_task(web_exporter.sync_and_push(f"chore: re-publicar nota #{draft_id} en nueva página"))
        return _redirect_with_flash(f"♻️ Nota #{draft_id} re-publicada en Facebook -> {new_fb_id}")

    async def create_backup_post(request: Request) -> RedirectResponse:
        res = await asyncio.to_thread(create_full_backup, settings, db, include_media=True)
        size_mb = res.size_bytes / (1024 * 1024)
        return _redirect_with_flash(
            f"💾 Respaldo guardado ({res.zip_path.name}): {res.published_count} notas publicadas, "
            f"{res.media_count} archivos ({size_mb:.2f} MB)."
        )

    async def download_backup(request: Request) -> FileResponse:
        res = await asyncio.to_thread(create_full_backup, settings, db, include_media=True)
        return FileResponse(res.zip_path, media_type="application/zip", filename=res.zip_path.name)

    async def schedule_draft_route(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        draft = db.get_draft(draft_id)
        if not draft:
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        form = await request.form()
        mode = str(form.get("mode") or "time").strip()
        raw_time = str(form.get("publish_time") or "").strip()
        if mode == "auto" or not raw_time:
            slot_utc = compute_spaced_slot_utc(
                db,
                settings.min_publish_interval_minutes,
                min_delay_minutes=max(1, settings.min_publish_interval_minutes),
            )
            db.schedule_draft(draft_id, slot_utc)
            return _redirect_with_flash(
                f"⏳ Borrador #{draft_id} programado automáticamente para {format_local_schedule(slot_utc)}."
            )
        parsed = parse_local_time_hhmm(raw_time)
        if not parsed:
            return _redirect_with_flash("Hora inválida. Usa formato HH:MM (ej. 09:00 o 18:30).", "error")
        slot_utc, label = compute_next_occurrence_utc(parsed[0], parsed[1])
        db.schedule_draft(draft_id, slot_utc)
        return _redirect_with_flash(f"⏰ Borrador #{draft_id} programado para {label}.")

    async def add_routine_route(request: Request) -> RedirectResponse:
        form = await request.form()
        kind = "consejo" if str(form.get("kind") or "") == "consejo" else "historia"
        raw_time = str(form.get("daily_time") or "").strip()
        topic = str(form.get("topic") or "").strip()
        parsed = parse_local_time_hhmm(raw_time)
        if not parsed:
            return _redirect_with_flash("Hora inválida para la rutina. Ej: 09:00 o 19:30.", "error")
        hhmm = f"{parsed[0]:02d}:{parsed[1]:02d}"
        routine = db.create_daily_routine(kind=kind, daily_time=hhmm, topic=topic)
        return _redirect_with_flash(f"🔁 Rutina diaria #{routine.id} ({kind}) creada a las {hhmm}.")

    async def toggle_routine_route(request: Request) -> RedirectResponse:
        routine_id = int(request.path_params["routine_id"])
        r = db.get_daily_routine(routine_id)
        if not r:
            return _redirect_with_flash("No existe esa rutina.", "error")
        db.toggle_daily_routine(routine_id, not r.enabled)
        return _redirect_with_flash(f"Rutina #{routine_id} {'pausada' if r.enabled else 'activada'}.")

    async def delete_routine_route(request: Request) -> RedirectResponse:
        routine_id = int(request.path_params["routine_id"])
        if not db.delete_daily_routine(routine_id):
            return _redirect_with_flash("No existe esa rutina.", "error")
        return _redirect_with_flash(f"Rutina #{routine_id} eliminada.")

    async def sync_portal(request: Request) -> RedirectResponse:
        if not web_exporter:
            return _redirect_with_flash("Exportador web no configurado.", "error")
        res = await web_exporter.sync_and_push("chore: sincronización manual desde panel web")
        return _redirect_with_flash(res.message)

    async def qr_image(request: Request) -> FileResponse:
        qr_url = f"https://t.me/{settings.telegram_bot_username}?start=reporte"
        out_path = settings.downloads_path / "qr_buzon_zumbido.png"
        if not out_path.is_file():
            generate_branded_qr(qr_url, out_path)
        return FileResponse(out_path, media_type="image/png", filename="qr_buzon_zumbido.png")

    async def brand_logo(request: Request) -> Response:
        if DEFAULT_LOGO_PATH.is_file():
            return FileResponse(DEFAULT_LOGO_PATH, media_type="image/jpeg")
        return Response(status_code=404)

    async def draft_media(request: Request) -> Response:
        draft_id = int(request.path_params["draft_id"])
        index = int(request.path_params["index"])
        draft = db.get_draft(draft_id)
        if not draft or index < 0 or index >= len(draft.local_media_paths):
            return Response(status_code=404)
        file_path = Path(draft.local_media_paths[index])
        if not file_path.is_file():
            return Response(status_code=404)
        return FileResponse(file_path)

    async def toggle_draft_photos(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        updated = db.toggle_draft_single_photo(draft_id)
        if not updated:
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        msg = "Borrador ajustado a 1 sola foto." if updated.single_photo_only else "Borrador ajustado a todas las fotos."
        return _redirect_with_flash(msg)

    async def crop_draft_photo(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        mode = str(request.path_params["mode"])
        draft = db.get_draft(draft_id)
        if not draft:
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        video_exts = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
        first_img = next(
            (Path(p) for p in draft.local_media_paths if Path(p).is_file() and Path(p).suffix.lower() not in video_exts),
            None,
        )
        if not first_img:
            return _redirect_with_flash("Este borrador no tiene una imagen local para recortar.", "error")
        fraction = 0.50 if mode == "top" else 0.72
        crop_image_top(first_img, keep_top_fraction=fraction, watermark_enabled=settings.watermark_enabled)
        label = "mitad superior (50%)" if mode == "top" else "franja inferior (72%)"
        return _redirect_with_flash(f"Imagen de borrador #{draft_id} recortada ({label}).")

    async def clear_draft_media(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        if not db.clear_draft_media(draft_id):
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        return _redirect_with_flash(f"Imágenes quitadas del borrador #{draft_id}.")

    async def discard_draft(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        if not db.mark_draft_discarded(draft_id):
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        return _redirect_with_flash(f"Borrador #{draft_id} descartado.")

    async def unpublish_draft(request: Request) -> RedirectResponse:
        draft_id = int(request.path_params["draft_id"])
        draft = db.get_draft(draft_id)
        if not draft:
            return _redirect_with_flash(f"No existe el borrador #{draft_id}.", "error")
        try:
            await publisher.delete_post(draft.fb_post_id or "")
        except FacebookPublishError as exc:
            return _redirect_with_flash(f"No pude eliminar de Facebook #{draft_id}: {exc}", "error")
        db.mark_draft_discarded(draft_id)
        if web_exporter:
            asyncio.create_task(web_exporter.sync_and_push(f"chore: retirar publicación #{draft_id}"))
        return _redirect_with_flash(f"Publicación #{draft_id} eliminada de Facebook y del portal web.")

    async def add_word_filter(request: Request) -> RedirectResponse:
        form = await request.form()
        word = str(form.get("word") or "").strip()
        replacement = str(form.get("replacement") or "").strip()
        if not word or not replacement:
            return _redirect_with_flash("Indica la palabra y su reemplazo.", "error")
        rule = db.add_word_filter(word, replacement)
        return _redirect_with_flash(f"Filtro guardado: {rule.word} -> {rule.replacement}")

    async def delete_word_filter(request: Request) -> RedirectResponse:
        filter_id = int(request.path_params["filter_id"])
        if not db.delete_word_filter(filter_id):
            return _redirect_with_flash("No existe ese filtro.", "error")
        return _redirect_with_flash("Regla de filtro eliminada.")

    async def logo_bank_image(request: Request) -> Response:
        logo_id = int(request.path_params["logo_id"])
        entry = db.get_logo_bank_entry(logo_id)
        if not entry:
            return Response(status_code=404)
        p = Path(entry.image_path)
        if not p.is_file():
            return Response(status_code=404)
        return FileResponse(p, media_type="image/png")

    async def delete_logo_bank(request: Request) -> RedirectResponse:
        logo_id = int(request.path_params["logo_id"])
        if not db.delete_logo_bank_entry(logo_id):
            return _redirect_with_flash("No existe ese logo en el banco.", "error")
        return _redirect_with_flash("Logo eliminado del banco de logos.")

    routes = [
        Route("/", dashboard, methods=["GET"]),
        Route("/brand/logo.jpg", brand_logo, methods=["GET"]),
        Route("/media/{draft_id:int}/{index:int}", draft_media, methods=["GET"]),
        Route("/qr.png", qr_image, methods=["GET"]),
        Route("/sources", add_source, methods=["POST"]),
        Route("/sources/check", check_sources_now, methods=["POST"]),
        Route("/facebook/check", check_fb_page, methods=["POST"]),
        Route("/facebook/connect", connect_fb_page, methods=["POST"]),
        Route("/backup/create", create_backup_post, methods=["POST"]),
        Route("/backup/download", download_backup, methods=["GET"]),
        Route("/routines", add_routine_route, methods=["POST"]),
        Route("/routines/{routine_id:int}/toggle", toggle_routine_route, methods=["POST"]),
        Route("/routines/{routine_id:int}/delete", delete_routine_route, methods=["POST"]),
        Route("/portal/sync", sync_portal, methods=["POST"]),
        Route("/sources/{source_id:int}/toggle", toggle_source, methods=["POST"]),
        Route("/sources/{source_id:int}/auto", toggle_auto, methods=["POST"]),
        Route("/sources/{source_id:int}/attribution", toggle_attribution, methods=["POST"]),
        Route("/sources/{source_id:int}/category", update_source_category, methods=["POST"]),
        Route("/sources/{source_id:int}/delete", delete_source, methods=["POST"]),
        Route("/drafts/{draft_id:int}/caption", update_caption, methods=["POST"]),
        Route("/drafts/{draft_id:int}/category", update_draft_category, methods=["POST"]),
        Route("/drafts/{draft_id:int}/photos/toggle", toggle_draft_photos, methods=["POST"]),
        Route("/drafts/{draft_id:int}/photos/crop/{mode:str}", crop_draft_photo, methods=["POST"]),
        Route("/drafts/{draft_id:int}/photos/clear", clear_draft_media, methods=["POST"]),
        Route("/drafts/{draft_id:int}/generate-image", generate_draft_image, methods=["POST"]),
        Route("/drafts/{draft_id:int}/publish", publish_draft, methods=["POST"]),
        Route("/drafts/{draft_id:int}/schedule", schedule_draft_route, methods=["POST"]),
        Route("/drafts/{draft_id:int}/publish-web", publish_draft_web, methods=["POST"]),
        Route("/drafts/{draft_id:int}/republish-fb", republish_draft_fb, methods=["POST"]),
        Route("/drafts/{draft_id:int}/unpublish", unpublish_draft, methods=["POST"]),
        Route("/drafts/{draft_id:int}/discard", discard_draft, methods=["POST"]),
        Route("/filters", add_word_filter, methods=["POST"]),
        Route("/filters/{filter_id:int}/delete", delete_word_filter, methods=["POST"]),
        Route("/logos/{logo_id:int}/image", logo_bank_image, methods=["GET"]),
        Route("/logos/{logo_id:int}/delete", delete_logo_bank, methods=["POST"]),
    ]
    return Starlette(routes=routes)
