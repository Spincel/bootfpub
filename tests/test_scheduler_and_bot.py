"""Pruebas de integración para SourceMonitorService y flujos del TelegramController."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bootfpub.bot.telegram_bot import TelegramController, format_draft_preview
from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.extractors.fb_scraper import FacebookAuthRequiredError
from bootfpub.models import DraftStatus, ExtractedContent, PostCategory, SourceType
from bootfpub.publishers.facebook_graph import FacebookPagePublisher
from bootfpub.scheduler import SourceMonitorService


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        gemini_api_key="",
        telegram_bot_token="123:test",
        telegram_allowed_user_ids=[42],
        telegram_admin_chat_id=42,
        fb_page_id="page1",
        fb_page_access_token="tok",
        dry_run=True,
        db_path=str(tmp_path / "bot.db"),
        downloads_dir=str(tmp_path / "downloads"),
        fb_storage_state_path=str(tmp_path / "fb_session.json"),
    )


async def test_scheduler_deduplicates_and_handles_fb_auth_alert(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_file)
    publisher = FacebookPagePublisher("page1", "tok", dry_run=True)
    monitor = SourceMonitorService(settings, db, publisher)

    db.add_source("RSS Medio", SourceType.RSS, "https://rss.test/feed.xml")
    db.add_source("FB Perfil", SourceType.FACEBOOK, "https://facebook.com/perfil")

    sample_item = ExtractedContent(
        external_id="rss:item1",
        source_name="RSS Medio",
        title="Nota 1",
        body="Cuerpo 1",
        link_url="https://rss.test/1",
    )

    async def fake_rss(**kwargs):
        return [sample_item]

    async def fake_fb(**kwargs):
        raise FacebookAuthRequiredError("Se requiere login manual")

    monkeypatch.setattr("bootfpub.scheduler.fetch_rss_entries", fake_rss)
    monkeypatch.setattr("bootfpub.scheduler.fetch_facebook_page_posts", fake_fb)

    notified_drafts = []
    alerts = []

    async def on_draft(d):
        notified_drafts.append(d)

    async def on_alert(msg):
        alerts.append(msg)

    summary1 = await monitor.poll_all_sources(on_new_draft=on_draft, on_alert=on_alert)
    assert summary1.checked_sources == 2
    assert len(summary1.new_drafts) == 1
    assert len(notified_drafts) == 1
    assert len(alerts) == 1
    assert "login manual" in alerts[0]

    # Segunda ronda: no debe duplicar rss:item1
    summary2 = await monitor.poll_all_sources(on_new_draft=on_draft, on_alert=on_alert)
    assert len(summary2.new_drafts) == 0
    db.close()


async def test_telegram_share_link_edit_and_publish(tmp_path: Path, monkeypatch) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_file)
    publisher = FacebookPagePublisher("page1", "tok", dry_run=True)
    monitor = SourceMonitorService(settings, db, publisher)
    ctrl = TelegramController(settings, db, publisher, monitor)

    async def fake_extract_web(url: str):
        return ExtractedContent(
            external_id="url:nota99",
            source_name="El Diario",
            source_url=url,
            title="Nota compartida",
            body="Contenido breve.",
            link_url=url,
        )

    monkeypatch.setattr("bootfpub.bot.telegram_bot.extract_web_article", fake_extract_web)

    sent_bot = SimpleNamespace(
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=501)),
        send_photo=AsyncMock(return_value=SimpleNamespace(message_id=502)),
    )
    wait_msg = SimpleNamespace(delete=AsyncMock(), edit_text=AsyncMock())
    msg = SimpleNamespace(
        chat_id=42,
        message_id=10,
        text="Checa esto https://eldiario.test/nota-99",
        reply_text=AsyncMock(return_value=wait_msg),
    )
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=42),
        effective_message=msg,
    )
    context = SimpleNamespace(bot=sent_bot)

    await ctrl.handle_text_message(update, context)
    drafts = db.list_drafts(status=DraftStatus.PENDING)
    assert len(drafts) == 1
    draft = drafts[0]
    assert "Checa esto" in draft.caption
    assert "Nota compartida" in draft.caption
    sent_bot.send_message.assert_awaited_once()

    # Simular clic en botón de categoría Leyenda
    cat_query = SimpleNamespace(
        data=f"cat:{draft.id}:leyenda",
        answer=AsyncMock(),
        message=SimpleNamespace(photo=None),
        edit_message_text=AsyncMock(),
    )
    await ctrl.handle_callback(
        SimpleNamespace(effective_user=SimpleNamespace(id=42), callback_query=cat_query),
        context,
    )
    assert db.get_draft(draft.id).category.value == "leyenda"

    # Simular clic en Editar texto
    edit_query = SimpleNamespace(
        data=f"edit:{draft.id}",
        answer=AsyncMock(),
        message=SimpleNamespace(reply_text=AsyncMock()),
    )
    await ctrl.handle_callback(
        SimpleNamespace(effective_user=SimpleNamespace(id=42), callback_query=edit_query),
        context,
    )
    assert db.get_editing_draft_id(42) == draft.id

    # Enviar nuevo texto
    edit_msg = SimpleNamespace(
        chat_id=42,
        message_id=11,
        text="Texto final corregido",
        reply_text=AsyncMock(),
    )
    await ctrl.handle_text_message(
        SimpleNamespace(effective_user=SimpleNamespace(id=42), effective_message=edit_msg),
        context,
    )
    assert db.get_draft(draft.id).caption == "Texto final corregido"

    # Simular clic en Publicar en FB
    pub_query = SimpleNamespace(
        data=f"pub:{draft.id}",
        answer=AsyncMock(),
        message=SimpleNamespace(photo=None),
        edit_message_text=AsyncMock(),
    )
    await ctrl.handle_callback(
        SimpleNamespace(effective_user=SimpleNamespace(id=42), callback_query=pub_query),
        context,
    )
    published = db.get_draft(draft.id)
    assert published.status == DraftStatus.PUBLISHED
    assert published.fb_post_id == f"dryrun_page1_{draft.id}"
    db.close()


async def test_telegram_redactar_command(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_file)
    publisher = FacebookPagePublisher("page1", "tok", dry_run=True)
    monitor = SourceMonitorService(settings, db, publisher)
    ctrl = TelegramController(settings, db, publisher, monitor)

    sent_bot = SimpleNamespace(
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=701)),
    )
    msg = SimpleNamespace(chat_id=42, message_id=20, reply_text=AsyncMock())
    update = SimpleNamespace(effective_user=SimpleNamespace(id=42), effective_message=msg)
    context = SimpleNamespace(bot=sent_bot, args=["leyenda", "El", "puente", "antiguo", "de", "Nayarit."])

    await ctrl.cmd_redactar(update, context)
    drafts = db.list_drafts(status=DraftStatus.PENDING)
    assert len(drafts) == 1
    assert drafts[0].category.value == "leyenda"
    assert drafts[0].category_uncertain is False
    assert "Zumbido Informativo" in drafts[0].caption
    sent_bot.send_message.assert_awaited_once()

    # Texto ambiguo sin palabras clave debe marcar category_uncertain y preguntar en la vista previa
    msg_ambiguous = SimpleNamespace(chat_id=42, message_id=21, text="Algo interesante pasó hoy por la tarde", reply_text=AsyncMock())
    await ctrl.handle_text_message(
        SimpleNamespace(effective_user=SimpleNamespace(id=42), effective_message=msg_ambiguous),
        context,
    )
    latest = db.list_drafts(status=DraftStatus.PENDING)[0]
    assert latest.category_uncertain is True
    assert "No detecté con seguridad qué categoría es" in format_draft_preview(latest, dry_run=False)
    db.close()


async def test_citizen_submission_forwarded_to_admin_and_cannot_publish(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_file)
    publisher = FacebookPagePublisher("page1", "tok", dry_run=True)
    monitor = SourceMonitorService(settings, db, publisher)
    ctrl = TelegramController(settings, db, publisher, monitor)

    sent_bot = SimpleNamespace(
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=901)),
    )
    citizen_msg = SimpleNamespace(
        chat_id=99999,
        message_id=50,
        text="Reportan fuga de agua en avenida principal de Tepic desde esta mañana.",
        reply_text=AsyncMock(),
    )
    citizen_user = SimpleNamespace(id=99999, username="lector1", first_name="Juan")
    context = SimpleNamespace(bot=sent_bot, args=[])

    await ctrl.handle_text_message(
        SimpleNamespace(effective_user=citizen_user, effective_message=citizen_msg),
        context,
    )

    drafts = db.list_drafts(status=DraftStatus.PENDING)
    assert len(drafts) == 1
    assert drafts[0].source_name == "Buzón Ciudadano"
    assert drafts[0].category == PostCategory.COMUNIDAD
    preview_text = format_draft_preview(drafts[0], dry_run=False)
    assert "La Audiencia Zumba" in preview_text
    assert "¿Quieres agregarlo a la nota?" in preview_text
    assert drafts[0].include_attribution is False

    # Probar toggle de múltiples fotos a solo 1 foto
    multi_draft = db.create_draft(
        ExtractedContent(
            external_id="multi-photo-test",
            source_name="Página Demo",
            body="Nota de prueba con tres fotografías adjuntas.",
            local_media_paths=["a.jpg", "b.jpg", "c.jpg"],
        )
    )
    multi_preview = format_draft_preview(multi_draft, dry_run=False)
    assert "Este post trae 3 fotos (publicará 3)" in multi_preview
    assert "Fotos a publicar en FB y web: 3 de 3 adjuntas" in multi_preview
    toggled = db.toggle_draft_single_photo(multi_draft.id)
    assert toggled is not None and toggled.single_photo_only is True
    assert "Fotos a publicar en FB y web: 1 de 3 adjuntas" in format_draft_preview(toggled, dry_run=False)
    # Al ciudadano se le agradece y al admin (42) se le manda el borrador
    citizen_msg.reply_text.assert_awaited_once()
    assert sent_bot.send_message.await_args_list[0].kwargs["chat_id"] == 42

    # El ciudadano NO puede presionar Publicar
    cb_query = SimpleNamespace(data=f"pub:{drafts[0].id}", answer=AsyncMock())
    await ctrl.handle_callback(
        SimpleNamespace(effective_user=citizen_user, callback_query=cb_query),
        context,
    )
    cb_query.answer.assert_awaited_with("No autorizado", show_alert=True)
    assert db.get_draft(drafts[0].id).status == DraftStatus.PENDING
    db.close()
