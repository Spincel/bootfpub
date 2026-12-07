"""Controlador del Bot de Telegram para enviar links, editar textos y aprobar publicaciones."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from bootfpub.backup import create_full_backup
from bootfpub.config import Settings
from bootfpub.content_scheduler import (
    compute_next_occurrence_utc,
    compute_spaced_slot_utc,
    format_local_schedule,
    generate_creative_content,
    parse_local_time_hhmm,
    run_scheduled_tick,
)
from bootfpub.db import Database
from bootfpub.editorial import prepare_content_for_draft
from bootfpub.extractors.fb_scraper import (
    FacebookAuthRequiredError,
    extract_single_facebook_post,
)
from bootfpub.extractors.source_discovery import (
    SourceDiscoveryError,
    discover_source_from_url,
)
from bootfpub.extractors.web_article import (
    canonicalize_url,
    extract_urls_from_text,
    extract_web_article,
    is_facebook_url,
    make_external_id,
)
from bootfpub.media_watermark import crop_image_top, stamp_watermark
from bootfpub.image_creator import create_editorial_image
from bootfpub.models import (
    CATEGORY_LABELS,
    DraftPost,
    DraftStatus,
    ExtractedContent,
    PostCategory,
    SourceType,
    describe_source_age,
)
from bootfpub.publishers.facebook_graph import FacebookPagePublisher, FacebookPublishError
from bootfpub.publishers.publish_flow import publish_draft_with_fallback
from bootfpub.publishers.web_exporter import WebPortalExporter
from bootfpub.qr_generator import generate_branded_qr
from bootfpub.scheduler import SourceMonitorService

logger = logging.getLogger(__name__)

_VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


def _parse_category_prefix(raw_text: str) -> tuple[PostCategory | None, str]:
    """Si el texto inicia con 'leyenda:', 'deportes ', etc., extrae la categoría."""
    stripped = raw_text.strip()
    if not stripped:
        return None, ""
    first, *rest = stripped.split(maxsplit=1)
    candidate = first.rstrip(":").lower()
    valid = {c.value for c in PostCategory if c != PostCategory.AUTO}
    if candidate in valid and rest:
        return PostCategory(candidate), rest[0].strip()
    return None, stripped


def _count_draft_media(draft: DraftPost) -> tuple[int, int]:
    """Cuenta imágenes y videos locales disponibles en el borrador."""
    images = 0
    videos = 0
    for raw_path in draft.local_media_paths:
        suffix = Path(raw_path).suffix.lower()
        if suffix in _VIDEO_EXTENSIONS:
            videos += 1
        else:
            images += 1
    return images, videos


def _build_schedule_keyboard(draft_id: int, kind: str = "historia") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🚀 Publicar ya", callback_data=f"pub:{draft_id}"),
                InlineKeyboardButton("⏳ Espaciar auto", callback_data=f"schedauto:{draft_id}"),
            ],
            [
                InlineKeyboardButton("🕒 Elegir hora (hoy/mañana)", callback_data=f"schedpick:{draft_id}:once:{kind}"),
            ],
            [
                InlineKeyboardButton("🔁 Todos los días a una hora", callback_data=f"schedpick:{draft_id}:daily:{kind}"),
            ],
        ]
    )


def build_draft_keyboard(draft: DraftPost) -> InlineKeyboardMarkup:
    """Construye los botones de acción y enfoque para un borrador pendiente."""
    image_count, _ = _count_draft_media(draft)
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton("✅ Publicar en FB", callback_data=f"pub:{draft.id}"),
            InlineKeyboardButton("🌐 Solo web", callback_data=f"pubweb:{draft.id}"),
            InlineKeyboardButton("⏰ Programar", callback_data=f"sched:{draft.id}"),
        ],
        [
            InlineKeyboardButton("✏️ Editar texto", callback_data=f"edit:{draft.id}"),
        ],
        [
            InlineKeyboardButton("📰 Noticia", callback_data=f"cat:{draft.id}:noticia"),
            InlineKeyboardButton("📜 Historia", callback_data=f"cat:{draft.id}:leyenda"),
            InlineKeyboardButton("💡 Consejo", callback_data=f"cat:{draft.id}:consejo"),
        ],
        [
            InlineKeyboardButton("⚽ Deportes", callback_data=f"cat:{draft.id}:deportes"),
            InlineKeyboardButton("🚨 Suceso", callback_data=f"cat:{draft.id}:suceso"),
            InlineKeyboardButton("🇲🇽 Nacional", callback_data=f"cat:{draft.id}:nacional"),
        ],
        [
            InlineKeyboardButton("🎭 Cultura", callback_data=f"cat:{draft.id}:cultura"),
            InlineKeyboardButton("📣 Audiencia Zumba", callback_data=f"cat:{draft.id}:comunidad"),
        ],
        [
            InlineKeyboardButton(
                "🏷 Quitar origen" if draft.include_attribution else "🏷 Agregar origen",
                callback_data=f"attr:{draft.id}",
            ),
            InlineKeyboardButton("🗑 Descartar", callback_data=f"disc:{draft.id}"),
        ],
    ]
    if image_count > 1:
        fb_count = min(image_count, 10)
        photo_btn_label = (
            f"📸 Publicar todas ({fb_count})"
            if draft.single_photo_only
            else f"🖼 Solo 1 foto (lleva {fb_count})"
        )
        rows.append([InlineKeyboardButton(photo_btn_label, callback_data=f"photos:{draft.id}")])
    if image_count >= 1:
        rows.append([
            InlineKeyboardButton("✂️ Recortar abajo", callback_data=f"cropb:{draft.id}"),
            InlineKeyboardButton("🖼 Mitad superior", callback_data=f"cropt:{draft.id}"),
        ])
        rows.append([
            InlineKeyboardButton("📷 Cambiar foto", callback_data=f"chpic:{draft.id}"),
            InlineKeyboardButton("🎨 Crear imagen", callback_data=f"mkimg:{draft.id}"),
            InlineKeyboardButton("🗑 Quitar foto", callback_data=f"nopic:{draft.id}"),
        ])
    else:
        rows.append([
            InlineKeyboardButton("🎨 Crear imagen", callback_data=f"mkimg:{draft.id}"),
            InlineKeyboardButton("📷 Agregar foto", callback_data=f"chpic:{draft.id}"),
        ])
    if draft.link_url:
        rows.append([InlineKeyboardButton("🔗 Ver nota original", url=draft.link_url)])
    return InlineKeyboardMarkup(rows)


def format_draft_preview(draft: DraftPost, dry_run: bool) -> str:
    """Formatea el texto de vista previa enviado a Telegram con preguntas contextuales."""
    mode_tag = "🧪 [MODO PRUEBA DRY_RUN]\n" if dry_run else ""
    cat_label = CATEGORY_LABELS.get(draft.category, draft.category.value)
    ref_part = f" · Origen: {draft.source_name}" if draft.include_attribution else ""
    header = f"{mode_tag}Borrador #{draft.id} · {cat_label} · Zumbido Informativo{ref_part}"

    image_count, video_count = _count_draft_media(draft)
    questions: list[str] = []
    if draft.category_uncertain:
        questions.append(
            "❓ No detecté con seguridad qué categoría es. "
            "Elige un enfoque abajo (Noticia, Leyenda, Deportes, Suceso, Nacional, Cultura o La Audiencia Zumba)."
        )

    clean_source = (draft.source_name or "").strip()
    if clean_source.lower() not in ("", "telegram", "facebook", "zumbido informativo"):
        if draft.include_attribution:
            questions.append(
                f"✅ Origen incluido: «{clean_source}» (puedes quitarlo con «🏷 Quitar origen»)."
            )
        else:
            questions.append(
                f"❓ Detecté posible origen («{clean_source}»). ¿Quieres agregarlo a la nota? Usa «🏷 Agregar origen» abajo."
            )

    if image_count > 1:
        fb_count = min(image_count, 10)
        if draft.single_photo_only:
            questions.append(
                f"🖼 Configurado para publicar solo 1 foto de {image_count} disponibles (puedes cambiarlo abajo)."
            )
        else:
            questions.append(
                f"❓ Este post trae {image_count} fotos (publicará {fb_count}). ¿Las dejamos todas o solo 1?"
            )

    if (
        draft.link_url
        and "facebook.com" not in draft.link_url
        and "fb.com" not in draft.link_url
        and not draft.include_attribution
    ):
        questions.append("🔗 Trae enlace externo oculto; si activas «🏷 Agregar origen» también se incluirá.")

    media_info: list[str] = []
    age_label, is_old = describe_source_age(draft.source_published_at, draft.created_at)
    if is_old:
        questions.append(f"⏳ Nota antigua ({age_label}). Verifica si sigue vigente antes de publicar.")
    else:
        media_info.append(f"🕒 {age_label}")
    if video_count > 0:
        media_info.append("🎬 Video a publicar en FB y web: 1")
    elif image_count > 1:
        publish_count = 1 if draft.single_photo_only else min(image_count, 10)
        media_info.append(
            f"📸 Fotos a publicar en FB y web: {publish_count} de {image_count} adjuntas (máx. 10 en FB)"
        )
    elif image_count == 1:
        media_info.append("🖼 Foto a publicar en FB y web: 1")
    elif draft.image_urls:
        media_info.append(f"🖼 Imagen detectada: {draft.image_urls[0]}")
    if draft.include_attribution and draft.link_url:
        media_info.append(f"🔗 Enlace de referencia: {draft.link_url}")

    caption_preview = draft.caption.strip() or "(Sin texto todavía. Usa 'Editar texto' para escribir uno)"
    if len(caption_preview) > 3000:
        caption_preview = f"{caption_preview[:2997]}..."

    sections = [header]
    if questions:
        sections.append("\n".join(questions))
    sections.append(caption_preview)
    if media_info:
        sections.append("\n".join(media_info))
    return "\n\n".join(sections)


class TelegramController:
    """Maneja comandos, mensajes compartidos, fotos y aprobaciones en Telegram."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        publisher: FacebookPagePublisher,
        monitor: SourceMonitorService,
        web_exporter: WebPortalExporter | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.publisher = publisher
        self.monitor = monitor
        self.web_exporter = web_exporter

    def is_authorized(self, user_id: int | None) -> bool:
        """Verifica si el usuario está en la lista blanca de administradores."""
        if user_id is None:
            return False
        if not self.settings.telegram_allowed_user_ids:
            return False
        return user_id in self.settings.telegram_allowed_user_ids

    async def _reject_unauthorized(self, update: Update) -> None:
        user_id = update.effective_user.id if update.effective_user else "desconocido"
        msg = (
            f"⛔ No tienes permiso para usar este bot.\n"
            f"Tu ID de usuario en Telegram es: {user_id}\n"
            f"Agrégalo en TELEGRAM_ALLOWED_USER_IDS dentro del archivo .env si eres el administrador."
        )
        if update.effective_message:
            await update.effective_message.reply_text(msg)

    def _admin_chat_id(self) -> int | None:
        if self.settings.telegram_admin_chat_id:
            return self.settings.telegram_admin_chat_id
        if self.settings.telegram_allowed_user_ids:
            return self.settings.telegram_allowed_user_ids[0]
        return None

    async def _check_citizen_allowed(self, update: Update) -> bool:
        if not self.settings.public_submissions_enabled:
            await self._reject_unauthorized(update)
            return False
        user = update.effective_user
        if not user or self.db.is_user_blocked(user.id):
            if update.effective_message:
                await update.effective_message.reply_text("⛔ Tu cuenta no tiene permiso para enviar reportes.")
            return False
        if self.db.count_recent_submissions(user.id, minutes=60) >= self.settings.public_submissions_hourly_limit:
            if update.effective_message:
                await update.effective_message.reply_text(
                    "⏳ Has alcanzado el límite de envíos por hora. Intenta de nuevo más tarde."
                )
            return False
        return True

    async def _deliver_draft(
        self,
        bot: Any,
        sender_chat_id: int,
        sender_user: Any,
        draft: DraftPost,
        is_citizen: bool,
        reply_target: Any,
    ) -> None:
        if not is_citizen:
            await self.send_draft_preview(bot, sender_chat_id, draft)
            return

        self.db.record_submission(sender_user.id)
        await reply_target.reply_text(
            "🦟 ¡Gracias! Tu nota, foto o reporte ya llegó a la sección «La Audiencia Zumba» "
            "de Zumbido Informativo para revisión y aprobación."
        )
        admin_id = self._admin_chat_id()
        if admin_id:
            uname = f"@{sender_user.username}" if getattr(sender_user, "username", None) else getattr(sender_user, "first_name", "Usuario")
            await bot.send_message(
                chat_id=admin_id,
                text=(
                    f"📩 Nuevo reporte ciudadano recibido de {uname} "
                    f"(ID: {sender_user.id} · bloquear si es spam: /bloquear {sender_user.id})"
                ),
            )
            await self.send_draft_preview(bot, admin_id, draft)

    async def send_draft_preview(
        self,
        bot: Any,
        chat_id: int,
        draft: DraftPost,
    ) -> None:
        """Envía el borrador a Telegram con su imagen (si hay) y botones de aprobación."""
        text = format_draft_preview(draft, self.settings.dry_run)
        keyboard = build_draft_keyboard(draft)

        sent_msg = None
        existing_local = [Path(p) for p in draft.local_media_paths if Path(p).is_file()]
        local_video = next((p for p in existing_local if p.suffix.lower() in _VIDEO_EXTENSIONS), None)
        local_photo = next((p for p in existing_local if p.suffix.lower() not in _VIDEO_EXTENSIONS), None)

        if local_video and len(text) <= 1000:
            try:
                with local_video.open("rb") as fh:
                    sent_msg = await bot.send_video(
                        chat_id=chat_id,
                        video=fh,
                        caption=text,
                        reply_markup=keyboard,
                        supports_streaming=True,
                    )
            except Exception as exc:
                logger.warning("No se pudo enviar video local a Telegram (%s): %s", local_video, exc)

        if sent_msg is None and local_photo:
            try:
                if len(text) <= 1000:
                    with local_photo.open("rb") as fh:
                        sent_msg = await bot.send_photo(
                            chat_id=chat_id,
                            photo=fh,
                            caption=text,
                            reply_markup=keyboard,
                        )
                else:
                    with local_photo.open("rb") as fh:
                        await bot.send_photo(
                            chat_id=chat_id,
                            photo=fh,
                            caption=f"🖼 Imagen para Borrador #{draft.id}",
                        )
            except Exception as exc:
                logger.warning("No se pudo enviar foto local a Telegram (%s): %s", local_photo, exc)

        if sent_msg is None and draft.image_urls and len(text) <= 1000 and not local_photo:
            try:
                sent_msg = await bot.send_photo(
                    chat_id=chat_id,
                    photo=draft.image_urls[0],
                    caption=text,
                    reply_markup=keyboard,
                )
            except Exception as exc:
                logger.warning("No se pudo enviar URL de foto a Telegram (%s): %s", draft.image_urls[0], exc)

        if sent_msg is None:
            sent_msg = await bot.send_message(
                chat_id=chat_id,
                text=text,
                reply_markup=keyboard,
                disable_web_page_preview=False,
            )

        self.db.set_draft_telegram_message(draft.id, chat_id, sent_msg.message_id)

    async def send_trending_published_notice(
        self,
        bot: Any,
        chat_id: int,
        draft: DraftPost,
        matched_sources: list[str],
    ) -> None:
        """Notifica discretamente en Telegram una auto-publicación y sus canales."""
        mode_tag = "🧪 [DRY_RUN] " if self.settings.dry_run else ""
        fb_id = str(draft.fb_post_id or "")
        fb_ok = bool(fb_id) and not fb_id.startswith("web_only_")
        portal_ok = bool(self.web_exporter) or fb_id.startswith("web_only_")
        channels_badge = f"FB {'✅' if fb_ok else '❌'} · Portal {'✅' if portal_ok else '➖'}"
        sources_txt = ", ".join(matched_sources[:3])
        if len(matched_sources) > 3:
            sources_txt += f" (+{len(matched_sources) - 3})"
        header = (
            f"{mode_tag}🔥 Auto-publicado #{draft.id} ({len(matched_sources)} medios: {sources_txt})\n"
            f"{channels_badge}"
        )
        body = f"{header}\n\n{draft.caption}".strip()
        if len(body) > 3800:
            body = f"{body[:3797]}..."

        del_label = "🗑 Retirar del portal" if not fb_ok else "🗑 Eliminar de Facebook y Portal"
        buttons: list[list[InlineKeyboardButton]] = [
            [InlineKeyboardButton(del_label, callback_data=f"unpub:{draft.id}")]
        ]
        if fb_ok and fb_id and not fb_id.startswith("dryrun_"):
            buttons.append([InlineKeyboardButton("🔗 Ver en Facebook", url=f"https://www.facebook.com/{fb_id}")])
        elif portal_ok and self.settings.web_site_domain:
            buttons.append([InlineKeyboardButton("🌐 Ver Portal", url=self.settings.web_site_domain.rstrip("/"))])
        keyboard = InlineKeyboardMarkup(buttons)

        existing_local = [Path(p) for p in draft.local_media_paths if Path(p).is_file()]
        local_photo = next((p for p in existing_local if p.suffix.lower() not in _VIDEO_EXTENSIONS), None)
        if local_photo and len(body) <= 1000:
            try:
                with local_photo.open("rb") as fh:
                    await bot.send_photo(chat_id=chat_id, photo=fh, caption=body, reply_markup=keyboard)
                return
            except Exception as exc:
                logger.warning("No se pudo enviar foto de notificación trending (%s): %s", local_photo, exc)
        elif local_photo:
            try:
                with local_photo.open("rb") as fh:
                    await bot.send_photo(chat_id=chat_id, photo=fh, caption=f"🖼 Imagen publicada (#{draft.id})")
            except Exception as exc:
                logger.warning("No se pudo enviar foto adjunta trending (%s): %s", local_photo, exc)

        await bot.send_message(chat_id=chat_id, text=body, reply_markup=keyboard)

    # --- Comandos ---

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id if update.effective_user else None
        if not self.is_authorized(user_id):
            if self.settings.public_submissions_enabled:
                await update.effective_message.reply_text(
                    "🦟 ¡Bienvenido al Buzón Ciudadano «La Audiencia Zumba» de Zumbido Informativo!\n\n"
                    "Puedes enviarnos por aquí:\n"
                    "• Una noticia, denuncia ciudadana, reporte vecinal, suceso o historia.\n"
                    "• Fotos o videos con una breve descripción de lo ocurrido.\n"
                    "• Un enlace de noticia.\n\n"
                    "Tu envío llegará de forma privada a nuestra redacción para ser revisado antes de publicarse en la sección La Audiencia Zumba."
                )
            else:
                await self._reject_unauthorized(update)
            return

        mode = "PRUEBA (DRY_RUN=true)" if self.settings.dry_run else "PRODUCCIÓN (publica en FB)"
        text = (
            f"👋 Bot listo para gestionar tu Página de Facebook.\n"
            f"Estado actual: {mode}\n\n"
            "📌 Cómo compartir contenido al instante:\n"
            "• Envíame cualquier link de noticia o publicación de Facebook.\n"
            "• Envíame una foto o video con tus apuntes (y lo redacto con estilo serio).\n"
            "• Envíame texto o usa /redactar <tema> para armar una nota desde cero.\n\n"
            "🛠 Comandos de monitoreo y buzón:\n"
            "/fuentes — Ver perfiles/páginas/RSS monitoreados\n"
            "/agregar https://... — Agregar fuente detectando nombre y tipo solo con el link\n"
            "/agregar_fb Nombre | https://facebook.com/... — Agregar perfil o página FB\n"
            "/agregar_rss Nombre | https://sitio.com/rss — Agregar feed RSS\n"
            "/pausar <id> | /activar <id> | /eliminar <id> — Gestionar fuentes\n"
            "/revisar — Buscar notas nuevas ahora mismo\n"
            "/pendientes — Ver cola de borradores sin publicar\n"
            "/creaimagen <tema o #id> — Crear imagen editorial con nuestras especificaciones\n"
            "/estado — Verificar estado de Facebook y portal web\n"
            "/sincronizar — Actualizar el portal web en GitHub/Vercel\n"
            "/qr — Obtener el código QR del buzón ciudadano para tu página\n"
            "/bloquear <id> | /desbloquear <id> — Bloquear remitentes de spam\n"
            "/cancelar — Cancelar edición de texto actual"
        )
        await update.effective_message.reply_text(text)

    async def cmd_sources(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        sources = self.db.list_sources()
        if not sources:
            await update.effective_message.reply_text(
                "No hay fuentes configuradas todavía.\n"
                "Usa:\n"
                "/agregar_fb El Universal | https://www.facebook.com/ElUniversalOnline\n"
                "/agregar_rss Mi Medio | https://ejemplo.com/rss.xml"
            )
            return
        lines = ["📚 Fuentes configuradas:"]
        for src in sources:
            state = "✅ Activa" if src.enabled else "⏸ Pausada"
            cat_label = CATEGORY_LABELS.get(src.default_category, src.default_category.value)
            last = src.last_checked_at or "nunca"
            lines.append(
                f"#{src.id} [{src.source_type.value.upper()}] {src.name} — {state} · {cat_label}\n"
                f"   {src.url}\n"
                f"   Última revisión: {last}"
            )
        await update.effective_message.reply_text("\n".join(lines))

    async def _add_source_common(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        source_type: SourceType | None,
        usage_hint: str,
    ) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return

        raw_args = " ".join(context.args or []).strip()
        name_part = ""
        if "|" in raw_args:
            name_part, url_part = [p.strip() for p in raw_args.split("|", 1)]
        else:
            urls = extract_urls_from_text(raw_args)
            if not urls:
                await update.effective_message.reply_text(f"Uso correcto:\n{usage_hint}")
                return
            url_part = urls[0]
            name_part = raw_args.replace(url_part, "").strip()

        if not url_part.startswith("http"):
            await update.effective_message.reply_text(f"La URL debe empezar con http:// o https://\n{usage_hint}")
            return

        resolved_type = source_type
        resolved_url = url_part
        resolved_name = name_part

        if resolved_type is None or not resolved_name:
            try:
                discovered = await discover_source_from_url(
                    url_part,
                    preferred_type=source_type.value if source_type else None,
                )
                resolved_type = resolved_type or discovered.source_type
                resolved_url = discovered.url
                if not resolved_name:
                    resolved_name = discovered.name
            except SourceDiscoveryError as exc:
                await update.effective_message.reply_text(f"⚠️ {exc}")
                return

        existing = self.db.get_source_by_url(resolved_url)
        if existing:
            await update.effective_message.reply_text(
                f"Esa URL ya existe como fuente #{existing.id} ({existing.name})."
            )
            return

        assert resolved_type is not None
        src = self.db.add_source(name=resolved_name, source_type=resolved_type, url=resolved_url)
        await update.effective_message.reply_text(
            f"✅ Fuente #{src.id} agregada ({src.source_type.value}): {src.name}\n{src.url}"
        )

    async def cmd_add_auto(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._add_source_common(
            update,
            context,
            None,
            "/agregar https://www.facebook.com/pagina (o URL de sitio/RSS)",
        )

    async def cmd_add_fb(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._add_source_common(
            update,
            context,
            SourceType.FACEBOOK,
            "/agregar_fb https://www.facebook.com/pagina (el nombre es opcional)",
        )

    async def cmd_add_rss(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._add_source_common(
            update,
            context,
            SourceType.RSS,
            "/agregar_rss https://sitio.com/rss (el nombre es opcional)",
        )

    async def cmd_toggle_source(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        enabled: bool,
    ) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        if not context.args or not context.args[0].isdigit():
            await update.effective_message.reply_text("Indica el ID numérico de la fuente. Ej: /pausar 1")
            return
        src_id = int(context.args[0])
        if not self.db.toggle_source(src_id, enabled):
            await update.effective_message.reply_text(f"No encontré la fuente #{src_id}.")
            return
        verb = "activada" if enabled else "pausada"
        await update.effective_message.reply_text(f"✅ Fuente #{src_id} {verb}.")

    async def cmd_pause_source(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.cmd_toggle_source(update, context, enabled=False)

    async def cmd_enable_source(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.cmd_toggle_source(update, context, enabled=True)

    async def cmd_delete_source(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        if not context.args or not context.args[0].isdigit():
            await update.effective_message.reply_text("Indica el ID numérico de la fuente. Ej: /eliminar 1")
            return
        src_id = int(context.args[0])
        if not self.db.delete_source(src_id):
            await update.effective_message.reply_text(f"No encontré la fuente #{src_id}.")
            return
        await update.effective_message.reply_text(f"🗑 Fuente #{src_id} eliminada.")

    async def cmd_check_now(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        chat_id = update.effective_chat.id
        status_msg = await update.effective_message.reply_text("🔎 Revisando fuentes activas...")

        async def notify_draft(draft: DraftPost) -> None:
            await self.send_draft_preview(context.bot, chat_id, draft)

        async def notify_alert(text: str) -> None:
            await context.bot.send_message(chat_id=chat_id, text=text)

        async def notify_trending(draft: DraftPost, matched_sources: list[str]) -> None:
            await self.send_trending_published_notice(context.bot, chat_id, draft, matched_sources)

        summary = await self.monitor.poll_all_sources(
            on_new_draft=notify_draft,
            on_alert=notify_alert,
            on_trending_published=notify_trending,
        )
        await status_msg.edit_text(
            f"✅ Revisión completa.\n"
            f"• Fuentes revisadas: {summary.checked_sources}\n"
            f"• Nuevos borradores: {len(summary.new_drafts)}\n"
            f"• Publicados auto: {len(summary.auto_published)}\n"
            f"• Errores: {len(summary.errors)}"
        )

    async def cmd_queue(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        pending = self.db.list_drafts(status=DraftStatus.PENDING, limit=10)
        if not pending:
            await update.effective_message.reply_text("🎉 No tienes borradores pendientes por aprobar.")
            return
        chat_id = update.effective_chat.id
        for draft in reversed(pending):
            await self.send_draft_preview(context.bot, chat_id, draft)

    async def cmd_cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        user_id = update.effective_user.id
        self.db.clear_editing_draft(user_id)
        self.db.clear_dialog_state(user_id)
        await update.effective_message.reply_text("Edición y asistente cancelados.")

    async def cmd_consejo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        raw_topic = " ".join(context.args or []).strip()
        user = update.effective_user
        msg = update.effective_message
        if raw_topic:
            wait_msg = await msg.reply_text("💡 Creando Consejo Viral con IA e imagen...")
            content = await generate_creative_content(kind="consejo", topic=raw_topic, settings=self.settings, db=self.db)
            draft = self.db.create_draft(
                content=content,
                include_attribution=False,
                category=PostCategory.CONSEJO,
                slogan=self.settings.page_slogan,
            )
            await wait_msg.delete()
            await self.send_draft_preview(context.bot, msg.chat_id, draft)
            await msg.reply_text(
                f"⏰ ¿Cómo programamos el Consejo #{draft.id}?",
                reply_markup=_build_schedule_keyboard(draft.id, "consejo"),
            )
            return

        if user:
            self.db.set_dialog_state(user.id, "await_consejo", {"kind": "consejo"})
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("✨ Crear consejo con IA ahora", callback_data="wizard_ai:consejo")],
                [InlineKeyboardButton("🔁 Programar rutina diaria (pedir hora)", callback_data="wizard_daily:consejo")],
            ]
        )
        await msg.reply_text(
            "💡 *Sección Consejos Virales*\n"
            "Envíame un texto, foto o video para convertirlo en consejo viral, o elige una opción rápida:",
            reply_markup=kb,
        )

    async def cmd_historia(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        raw_topic = " ".join(context.args or []).strip()
        user = update.effective_user
        msg = update.effective_message
        if raw_topic:
            wait_msg = await msg.reply_text("🎬 Creando Historia con IA e imagen...")
            content = await generate_creative_content(kind="historia", topic=raw_topic, settings=self.settings, db=self.db)
            draft = self.db.create_draft(
                content=content,
                include_attribution=False,
                category=PostCategory.LEYENDA,
                slogan=self.settings.page_slogan,
            )
            await wait_msg.delete()
            await self.send_draft_preview(context.bot, msg.chat_id, draft)
            await msg.reply_text(
                f"⏰ ¿Cómo programamos la Historia #{draft.id}?",
                reply_markup=_build_schedule_keyboard(draft.id, "historia"),
            )
            return

        if user:
            self.db.set_dialog_state(user.id, "await_story", {"kind": "historia"})
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("✨ Crear historia con IA ahora", callback_data="wizard_ai:historia")],
                [InlineKeyboardButton("🔁 Programar rutina diaria (pedir hora)", callback_data="wizard_daily:historia")],
            ]
        )
        await msg.reply_text(
            "🎬 *Sección Historias (video, foto o relato)*\n"
            "Envíame ahora el *video*, *foto* o *texto* de tu historia y te preguntaré a qué hora o si quieres publicarlo todos los días:",
            reply_markup=kb,
        )

    async def cmd_programados(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        scheduled = self.db.list_scheduled_drafts(limit=15)
        routines = self.db.list_daily_routines()
        lines = [
            f"⏰ *Programación y Espaciado* (mín. {self.settings.min_publish_interval_minutes} min entre publicaciones)\n"
        ]
        if scheduled:
            lines.append("*En cola por salir:*")
            for d in scheduled:
                lines.append(
                    f"• #{d.id} [{CATEGORY_LABELS.get(d.category, d.category.value)}] → {format_local_schedule(d.scheduled_for)}"
                )
        else:
            lines.append("• Sin borradores programados en espera.")

        lines.append("\n*Rutinas diarias activas:*")
        buttons: list[list[InlineKeyboardButton]] = []
        if routines:
            for r in routines:
                state = "✅" if r.enabled else "⏸"
                kind_lbl = "💡 Consejo Viral" if r.kind == "consejo" else "🎬 Historia"
                lines.append(f"• #{r.id} {state} {kind_lbl} · {r.daily_time} diario ({r.topic or 'IA automática'})")
                buttons.append(
                    [
                        InlineKeyboardButton(
                            f"{'⏸ Pausar' if r.enabled else '▶️ Activar'} #{r.id}",
                            callback_data=f"rtog:{r.id}",
                        ),
                        InlineKeyboardButton(f"🗑 Borrar #{r.id}", callback_data=f"rdel:{r.id}"),
                    ]
                )
        else:
            lines.append("• Sin rutinas diarias (usa /consejo o /historia para crear una).")

        await update.effective_message.reply_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(buttons) if buttons else None,
        )

    # --- Mensajes directos (links, fotos, texto) ---

    async def handle_photo_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        is_admin = self.is_authorized(user.id if user else None)
        if not is_admin and not await self._check_citizen_allowed(update):
            return

        msg = update.effective_message
        photo = msg.photo[-1]
        tg_file = await context.bot.get_file(photo.file_id)
        self.settings.downloads_path.mkdir(parents=True, exist_ok=True)
        local_path = self.settings.downloads_path / f"tg_{msg.chat_id}_{msg.message_id}.jpg"
        await tg_file.download_to_drive(custom_path=str(local_path))

        if is_admin and user:
            edit_state = self.db.get_editing_state(user.id)
            if edit_state and edit_state[1] == "photo":
                target_draft_id = edit_state[0]
                if self.settings.watermark_enabled:
                    stamp_watermark(local_path)
                updated = self.db.replace_draft_photo(target_draft_id, str(local_path))
                self.db.clear_editing_draft(user.id)
                if updated:
                    await msg.reply_text(f"📷 Foto actualizada para borrador #{updated.id}.")
                    await self.send_draft_preview(context.bot, msg.chat_id, updated)
                else:
                    await msg.reply_text("El borrador ya no existe.")
                return

        dialog_state = self.db.get_dialog_state(user.id) if (is_admin and user) else None
        dialog_flow = dialog_state[0] if dialog_state else None
        caption_text = (msg.caption or "").strip()
        urls = extract_urls_from_text(caption_text)
        chosen_cat, clean_body = _parse_category_prefix(caption_text)
        if is_admin and chosen_cat is None and dialog_flow == "await_story":
            chosen_cat = PostCategory.LEYENDA
        elif is_admin and chosen_cat is None and dialog_flow == "await_consejo":
            chosen_cat = PostCategory.CONSEJO
        elif not is_admin and chosen_cat is None:
            chosen_cat = PostCategory.COMUNIDAD
        source_label = "Telegram" if is_admin else "Buzón Ciudadano"
        content = ExtractedContent(
            external_id=make_external_id("tgphoto", f"{msg.chat_id}:{msg.message_id}"),
            source_name=source_label,
            body=clean_body,
            link_url=canonicalize_url(urls[0]) if urls else None,
            local_media_paths=[str(local_path)],
        )
        content = await prepare_content_for_draft(content, self.settings, category_hint=chosen_cat, db=self.db)
        draft = self.db.create_draft(
            content=content,
            include_attribution=False,
            custom_caption="" if not clean_body else None,
            category=chosen_cat,
            slogan=self.settings.page_slogan,
        )
        await self._deliver_draft(context.bot, msg.chat_id, user, draft, not is_admin, msg)
        if is_admin and user and dialog_flow in ("await_story", "await_consejo"):
            self.db.clear_dialog_state(user.id)
            kind = "consejo" if dialog_flow == "await_consejo" else "historia"
            await msg.reply_text(
                f"⏰ ¿A qué hora o con qué frecuencia publicamos #{draft.id}?",
                reply_markup=_build_schedule_keyboard(draft.id, kind),
            )

    async def handle_video_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        is_admin = self.is_authorized(user.id if user else None)
        if not is_admin and not await self._check_citizen_allowed(update):
            return

        msg = update.effective_message
        video = msg.video
        wait_msg = await msg.reply_text("⏳ Descargando video y preparando borrador...")
        try:
            tg_file = await context.bot.get_file(video.file_id)
            self.settings.downloads_path.mkdir(parents=True, exist_ok=True)
            local_path = self.settings.downloads_path / f"tg_{msg.chat_id}_{msg.message_id}.mp4"
            await tg_file.download_to_drive(custom_path=str(local_path))
        except Exception as exc:
            await wait_msg.edit_text(
                f"❌ No pude descargar el video (Telegram permite bots hasta 20 MB): {exc}"
            )
            return

        dialog_state = self.db.get_dialog_state(user.id) if (is_admin and user) else None
        dialog_flow = dialog_state[0] if dialog_state else None
        caption_text = (msg.caption or "").strip()
        urls = extract_urls_from_text(caption_text)
        chosen_cat, clean_body = _parse_category_prefix(caption_text)
        if is_admin and chosen_cat is None and dialog_flow == "await_story":
            chosen_cat = PostCategory.LEYENDA
        elif is_admin and chosen_cat is None and dialog_flow == "await_consejo":
            chosen_cat = PostCategory.CONSEJO
        elif not is_admin and chosen_cat is None:
            chosen_cat = PostCategory.COMUNIDAD
        source_label = "Telegram" if is_admin else "Buzón Ciudadano"
        content = ExtractedContent(
            external_id=make_external_id("tgvideo", f"{msg.chat_id}:{msg.message_id}"),
            source_name=source_label,
            body=clean_body,
            link_url=canonicalize_url(urls[0]) if urls else None,
            local_media_paths=[str(local_path)],
        )
        draft = self.db.create_draft(
            content=content,
            include_attribution=False,
            custom_caption="" if not clean_body else None,
            category=chosen_cat,
            slogan=self.settings.page_slogan,
        )
        await wait_msg.delete()
        await self._deliver_draft(context.bot, msg.chat_id, user, draft, not is_admin, msg)
        if is_admin and user and dialog_flow in ("await_story", "await_consejo"):
            self.db.clear_dialog_state(user.id)
            kind = "consejo" if dialog_flow == "await_consejo" else "historia"
            await msg.reply_text(
                f"⏰ ¿Cuándo programamos el video #{draft.id}?",
                reply_markup=_build_schedule_keyboard(draft.id, kind),
            )

    async def cmd_redactar(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        raw_text = " ".join(context.args or []).strip()
        if not raw_text:
            await update.effective_message.reply_text(
                "Escribe la idea o datos de la nota después del comando.\n"
                "Ejemplo: /redactar noticia El municipio inauguró hoy la nueva biblioteca..."
            )
            return
        chosen_cat, clean_body = _parse_category_prefix(raw_text)
        msg = update.effective_message
        content = ExtractedContent(
            external_id=make_external_id("tgredact", f"{msg.chat_id}:{msg.message_id}"),
            source_name="Telegram",
            body=clean_body,
        )
        content = await prepare_content_for_draft(content, self.settings, category_hint=chosen_cat, db=self.db)
        draft = self.db.create_draft(
            content=content,
            include_attribution=False,
            category=chosen_cat,
            slogan=self.settings.page_slogan,
        )
        await self.send_draft_preview(context.bot, msg.chat_id, draft)

    async def _generate_and_send_image_for_target(
        self,
        bot: Any,
        chat_id: int,
        msg: Any,
        target_arg: str,
    ) -> None:
        clean_arg = target_arg.strip()
        if clean_arg.lstrip("#").isdigit():
            draft_id = int(clean_arg.lstrip("#"))
            draft = self.db.get_draft(draft_id)
            if not draft:
                await msg.reply_text(f"No encontré el borrador #{draft_id}.")
                return
            wait_msg = await msg.reply_text(f"🎨 Creando imagen editorial para borrador #{draft_id}...")
            first_line = next((ln.strip() for ln in draft.caption.splitlines() if ln.strip()), "")
            out_path = self.settings.downloads_path / f"ai_draft_{draft.id}.jpg"
            await create_editorial_image(
                headline=draft.title or first_line or draft.source_name,
                summary=draft.raw_body or draft.caption,
                category=draft.category,
                output_path=out_path,
                settings=self.settings,
            )
            updated = self.db.replace_draft_photo(draft.id, str(out_path))
            await wait_msg.delete()
            if updated:
                await self.send_draft_preview(bot, chat_id, updated)
            return

        chosen_cat, topic = _parse_category_prefix(clean_arg)
        wait_msg = await msg.reply_text("🎨 Creando imagen y borrador editorial...")
        cat = chosen_cat or PostCategory.NOTICIA
        out_path = self.settings.downloads_path / f"ai_tg_{chat_id}_{msg.message_id}.jpg"
        await create_editorial_image(
            headline=topic,
            summary=topic,
            category=cat,
            output_path=out_path,
            settings=self.settings,
            custom_prompt=topic,
        )
        content = ExtractedContent(
            external_id=make_external_id("tgimg", f"{chat_id}:{msg.message_id}"),
            source_name="Telegram",
            title=topic[:120],
            body=topic,
            local_media_paths=[str(out_path)],
        )
        content = await prepare_content_for_draft(content, self.settings, category_hint=chosen_cat, db=self.db)
        draft = self.db.create_draft(
            content=content,
            include_attribution=False,
            category=chosen_cat,
            slogan=self.settings.page_slogan,
        )
        await wait_msg.delete()
        await self.send_draft_preview(bot, chat_id, draft)

    async def cmd_creaimagen(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        raw_arg = " ".join(context.args or []).strip()
        msg = update.effective_message
        if not raw_arg:
            await msg.reply_text(
                "🎨 Crea una imagen editorial con el estilo de Zumbido Informativo:\n"
                "• Para un borrador sin foto: /creaimagen #534\n"
                "• Desde un tema nuevo: /creaimagen Accidente vial en avenida Tecnológico"
            )
            return
        await self._generate_and_send_image_for_target(context.bot, msg.chat_id, msg, raw_arg)

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        ok, fb_msg = await self.publisher.verify_page_access()
        fb_icon = "✅" if ok else "❌"
        portal = self.settings.web_site_domain.rstrip("/")
        pending = len(self.db.list_drafts(status=DraftStatus.PENDING, limit=200))
        await update.effective_message.reply_text(
            f"🔌 Facebook {fb_icon}: {fb_msg}\n"
            f"🌐 Portal web: {portal}\n"
            f"🗂 Pendientes: {pending}"
        )

    async def handle_text_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        is_admin = self.is_authorized(user.id if user else None)
        if not is_admin and not await self._check_citizen_allowed(update):
            return

        msg = update.effective_message
        text = (msg.text or "").strip()
        if not text:
            return

        # 1. Verificar si el administrador está editando un borrador existente
        if is_admin and user:
            edit_state = self.db.get_editing_state(user.id)
            if edit_state is not None:
                editing_draft_id, edit_mode = edit_state
                if edit_mode == "photo":
                    await msg.reply_text(
                        f"📷 Estoy esperando una foto nueva para el borrador #{editing_draft_id} (o envía /cancelar)."
                    )
                    return
                updated = self.db.update_draft_caption(editing_draft_id, text)
                self.db.clear_editing_draft(user.id)
                if updated:
                    await msg.reply_text(f"✏️ Texto actualizado para borrador #{updated.id}.")
                    await self.send_draft_preview(context.bot, msg.chat_id, updated)
                else:
                    await msg.reply_text("El borrador ya no existe.")
                return

            dialog_state = self.db.get_dialog_state(user.id)
            if dialog_state is not None:
                flow, payload = dialog_state
                if flow == "await_time":
                    parsed = parse_local_time_hhmm(text)
                    if not parsed:
                        await msg.reply_text(
                            "No entendí esa hora. Escríbela por ejemplo como `09:00`, `18:30` o `7:30 pm` (o /cancelar)."
                        )
                        return
                    h, m = parsed
                    hhmm = f"{h:02d}:{m:02d}"
                    mode = str(payload.get("mode") or "once")
                    kind = str(payload.get("kind") or "historia")
                    target_draft_id = int(payload.get("draft_id") or 0)
                    self.db.clear_dialog_state(user.id)

                    if mode == "once" and target_draft_id > 0:
                        slot_utc, when_lbl = compute_next_occurrence_utc(h, m)
                        sched = self.db.schedule_draft(target_draft_id, slot_utc)
                        if sched:
                            await msg.reply_text(f"⏰ Borrador #{sched.id} programado para *{when_lbl}* (FB + Portal).")
                        else:
                            await msg.reply_text("Ese borrador ya no existe.")
                        return

                    attached = self.db.get_draft(target_draft_id) if target_draft_id > 0 else None
                    routine = self.db.create_daily_routine(
                        kind=kind,
                        daily_time=hhmm,
                        topic=str(payload.get("topic") or (attached.title or "" if attached else "")),
                        media_paths=attached.local_media_paths if attached else [],
                        caption=attached.raw_body or attached.caption if attached else "",
                    )
                    kind_lbl = "💡 Consejo Viral" if routine.kind == "consejo" else "🎬 Historia"
                    await msg.reply_text(
                        f"🔁 Rutina diaria #{routine.id} ({kind_lbl}) activada: todos los días a las *{hhmm}*."
                    )
                    return

                if flow in ("await_story", "await_consejo") and not extract_urls_from_text(text):
                    self.db.clear_dialog_state(user.id)
                    kind = "consejo" if flow == "await_consejo" else "historia"
                    cat = PostCategory.CONSEJO if kind == "consejo" else PostCategory.LEYENDA
                    wait_msg = await msg.reply_text("✨ Redactando y creando imagen con IA...")
                    content = await generate_creative_content(
                        kind=kind,
                        topic=text,
                        settings=self.settings,
                        db=self.db,
                    )
                    draft = self.db.create_draft(
                        content=content,
                        include_attribution=False,
                        category=cat,
                        slogan=self.settings.page_slogan,
                    )
                    await wait_msg.delete()
                    await self.send_draft_preview(context.bot, msg.chat_id, draft)
                    await msg.reply_text(
                        f"⏰ ¿Cuándo programamos #{draft.id}?",
                        reply_markup=_build_schedule_keyboard(draft.id, kind),
                    )
                    return

        if is_admin and text.lower().startswith(("crea imagen ", "crear imagen ")):
            topic_arg = text.split(maxsplit=2)[2].strip() if len(text.split(maxsplit=2)) == 3 else ""
            if topic_arg:
                await self._generate_and_send_image_for_target(context.bot, msg.chat_id, msg, topic_arg)
                return

        if not is_admin and len(text) < 12 and not extract_urls_from_text(text):
            await msg.reply_text(
                "✍️ Por favor describe un poco más tu reporte o noticia (qué ocurrió y dónde) "
                "para poder revisarlo y publicarlo."
            )
            return

        # 2. Detectar si el mensaje contiene una o más URLs
        urls = extract_urls_from_text(text)
        if urls:
            target_url = urls[0]
            user_note = text.replace(target_url, "").strip()
            wait_msg = await msg.reply_text("⏳ Procesando enlace...")
            try:
                content = await self._extract_from_shared_url(target_url)
            except FacebookAuthRequiredError as exc:
                await wait_msg.edit_text(f"⚠️ {exc}" if is_admin else "⚠️ No pude leer ese enlace de Facebook; intenta enviarnos el texto o foto directamente.")
                return
            except Exception as exc:
                logger.exception("Error extrayendo URL compartida: %s", target_url)
                await wait_msg.edit_text(f"❌ No pude leer el enlace: {exc}" if is_admin else "❌ No pude leer ese enlace; envíanos el texto o imagen directamente.")
                return

            if self.db.has_external_id(content.external_id):
                content.external_id = make_external_id(
                    "tglink",
                    f"{msg.chat_id}:{msg.message_id}:{content.external_id}",
                )

            if not is_admin:
                content.source_name = "Buzón Ciudadano"

            chosen_category: PostCategory | None = None
            if user_note:
                lower_note = user_note.lower()
                if lower_note in {c.value for c in PostCategory if c != PostCategory.AUTO}:
                    chosen_category = PostCategory(lower_note)
                elif not content.title:
                    content.title = user_note
                else:
                    content.body = f"{user_note}\n\n{content.body}".strip()

            if not is_admin and chosen_category is None:
                chosen_category = PostCategory.COMUNIDAD

            content = await prepare_content_for_draft(
                content,
                self.settings,
                category_hint=chosen_category,
                db=self.db,
            )
            draft = self.db.create_draft(
                content=content,
                include_attribution=self.settings.include_source_attribution if is_admin else False,
                category=chosen_category,
                slogan=self.settings.page_slogan,
            )
            await wait_msg.delete()
            await self._deliver_draft(context.bot, msg.chat_id, user, draft, not is_admin, msg)
            return

        # 3. Texto plano sin enlaces: redactar como nota seria con el estilo de la página
        chosen_cat, clean_body = _parse_category_prefix(text)
        if not is_admin and chosen_cat is None:
            chosen_cat = PostCategory.COMUNIDAD
        content = ExtractedContent(
            external_id=make_external_id("tgtext", f"{msg.chat_id}:{msg.message_id}"),
            source_name="Telegram" if is_admin else "Buzón Ciudadano",
            body=clean_body,
        )
        content = await prepare_content_for_draft(content, self.settings, category_hint=chosen_cat, db=self.db)
        draft = self.db.create_draft(
            content=content,
            include_attribution=False,
            category=chosen_cat,
            slogan=self.settings.page_slogan,
        )
        await self._deliver_draft(context.bot, msg.chat_id, user, draft, not is_admin, msg)

    async def _extract_from_shared_url(self, url: str) -> ExtractedContent:
        if is_facebook_url(url):
            return await extract_single_facebook_post(
                post_url=url,
                storage_state_path=self.settings.fb_session_path,
                downloads_dir=self.settings.downloads_path,
                headless=self.settings.fb_headless,
            )
        return await extract_web_article(url)

    # --- Botones inline ---

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not query or not query.data:
            return
        user_id = update.effective_user.id if update.effective_user else None
        if not self.is_authorized(user_id):
            await query.answer("No autorizado", show_alert=True)
            return

        parts = query.data.split(":")
        action = parts[0]

        if action == "wizard_ai" and len(parts) >= 2:
            kind = "consejo" if parts[1] == "consejo" else "historia"
            cat = PostCategory.CONSEJO if kind == "consejo" else PostCategory.LEYENDA
            if user_id is not None:
                self.db.clear_dialog_state(user_id)
            await query.answer("Generando con IA...")
            content = await generate_creative_content(kind=kind, topic="", settings=self.settings, db=self.db)
            draft = self.db.create_draft(
                content=content,
                include_attribution=False,
                category=cat,
                slogan=self.settings.page_slogan,
            )
            if query.message:
                await self.send_draft_preview(context.bot, query.message.chat_id, draft)
                await query.message.reply_text(
                    f"⏰ ¿Cuándo programamos #{draft.id}?",
                    reply_markup=_build_schedule_keyboard(draft.id, kind),
                )
            return

        if action == "wizard_daily" and len(parts) >= 2:
            kind = "consejo" if parts[1] == "consejo" else "historia"
            assert user_id is not None
            self.db.set_dialog_state(user_id, "await_time", {"draft_id": 0, "mode": "daily", "kind": kind})
            await query.answer("Escribe la hora diaria")
            if query.message:
                await query.message.reply_text(
                    f"🔁 ¿A qué hora quieres publicar *{'Consejos Virales' if kind == 'consejo' else 'Historias'}* TODOS LOS DÍAS?\n"
                    "Ejemplo: `09:00`, `14:30` o `7:30 pm` (o /cancelar)."
                )
            return

        if action in ("rtog", "rdel") and len(parts) >= 2 and parts[1].isdigit():
            routine_id = int(parts[1])
            routine = self.db.get_daily_routine(routine_id)
            if not routine:
                await query.answer("La rutina ya no existe", show_alert=True)
                return
            if action == "rtog":
                self.db.toggle_daily_routine(routine_id, not routine.enabled)
                await query.answer("Pausada" if routine.enabled else "Activada")
                if query.message:
                    await query.message.reply_text(
                        f"🔁 Rutina #{routine_id} {'pausada' if routine.enabled else 'activada'}."
                    )
            else:
                self.db.delete_daily_routine(routine_id)
                await query.answer("Rutina eliminada")
                if query.message:
                    await query.message.reply_text(f"🗑 Rutina diaria #{routine_id} eliminada.")
            return

        if len(parts) < 2 or not parts[1].isdigit():
            await query.answer("Acción no válida")
            return

        draft_id = int(parts[1])
        draft = self.db.get_draft(draft_id)
        if not draft:
            await query.answer("Borrador no encontrado", show_alert=True)
            return

        if action == "sched":
            kind = "consejo" if draft.category == PostCategory.CONSEJO else "historia"
            await query.answer("Elige horario")
            if query.message:
                await query.message.reply_text(
                    f"⏰ Programación para borrador #{draft_id} (espaciado mínimo: {self.settings.min_publish_interval_minutes} min):",
                    reply_markup=_build_schedule_keyboard(draft_id, kind),
                )
            return

        if action == "schedauto":
            slot_utc = compute_spaced_slot_utc(
                self.db,
                self.settings.min_publish_interval_minutes,
                min_delay_minutes=max(1, self.settings.min_publish_interval_minutes),
            )
            self.db.schedule_draft(draft_id, slot_utc)
            lbl = format_local_schedule(slot_utc)
            await query.answer(f"Programado {lbl}")
            await self._update_message_status(query, f"⏳ Borrador #{draft_id} programado automáticamente → {lbl}")
            return

        if action == "schedpick" and len(parts) >= 3:
            mode = parts[2]
            kind = parts[3] if len(parts) >= 4 else ("consejo" if draft.category == PostCategory.CONSEJO else "historia")
            assert user_id is not None
            self.db.set_dialog_state(
                user_id,
                "await_time",
                {"draft_id": draft_id, "mode": mode, "kind": kind},
            )
            await query.answer("Indica la hora")
            if query.message:
                freq = "TODOS LOS DÍAS" if mode == "daily" else "una vez (hoy o mañana)"
                await query.message.reply_text(
                    f"🕒 ¿A qué hora lo programo ({freq})?\nEjemplo: `09:00`, `18:30` o `7:30 pm` (o /cancelar)."
                )
            return

        if action == "attr":
            updated = self.db.update_draft_category(
                draft_id,
                draft.category,
                include_attribution=not draft.include_attribution,
                slogan=self.settings.page_slogan,
            )
            if updated:
                label = "Origen agregado" if updated.include_attribution else "Sin origen"
                await query.answer(label)
                preview = format_draft_preview(updated, self.settings.dry_run)
                keyboard = build_draft_keyboard(updated)
                if query.message and (getattr(query.message, "photo", None) or getattr(query.message, "video", None)):
                    await query.edit_message_caption(caption=preview[:1024], reply_markup=keyboard)
                elif query.message:
                    await query.edit_message_text(text=preview, reply_markup=keyboard)
            return

        if action == "photos":
            updated = self.db.toggle_draft_single_photo(draft_id)
            if updated:
                img_count, _ = _count_draft_media(updated)
                label = "Publicará solo 1 foto" if updated.single_photo_only else f"Publicará {min(img_count, 10)} fotos"
                await query.answer(label)
                preview = format_draft_preview(updated, self.settings.dry_run)
                keyboard = build_draft_keyboard(updated)
                if query.message and (getattr(query.message, "photo", None) or getattr(query.message, "video", None)):
                    await query.edit_message_caption(caption=preview[:1024], reply_markup=keyboard)
                elif query.message:
                    await query.edit_message_text(text=preview, reply_markup=keyboard)
            return

        if action in ("cropb", "cropt"):
            first_img = next(
                (Path(p) for p in draft.local_media_paths if Path(p).is_file() and Path(p).suffix.lower() not in _VIDEO_EXTENSIONS),
                None,
            )
            if not first_img:
                await query.answer("No hay imagen local para recortar", show_alert=True)
                return
            fraction = 0.72 if action == "cropb" else 0.50
            crop_image_top(
                first_img,
                keep_top_fraction=fraction,
                watermark_enabled=self.settings.watermark_enabled,
            )
            msg_label = "Franja inferior recortada (72%)" if action == "cropb" else "Mitad superior conservada (50%)"
            await query.answer(msg_label)
            if query.message:
                await self.send_draft_preview(context.bot, query.message.chat_id, draft)
            return

        if action == "chpic":
            assert user_id is not None
            self.db.set_editing_draft(user_id, draft_id, mode="photo")
            await query.answer("Envía la nueva foto")
            if query.message:
                await query.message.reply_text(
                    f"📷 Envíame ahora la foto limpia para el borrador #{draft_id} (o /cancelar para salir)."
                )
            return

        if action == "mkimg":
            await query.answer("Creando imagen editorial...")
            first_line = next((ln.strip() for ln in draft.caption.splitlines() if ln.strip()), "")
            out_path = self.settings.downloads_path / f"ai_draft_{draft.id}.jpg"
            await create_editorial_image(
                headline=draft.title or first_line or draft.source_name,
                summary=draft.raw_body or draft.caption,
                category=draft.category,
                output_path=out_path,
                settings=self.settings,
            )
            updated = self.db.replace_draft_photo(draft_id, str(out_path))
            if updated and query.message:
                await self.send_draft_preview(context.bot, query.message.chat_id, updated)
            return

        if action == "nopic":
            updated = self.db.clear_draft_media(draft_id)
            if updated:
                await query.answer("Foto quitada")
                await self._update_message_status(query, f"🖼 Foto quitada del borrador #{draft_id}. Enviando vista previa actualizada...")
                if query.message:
                    await self.send_draft_preview(context.bot, query.message.chat_id, updated)
            return

        if action == "cat" and len(parts) == 3:
            try:
                new_cat = PostCategory(parts[2])
            except ValueError:
                await query.answer("Categoría inválida", show_alert=True)
                return
            updated = self.db.update_draft_category(
                draft_id,
                new_cat,
                include_attribution=None,
                slogan=self.settings.page_slogan,
            )
            if updated:
                await query.answer(f"Enfoque cambiado a {CATEGORY_LABELS.get(new_cat, new_cat.value)}")
                preview = format_draft_preview(updated, self.settings.dry_run)
                keyboard = build_draft_keyboard(updated)
                if query.message and (getattr(query.message, "photo", None) or getattr(query.message, "video", None)):
                    await query.edit_message_caption(caption=preview[:1024], reply_markup=keyboard)
                elif query.message:
                    await query.edit_message_text(text=preview, reply_markup=keyboard)
            return

        if action == "disc":
            self.db.mark_draft_discarded(draft_id)
            await query.answer("Descartado")
            await self._update_message_status(query, f"🗑 Borrador #{draft_id} descartado.")
            return

        if action == "edit":
            assert user_id is not None
            self.db.set_editing_draft(user_id, draft_id)
            await query.answer("Envía el nuevo texto")
            await query.message.reply_text(
                f"✏️ Envíame el nuevo texto para el borrador #{draft_id} (o /cancelar para salir)."
            )
            return

        if action == "pub":
            await query.answer("Publicando...")
            outcome = await publish_draft_with_fallback(
                self.db,
                self.publisher,
                draft,
                web_exporter=self.web_exporter,
                commit_msg=f"feat: publicar nota #{draft_id}",
            )
            if not outcome.published_anywhere:
                await query.message.reply_text(
                    f"❌ Error publicando #{draft_id}: {outcome.fb_error or outcome.web_error}"
                )
                return

            mode_prefix = "🧪 [DRY_RUN] " if self.settings.dry_run else ""
            badge = outcome.badge(has_web=self.web_exporter is not None)
            await self._update_message_status(
                query,
                f"{mode_prefix}{badge} · #{draft_id}",
            )
            return

        if action == "pubweb":
            await query.answer("Publicando en portal web...")
            web_id = f"web_only_{draft_id}"
            self.db.mark_draft_published(draft_id, web_id)
            if self.web_exporter:
                asyncio.create_task(self.web_exporter.sync_and_push(f"feat: publicar nota #{draft_id} en portal web"))
            await self._update_message_status(
                query,
                f"🌐 Publicado solo en portal web\nBorrador #{draft_id} → {web_id}",
            )
            return

        if action == "unpub":
            await query.answer("Eliminando de Facebook...")
            try:
                await self.publisher.delete_post(draft.fb_post_id or "")
            except FacebookPublishError as exc:
                await query.message.reply_text(f"❌ No pude eliminar de Facebook #{draft_id}: {exc}")
                return
            self.db.mark_draft_discarded(draft_id)
            if self.web_exporter:
                asyncio.create_task(self.web_exporter.sync_and_push(f"chore: retirar publicación #{draft_id}"))
            await self._update_message_status(
                query,
                f"🗑 Publicación #{draft_id} eliminada de Facebook y del portal web.",
            )

    @staticmethod
    async def _update_message_status(query: Any, status_text: str) -> None:
        if query.message and (getattr(query.message, "photo", None) or getattr(query.message, "video", None)):
            await query.edit_message_caption(caption=status_text, reply_markup=None)
        elif query.message:
            await query.edit_message_text(text=status_text, reply_markup=None)

    # --- Job periódico ---

    async def scheduled_poll_job(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.settings.telegram_admin_chat_id
        if not chat_id and self.settings.telegram_allowed_user_ids:
            chat_id = self.settings.telegram_allowed_user_ids[0]
        if not chat_id:
            logger.info("Polling ejecutado sin TELEGRAM_ADMIN_CHAT_ID configurado.")
            await self.monitor.poll_all_sources()
            return

        async def notify_draft(draft: DraftPost) -> None:
            await self.send_draft_preview(context.bot, chat_id, draft)

        async def notify_alert(text: str) -> None:
            await context.bot.send_message(chat_id=chat_id, text=text)

        async def notify_trending(draft: DraftPost, matched_sources: list[str]) -> None:
            await self.send_trending_published_notice(context.bot, chat_id, draft, matched_sources)

        await self.monitor.poll_all_sources(
            on_new_draft=notify_draft,
            on_alert=notify_alert,
            on_trending_published=notify_trending,
        )

    async def cmd_sync_web(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        if not self.web_exporter:
            await update.effective_message.reply_text("Exportador web no configurado.")
            return
        wait_msg = await update.effective_message.reply_text("🔄 Sincronizando portal web...")
        res = await self.web_exporter.sync_and_push("chore: sincronización manual desde Telegram")
        await wait_msg.edit_text(f"🌐 {res.message}")

    async def cmd_respaldo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        wait_msg = await update.effective_message.reply_text("💾 Generando archivo de respaldo...")
        res = await asyncio.to_thread(create_full_backup, self.settings, self.db, include_media=True)
        # Telegram bot sendDocument máximo práctico 48 MB; si pesa más por multimedia, enviar versión compacta
        if res.size_bytes > 48 * 1024 * 1024:
            res = await asyncio.to_thread(create_full_backup, self.settings, self.db, include_media=False)
        size_mb = res.size_bytes / (1024 * 1024)
        media_note = f"{res.media_count} archivos media" if res.includes_media else "modo compacto (sin media pesada)"
        with res.zip_path.open("rb") as fh:
            await update.effective_message.reply_document(
                document=fh,
                filename=res.zip_path.name,
                caption=(
                    f"💾 Respaldo Zumbido Informativo\n"
                    f"• Publicadas: {res.published_count} ({res.total_drafts} totales)\n"
                    f"• Adjuntos: {media_note} · {size_mb:.2f} MB"
                ),
            )
        await wait_msg.delete()

    async def scheduled_daily_backup_job(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            res = await asyncio.to_thread(create_full_backup, self.settings, self.db, include_media=True)
            logger.info("Respaldo automático creado: %s (%s publicadas)", res.zip_path.name, res.published_count)
        except Exception:
            logger.exception("Error creando respaldo automático diario")

    async def scheduled_publish_queue_job(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        results = await run_scheduled_tick(
            self.db,
            self.settings,
            self.publisher,
            web_exporter=self.web_exporter,
        )
        if not results:
            return
        chat_id = self.settings.telegram_admin_chat_id
        if not chat_id and self.settings.telegram_allowed_user_ids:
            chat_id = self.settings.telegram_allowed_user_ids[0]
        if not chat_id:
            return
        for draft, outcome in results:
            badge = outcome.badge(has_web=self.web_exporter is not None)
            title = (draft.title or "").strip() or (draft.caption.splitlines()[0] if draft.caption else f"Nota #{draft.id}")
            try:
                await context.bot.send_message(
                    chat_id=chat_id,
                    text=f"⏰ #{draft.id} · {badge}\n{title[:120]}",
                )
            except Exception:
                logger.warning("No se pudo avisar publicación programada #%s", draft.id)

    async def cmd_qr(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        qr_url = f"https://t.me/{self.settings.telegram_bot_username}?start=reporte"
        out_path = self.settings.downloads_path / "qr_buzon_zumbido.png"
        generate_branded_qr(qr_url, out_path)
        with out_path.open("rb") as fh:
            await update.effective_message.reply_photo(
                photo=fh,
                caption=(
                    "📲 Código QR del Buzón Ciudadano de Zumbido Informativo\n\n"
                    f"Enlace directo: {qr_url}\n"
                    "Publícalo en tu Página de Facebook o imprímelo. Quien lo escanee podrá "
                    "mandarte notas, fotos y reportes directo aquí para que tú los apruebes."
                ),
            )

    async def cmd_block_user(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        if not context.args or not context.args[0].lstrip("-").isdigit():
            await update.effective_message.reply_text("Uso: /bloquear <id_usuario>")
            return
        target_id = int(context.args[0])
        self.db.block_user(target_id, reason="Bloqueado desde Telegram")
        await update.effective_message.reply_text(f"🚫 Usuario {target_id} bloqueado del buzón.")

    async def cmd_unblock_user(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.is_authorized(update.effective_user.id if update.effective_user else None):
            await self._reject_unauthorized(update)
            return
        if not context.args or not context.args[0].lstrip("-").isdigit():
            await update.effective_message.reply_text("Uso: /desbloquear <id_usuario>")
            return
        target_id = int(context.args[0])
        self.db.unblock_user(target_id)
        await update.effective_message.reply_text(f"✅ Usuario {target_id} desbloqueado.")

    async def scheduled_web_sync_job(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.web_exporter:
            return
        res = await self.web_exporter.sync_and_push("chore: sincronización programada del portal web")
        if res.committed or res.pushed:
            logger.info("Web sync: %s", res.message)


BOT_COMMANDS: list[tuple[str, str]] = [
    ("start", "Inicio e instrucciones"),
    ("pendientes", "Ver borradores por aprobar"),
    ("consejo", "Consejo viral (diario o programado)"),
    ("historia", "Historia con video o foto (programar)"),
    ("programados", "Ver cola programada y rutinas"),
    ("revisar", "Revisar páginas ahora"),
    ("redactar", "Redactar nota con IA"),
    ("creaimagen", "Crear imagen para nota o tema"),
    ("fuentes", "Ver páginas monitoreadas"),
    ("estado", "Estado de Facebook y portal web"),
    ("sincronizar", "Sincronizar portal web ahora"),
    ("respaldo", "Descargar respaldo en ZIP"),
    ("qr", "Código QR ciudadano"),
    ("cancelar", "Cancelar edición actual"),
]


async def register_bot_commands(app: Application) -> None:
    """Registra el menú persistente de comandos (botón Menú) en Telegram."""
    commands = [BotCommand(cmd, desc) for cmd, desc in BOT_COMMANDS]
    try:
        await app.bot.set_my_commands(commands)
        logger.info("Menú de comandos registrado en Telegram (%s comandos).", len(commands))
    except Exception as exc:
        logger.warning("No se pudo registrar menú de comandos en Telegram: %s", exc)


def build_application(
    settings: Settings,
    db: Database,
    publisher: FacebookPagePublisher,
    monitor: SourceMonitorService,
    web_exporter: WebPortalExporter | None = None,
) -> Application:
    """Construye la aplicación de python-telegram-bot con handlers y scheduler."""
    if not settings.telegram_bot_token:
        raise ValueError("Falta TELEGRAM_BOT_TOKEN en el archivo .env.")

    controller = TelegramController(
        settings=settings,
        db=db,
        publisher=publisher,
        monitor=monitor,
        web_exporter=web_exporter,
    )

    app = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .read_timeout(30)
        .write_timeout(30)
        .connect_timeout(15)
        .post_init(register_bot_commands)
        .build()
    )
    app.bot_data["controller"] = controller

    app.add_handler(CommandHandler(["start", "help"], controller.cmd_start))
    app.add_handler(CommandHandler(["fuentes", "sources"], controller.cmd_sources))
    app.add_handler(CommandHandler(["agregar", "add"], controller.cmd_add_auto))
    app.add_handler(CommandHandler(["agregar_fb", "addfb"], controller.cmd_add_fb))
    app.add_handler(CommandHandler(["agregar_rss", "addrss"], controller.cmd_add_rss))
    app.add_handler(CommandHandler(["pausar", "pause"], controller.cmd_pause_source))
    app.add_handler(CommandHandler(["activar", "enable"], controller.cmd_enable_source))
    app.add_handler(CommandHandler(["eliminar", "delete"], controller.cmd_delete_source))
    app.add_handler(CommandHandler(["revisar", "check"], controller.cmd_check_now))
    app.add_handler(CommandHandler(["pendientes", "queue"], controller.cmd_queue))
    app.add_handler(CommandHandler(["consejo", "consejos"], controller.cmd_consejo))
    app.add_handler(CommandHandler(["historia", "historias"], controller.cmd_historia))
    app.add_handler(CommandHandler(["programados", "agenda"], controller.cmd_programados))
    app.add_handler(CommandHandler(["redactar", "write"], controller.cmd_redactar))
    app.add_handler(CommandHandler(["creaimagen", "crear_imagen", "imagen"], controller.cmd_creaimagen))
    app.add_handler(CommandHandler(["estado", "status"], controller.cmd_status))
    app.add_handler(CommandHandler(["sincronizar", "syncweb"], controller.cmd_sync_web))
    app.add_handler(CommandHandler(["respaldo", "backup"], controller.cmd_respaldo))
    app.add_handler(CommandHandler(["qr"], controller.cmd_qr))
    app.add_handler(CommandHandler(["bloquear", "block"], controller.cmd_block_user))
    app.add_handler(CommandHandler(["desbloquear", "unblock"], controller.cmd_unblock_user))
    app.add_handler(CommandHandler(["cancelar", "cancel"], controller.cmd_cancel))

    app.add_handler(CallbackQueryHandler(controller.handle_callback))
    app.add_handler(MessageHandler(filters.PHOTO, controller.handle_photo_message))
    app.add_handler(MessageHandler(filters.VIDEO, controller.handle_video_message))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, controller.handle_text_message))

    if app.job_queue and settings.poll_interval_minutes > 0:
        app.job_queue.run_repeating(
            controller.scheduled_poll_job,
            interval=settings.poll_interval_minutes * 60,
            first=20,
        )

    if app.job_queue and web_exporter and settings.web_sync_interval_minutes > 0:
        app.job_queue.run_repeating(
            controller.scheduled_web_sync_job,
            interval=settings.web_sync_interval_minutes * 60,
            first=60,
        )

    if app.job_queue:
        app.job_queue.run_repeating(
            controller.scheduled_publish_queue_job,
            interval=60,
            first=35,
        )
        app.job_queue.run_repeating(
            controller.scheduled_daily_backup_job,
            interval=24 * 60 * 60,
            first=120,
        )

    return app
