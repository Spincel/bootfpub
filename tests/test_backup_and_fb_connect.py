"""Pruebas para respaldo portable ZIP, actualización de .env y reconexión de Página FB."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import respx
from PIL import Image

from bootfpub.backup import create_full_backup
from bootfpub.bot.telegram_bot import TelegramController
from bootfpub.config import Settings, update_env_values
from bootfpub.db import Database
from bootfpub.models import DraftStatus, ExtractedContent
from bootfpub.publishers.facebook_graph import FacebookPagePublisher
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
        fb_page_id="old_page",
        fb_page_access_token="old_tok",
        dry_run=True,
    )


def test_create_full_backup_and_update_env(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.ensure_directories()
    db = Database(settings.db_file)
    try:
        img = settings.downloads_path / "portada.jpg"
        Image.new("RGB", (200, 200), (31, 77, 54)).save(img, format="JPEG")
        d1 = db.create_draft(
            ExtractedContent(
                external_id="url:p1",
                source_name="Fuente A",
                title="Nota respaldada",
                body="Cuerpo completo de respaldo.",
                local_media_paths=[str(img)],
            )
        )
        db.mark_draft_published(d1.id, "1511_1")

        res = create_full_backup(settings, db, include_media=True)
        assert res.zip_path.is_file()
        assert res.published_count == 1
        assert res.media_count == 1

        with zipfile.ZipFile(res.zip_path, "r") as zf:
            names = zf.namelist()
            assert "bootfpub.db" in names
            assert "publicaciones_publicadas.json" in names
            assert "publicaciones_publicadas.md" in names
            assert any(n.startswith("media/nota_") for n in names)
            payload = json.loads(zf.read("publicaciones_publicadas.json").decode("utf-8"))
            assert len(payload["published_posts"]) == 1
            assert payload["published_posts"][0]["title"] == "Nota respaldada"

        env_file = tmp_path / ".env"
        env_file.write_text("# Config\nFB_PAGE_ID=old\nOTHER=keep\n", encoding="utf-8")
        update_env_values({"FB_PAGE_ID": "61597309081423", "FB_PAGE_ACCESS_TOKEN": "new_tok"}, env_path=env_file)
        written = env_file.read_text(encoding="utf-8")
        assert "# Config" in written
        assert "OTHER=keep" in written
        assert "FB_PAGE_ID=61597309081423" in written
        assert "FB_PAGE_ACCESS_TOKEN=new_tok" in written
    finally:
        db.close()


async def test_resolve_page_connection_from_user_and_page_token() -> None:
    with respx.mock(assert_all_called=True) as router:
        router.get("https://graph.facebook.com/v22.0/me/accounts").mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "111", "name": "Otra", "access_token": "tok_111"},
                        {
                            "id": "61597309081423",
                            "name": "Zumbido Noticias",
                            "access_token": "tok_zumbido",
                            "link": "https://www.facebook.com/profile.php?id=61597309081423",
                        },
                    ]
                },
            )
        )
        async with httpx.AsyncClient() as client:
            pub = FacebookPagePublisher("", "", client=client)
            pid, pname, ptok = await pub.resolve_page_connection(
                "user_tok",
                "https://www.facebook.com/profile.php?id=61597309081423",
            )
            assert pid == "61597309081423"
            assert pname == "Zumbido Noticias"
            assert ptok == "tok_zumbido"

    with respx.mock(assert_all_called=True) as router:
        router.get("https://graph.facebook.com/v22.0/me/accounts").mock(
            return_value=httpx.Response(400, json={"error": {"message": "Tried accessing nonexisting field (accounts) on node type (Page)", "code": 100}})
        )
        router.get("https://graph.facebook.com/v22.0/me").mock(
            return_value=httpx.Response(200, json={"id": "998877", "name": "Zumbido Noticias"})
        )
        router.get("https://graph.facebook.com/v22.0/998877").mock(
            return_value=httpx.Response(200, json={"id": "998877", "name": "Zumbido Noticias", "is_published": True})
        )
        async with httpx.AsyncClient() as client:
            pub = FacebookPagePublisher("", "", client=client)
            pid, pname, ptok = await pub.resolve_page_connection("page_tok_direct", "Zumbido Noticias")
            assert pid == "998877"
            assert pname == "Zumbido Noticias"
            assert ptok == "page_tok_direct"


async def test_web_connect_backup_republish_and_telegram_respaldo(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.ensure_directories()
    env_file = tmp_path / ".env"
    env_file.write_text("FB_PAGE_ID=old_page\nFB_PAGE_ACCESS_TOKEN=old_tok\n", encoding="utf-8")

    db = Database(settings.db_file)
    try:
        d1 = db.create_draft(
            ExtractedContent(
                external_id="url:repub1",
                source_name="Fuente",
                title="Nota histórica",
                body="Contenido guardado de la página anterior.",
            )
        )
        db.mark_draft_published(d1.id, "old_page_99")

        pub = FacebookPagePublisher("old_page", "old_tok", dry_run=True)
        monitor = SourceMonitorService(settings, db, pub)
        app = create_web_app(settings, db, pub, monitor, env_path=env_file)

        with respx.mock(assert_all_called=True) as router:
            router.get("https://graph.facebook.com/v22.0/me/accounts").mock(
                return_value=httpx.Response(
                    200,
                    json={"data": [{"id": "61597309081423", "name": "Zumbido Noticias", "access_token": "tok_new"}]},
                )
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                r_conn = await client.post(
                    "/facebook/connect",
                    data={"page_token": "tok_user", "page_hint": "https://www.facebook.com/profile.php?id=61597309081423"},
                )
                assert r_conn.status_code == 303
                assert pub.page_id == "61597309081423"
                assert pub.access_token == "tok_new"
                assert "FB_PAGE_ID=61597309081423" in env_file.read_text(encoding="utf-8")

                r_repub = await client.post(f"/drafts/{d1.id}/republish-fb")
                assert r_repub.status_code == 303
                assert db.get_draft(d1.id).fb_post_id == f"dryrun_61597309081423_{d1.id}"

                r_dl = await client.get("/backup/download")
                assert r_dl.status_code == 200
                assert r_dl.headers["content-type"].startswith("application/zip")

        ctrl = TelegramController(settings, db, pub, monitor)
        wait_msg = SimpleNamespace(delete=AsyncMock())
        msg = SimpleNamespace(
            reply_text=AsyncMock(return_value=wait_msg),
            reply_document=AsyncMock(),
        )
        await ctrl.cmd_respaldo(
            SimpleNamespace(effective_user=SimpleNamespace(id=42), effective_message=msg),
            SimpleNamespace(),
        )
        msg.reply_document.assert_awaited_once()
        assert "Respaldo Zumbido Informativo" in msg.reply_document.call_args.kwargs["caption"]
    finally:
        db.close()
