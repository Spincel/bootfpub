"""Pruebas para análisis de videos con IA, creación de imágenes y fallback a portal web."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import respx
from PIL import Image

from bootfpub.bot.telegram_bot import BOT_COMMANDS, TelegramController, register_bot_commands
from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.editorial import prepare_content_for_draft
from bootfpub.image_creator import create_editorial_image
from bootfpub.models import DraftStatus, ExtractedContent, PostCategory
from bootfpub.publishers.facebook_graph import FacebookPagePublisher
from bootfpub.publishers.publish_flow import publish_draft_with_fallback
from bootfpub.publishers.web_exporter import WebSyncResult
from bootfpub.scheduler import SourceMonitorService


def _settings(tmp_path: Path, *, gemini_key: str = "") -> Settings:
    return Settings(
        _env_file=None,
        db_path=str(tmp_path / "test.db"),
        downloads_dir=str(tmp_path / "downloads"),
        fb_storage_state_path=str(tmp_path / "fb_session.json"),
        telegram_bot_token="123:tok",
        telegram_allowed_user_ids=[42],
        gemini_api_key=gemini_key,
        gemini_model="gemini-3.5-flash-lite",
        dry_run=True,
        watermark_enabled=True,
    )


def _make_sample_mp4(target: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x1f4d36:s=640x360:d=3",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(target),
        ],
        capture_output=True,
        check=False,
    )
    return proc.returncode == 0 and target.is_file()


async def test_video_ai_analyzes_and_extracts_frame(tmp_path: Path) -> None:
    settings = _settings(tmp_path, gemini_key="fake-gem-key")
    db = Database(settings.db_file)
    try:
        video_path = settings.downloads_path / "fb_demo_vid.mp4"
        assert _make_sample_mp4(video_path)

        content = ExtractedContent(
            external_id="fb:https://facebook.com/EnPuntoNayarit/videos/999",
            source_name="En Punto Nayarit",
            body="Transmisión en vivo desde el centro.",
            local_media_paths=[str(video_path)],
        )

        video_ai_payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "facts_summary": "Autoridades viales mantienen operativo preventivo en el centro de Tepic tras percance menor.",
                                        "headline_hint": "Operativo vial preventivo en el centro de Tepic",
                                        "best_frame_index": 1,
                                        "frame_is_usable": True,
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }
        logo_none = {"candidates": [{"content": {"parts": [{"text": '{"has_logo": false}'}]}}]}
        rewrite_payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "headline": "Operativo vial preventivo en el centro de Tepic",
                                        "body": "Elementos viales desplegaron un operativo preventivo en la zona centro de Tepic tras un percance menor.",
                                        "category": "suceso",
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }

        with respx.mock(assert_all_called=True) as router:
            router.post(
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
            ).mock(
                side_effect=[
                    httpx.Response(200, json=video_ai_payload),
                    httpx.Response(200, json=logo_none),
                    httpx.Response(200, json=rewrite_payload),
                ]
            )
            prepared = await prepare_content_for_draft(content, settings, db=db)

        assert len(prepared.local_media_paths) == 1
        img_out = Path(prepared.local_media_paths[0])
        assert img_out.suffix == ".jpg"
        assert img_out.is_file()
        assert not video_path.exists()
        assert "Tepic" in (prepared.title or "")
    finally:
        db.close()


async def test_video_ai_falls_back_to_generated_image_when_frame_unusable(tmp_path: Path) -> None:
    settings = _settings(tmp_path, gemini_key="fake-gem-key")
    db = Database(settings.db_file)
    try:
        video_path = settings.downloads_path / "fb_badframe_vid.mp4"
        assert _make_sample_mp4(video_path)

        content = ExtractedContent(
            external_id="fb:https://facebook.com/OtroMedio/videos/888",
            source_name="Otro Medio",
            body="Reporte nocturno en carretera.",
            local_media_paths=[str(video_path)],
        )

        video_ai_payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "facts_summary": "Autoridades reportan cierre parcial nocturno en tramo carretero.",
                                        "headline_hint": "Cierre parcial nocturno en tramo carretero",
                                        "best_frame_index": 0,
                                        "frame_is_usable": False,
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }

        with respx.mock(assert_all_called=False) as router:
            router.post(
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-image:generateContent"
            ).mock(return_value=httpx.Response(429, json={"error": {"code": 429}}))
            router.post(
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
            ).mock(
                side_effect=[
                    httpx.Response(200, json=video_ai_payload),
                    httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "<svg viewBox='0 0 1200 675'></svg>"}]}}]}),
                    httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"has_logo": false}'}]}}]}),
                    httpx.Response(
                        200,
                        json={
                            "candidates": [
                                {
                                    "content": {
                                        "parts": [
                                            {
                                                "text": json.dumps(
                                                    {
                                                        "headline": "Cierre parcial nocturno en tramo carretero",
                                                        "body": "Autoridades estatales mantienen abanderamiento en la zona durante la noche.",
                                                        "category": "suceso",
                                                    }
                                                )
                                            }
                                        ]
                                    }
                                }
                            ]
                        },
                    ),
                ]
            )
            prepared = await prepare_content_for_draft(content, settings, db=db)

        assert len(prepared.local_media_paths) == 1
        out_img = Path(prepared.local_media_paths[0])
        assert out_img.is_file()
        assert out_img.name.startswith("fbv_ai_")
        with Image.open(out_img) as im:
            assert im.size == (1080, 1350)
    finally:
        db.close()


async def test_create_editorial_image_with_specs(tmp_path: Path) -> None:
    settings = _settings(tmp_path, gemini_key="")
    out_img = tmp_path / "card.jpg"
    await create_editorial_image(
        headline="Rehabilitan alumbrado en avenida principal de Tepic",
        summary="Brigadas municipales instalaron nuevas luminarias LED.",
        category=PostCategory.NOTICIA,
        output_path=out_img,
        settings=settings,
    )
    assert out_img.is_file()
    with Image.open(out_img) as im:
        assert im.size == (1080, 1350)


async def test_publish_fallback_to_portal_and_discreet_notice(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_file)
    try:
        draft = db.create_draft(
            ExtractedContent(
                external_id="url:fallback-1",
                source_name="Medio",
                title="Nota de respaldo",
                body="Contenido publicado únicamente al portal web cuando falla FB.",
            )
        )
        fake_exporter = SimpleNamespace(
            sync_and_push=AsyncMock(
                return_value=WebSyncResult(exported_count=1, committed=True, pushed=True, message="OK")
            )
        )
        with respx.mock(assert_all_called=True) as router:
            router.post("https://graph.facebook.com/v22.0/999/feed").mock(
                return_value=httpx.Response(
                    400,
                    json={"error": {"message": "This Page access token belongs to a Page that is not accessible.", "code": 190}},
                )
            )
            pub = FacebookPagePublisher("999", "tok", dry_run=False)
            outcome = await publish_draft_with_fallback(
                db,
                pub,
                draft,
                web_exporter=fake_exporter,  # type: ignore[arg-type]
            )

        assert outcome.fb_ok is False
        assert outcome.web_ok is True
        assert outcome.badge() == "FB ❌ · Portal ✅"
        assert outcome.draft.status == DraftStatus.PUBLISHED
        assert outcome.draft.fb_post_id == f"web_only_{draft.id}"

        ctrl = TelegramController(settings, db, pub, SourceMonitorService(settings, db, pub))
        sent_bot = SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock())
        await ctrl.send_trending_published_notice(sent_bot, 42, outcome.draft, ["Medio A", "Medio B"])
        sent_text = sent_bot.send_message.call_args.kwargs["text"]
        assert "FB ❌ · Portal ✅" in sent_text
    finally:
        db.close()


async def test_telegram_menu_commands_and_creaimagen(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    db = Database(settings.db_file)
    try:
        draft = db.create_draft(
            ExtractedContent(
                external_id="url:no-img-1",
                source_name="Telegram",
                title="Nota sin foto previa",
                body="Texto breve sin imágenes para generar portada editorial.",
            )
        )
        pub = FacebookPagePublisher("999", "tok", dry_run=True)
        ctrl = TelegramController(settings, db, pub, SourceMonitorService(settings, db, pub))
        wait_msg = SimpleNamespace(delete=AsyncMock())
        msg = SimpleNamespace(
            chat_id=42,
            message_id=77,
            reply_text=AsyncMock(return_value=wait_msg),
        )
        bot = SimpleNamespace(
            send_photo=AsyncMock(return_value=SimpleNamespace(message_id=99)),
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=100)),
            set_my_commands=AsyncMock(),
        )
        await ctrl.cmd_creaimagen(
            SimpleNamespace(effective_user=SimpleNamespace(id=42), effective_message=msg),
            SimpleNamespace(args=[f"#{draft.id}"], bot=bot),
        )
        updated = db.get_draft(draft.id)
        assert updated is not None
        assert len(updated.local_media_paths) == 1
        assert Path(updated.local_media_paths[0]).is_file()

        await register_bot_commands(SimpleNamespace(bot=bot))  # type: ignore[arg-type]
        bot.set_my_commands.assert_awaited_once()
        cmds = bot.set_my_commands.call_args.args[0]
        names = [c.command for c in cmds]
        assert "creaimagen" in names
        assert "estado" in names
        assert len(names) == len(BOT_COMMANDS)
    finally:
        db.close()
