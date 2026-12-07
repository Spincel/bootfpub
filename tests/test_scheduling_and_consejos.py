"""Pruebas para programación horaria anti-spam, Consejos Virales, Historias y rutinas diarias."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx

from bootfpub.bot.telegram_bot import TelegramController
from bootfpub.config import Settings
from bootfpub.content_scheduler import (
    compute_next_occurrence_utc,
    compute_spaced_slot_utc,
    is_in_publish_cooldown,
    parse_local_time_hhmm,
    run_scheduled_tick,
)
from bootfpub.db import Database
from bootfpub.editorial import format_editorial_post
from bootfpub.models import DraftStatus, ExtractedContent, PostCategory
from bootfpub.publishers.facebook_graph import FacebookPagePublisher
from bootfpub.publishers.web_exporter import WebSyncResult
from bootfpub.scheduler import SourceMonitorService
from bootfpub.web.app import create_web_app


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=str(tmp_path / "bootfpub.db"),
        downloads_dir=str(tmp_path / "downloads"),
        fb_storage_state_path=str(tmp_path / "fb_session.json"),
        web_repo_path=str(tmp_path / "web_repo"),
        telegram_bot_token="123:tok",
        telegram_allowed_user_ids=[42],
        fb_page_id="999",
        fb_page_access_token="tok",
        min_publish_interval_minutes=20,
        dry_run=True,
    )


def test_parse_time_cooldown_and_consejo_category(tmp_path: Path) -> None:
    assert parse_local_time_hhmm("09:00") == (9, 0)
    assert parse_local_time_hhmm("18:45") == (18, 45)
    assert parse_local_time_hhmm("7:30 pm") == (19, 30)
    assert parse_local_time_hhmm("12 am") == (0, 0)
    assert parse_local_time_hhmm("no-es-hora") is None

    ref = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
    utc_str, label = compute_next_occurrence_utc(9, 0, now_local=ref)
    assert "mañana 09:00" == label
    assert "2026-12-08" in utc_str

    settings = _settings(tmp_path)
    db = Database(settings.db_file)
    try:
        caption = format_editorial_post(
            title="Regla 50-30-20 para ahorrar",
            body="Divide tus gastos básicos, personales y ahorro cada quincena.",
            category=PostCategory.CONSEJO,
            source_name="Zumbido Informativo",
        )
        assert "💡 #ConsejosVirales" in caption

        d1 = db.create_draft(
            ExtractedContent(external_id="url:1", source_name="A", title="Uno", body="Texto uno")
        )
        db.mark_draft_published(d1.id, "999_1")
        assert is_in_publish_cooldown(db, 20) is True
        slot = datetime.fromisoformat(compute_spaced_slot_utc(db, 20))
        assert slot >= datetime.now(UTC) + timedelta(minutes=19)
    finally:
        db.close()


async def test_run_scheduled_tick_executes_daily_routine_and_due_post(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.ensure_directories()
    db = Database(settings.db_file)
    try:
        now_local = datetime.now().astimezone()
        past_hhmm = (now_local - timedelta(minutes=2)).strftime("%H:%M")
        routine = db.create_daily_routine(
            kind="consejo",
            daily_time=past_hhmm,
            topic="Cómo evitar fraudes por SMS bancario",
        )
        pub = FacebookPagePublisher("999", "tok", dry_run=True)
        fake_exporter = SimpleNamespace(
            sync_and_push=AsyncMock(
                return_value=WebSyncResult(exported_count=1, committed=True, pushed=True, message="OK")
            )
        )

        results = await run_scheduled_tick(
            db,
            settings,
            pub,
            web_exporter=fake_exporter,  # type: ignore[arg-type]
        )
        assert len(results) == 1
        draft, outcome = results[0]
        assert draft.category == PostCategory.CONSEJO
        assert outcome.fb_ok is True
        assert outcome.web_ok is True
        assert Path(draft.local_media_paths[0]).is_file()
        updated_routine = db.get_daily_routine(routine.id)
        assert updated_routine is not None
        assert updated_routine.last_run_date == now_local.strftime("%Y-%m-%d")
    finally:
        db.close()


async def test_telegram_historia_video_schedule_once_and_daily_hour_prompt(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.ensure_directories()
    db = Database(settings.db_file)
    try:
        pub = FacebookPagePublisher("999", "tok", dry_run=True)
        monitor = SourceMonitorService(settings, db, pub)
        ctrl = TelegramController(settings, db, pub, monitor)

        bot = SimpleNamespace(
            get_file=AsyncMock(return_value=SimpleNamespace(download_to_drive=AsyncMock())),
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=101)),
            send_photo=AsyncMock(return_value=SimpleNamespace(message_id=102)),
            send_video=AsyncMock(return_value=SimpleNamespace(message_id=103)),
        )
        ctx = SimpleNamespace(bot=bot, args=[])

        # 1. Usuario abre /historia
        msg_cmd = SimpleNamespace(chat_id=42, message_id=1, reply_text=AsyncMock())
        await ctrl.cmd_historia(
            SimpleNamespace(effective_user=SimpleNamespace(id=42), effective_message=msg_cmd),
            ctx,
        )
        state = db.get_dialog_state(42)
        assert state is not None and state[0] == "await_story"

        # 2. Usuario envía texto/idea de historia y el bot pregunta a qué hora
        wait_msg = SimpleNamespace(delete=AsyncMock())
        msg_story = SimpleNamespace(
            chat_id=42,
            message_id=2,
            text="Leyenda del puente antiguo de Tepic",
            reply_text=AsyncMock(return_value=wait_msg),
        )
        await ctrl.handle_text_message(
            SimpleNamespace(effective_user=SimpleNamespace(id=42), effective_message=msg_story),
            ctx,
        )
        drafts = db.list_drafts(status=DraftStatus.PENDING)
        assert len(drafts) == 1
        story_draft = drafts[0]
        assert story_draft.category == PostCategory.LEYENDA
        # Se envió la pregunta de programación con botones inline
        assert any("programamos" in call.args[0].lower() for call in msg_story.reply_text.await_args_list)

        # 3. Usuario toca "Todos los días a una hora"
        pick_query = SimpleNamespace(
            data=f"schedpick:{story_draft.id}:daily:historia",
            answer=AsyncMock(),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        await ctrl.handle_callback(
            SimpleNamespace(effective_user=SimpleNamespace(id=42), callback_query=pick_query),
            ctx,
        )
        assert db.get_dialog_state(42)[0] == "await_time"  # type: ignore[index]

        # 4. Usuario responde "8:30 pm" -> se guarda rutina diaria a las 20:30
        msg_time = SimpleNamespace(chat_id=42, message_id=3, text="8:30 pm", reply_text=AsyncMock())
        await ctrl.handle_text_message(
            SimpleNamespace(effective_user=SimpleNamespace(id=42), effective_message=msg_time),
            ctx,
        )
        routines = db.list_daily_routines()
        assert len(routines) == 1
        assert routines[0].daily_time == "20:30"
        assert routines[0].kind == "historia"

        # 5. También probar programación única desde Panel Web y /routines
        app = create_web_app(settings, db, pub, monitor)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            r_sched = await client.post(
                f"/drafts/{story_draft.id}/schedule",
                data={"mode": "time", "publish_time": "21:15"},
            )
            assert r_sched.status_code == 303
            assert db.get_draft(story_draft.id).status == DraftStatus.SCHEDULED

            r_routine = await client.post(
                "/routines",
                data={"kind": "consejo", "daily_time": "08:00", "topic": "Ahorro de luz"},
            )
            assert r_routine.status_code == 303
            assert len(db.list_daily_routines()) == 2
    finally:
        db.close()
