"""Pruebas de integración para el panel web local de bootfpub."""

from pathlib import Path

import httpx

from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.models import DraftStatus, ExtractedContent
from bootfpub.publishers.facebook_graph import FacebookPagePublisher
from bootfpub.scheduler import SourceMonitorService
from bootfpub.web.app import create_web_app


def _make_app(tmp_path: Path):
    settings = Settings(
        _env_file=None,
        gemini_api_key="",
        telegram_bot_token="123:test",
        telegram_allowed_user_ids=[42],
        fb_page_id="1511578112037084",
        fb_page_access_token="tok",
        dry_run=True,
        db_path=str(tmp_path / "web.db"),
        downloads_dir=str(tmp_path / "downloads"),
        fb_storage_state_path=str(tmp_path / "fb_session.json"),
    )
    db = Database(settings.db_file)
    publisher = FacebookPagePublisher(settings.fb_page_id, settings.fb_page_access_token, dry_run=True)
    monitor = SourceMonitorService(settings, db, publisher)
    app = create_web_app(settings, db, publisher, monitor)
    return app, db


async def test_web_dashboard_add_toggle_and_delete_source(tmp_path: Path) -> None:
    app, db = _make_app(tmp_path)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            r_home = await client.get("/")
            assert r_home.status_code == 200
            assert "Zumbido Informativo" in r_home.text
            assert "1511578112037084" in r_home.text

            r_add = await client.post(
                "/sources",
                data={
                    "name": "Medio Nayarit",
                    "url": "https://www.facebook.com/MedioNayarit",
                    "source_type": "facebook",
                },
            )
            assert r_add.status_code == 303

            sources = db.list_sources()
            assert len(sources) == 1
            assert sources[0].name == "Medio Nayarit"
            assert sources[0].enabled is True

            r_toggle = await client.post(f"/sources/{sources[0].id}/toggle")
            assert r_toggle.status_code == 303
            assert db.get_source(sources[0].id).enabled is False

            r_auto = await client.post(f"/sources/{sources[0].id}/auto")
            assert r_auto.status_code == 303
            assert db.get_source(sources[0].id).auto_publish is True

            assert db.get_source(sources[0].id).include_attribution is False
            r_attr = await client.post(f"/sources/{sources[0].id}/attribution")
            assert r_attr.status_code == 303
            assert db.get_source(sources[0].id).include_attribution is True

            r_del = await client.post(f"/sources/{sources[0].id}/delete")
            assert r_del.status_code == 303
            assert db.list_sources() == []

            r_qr = await client.get("/qr.png")
            assert r_qr.status_code == 200
            assert r_qr.headers["content-type"].startswith("image/png")

            r_logo = await client.get("/brand/logo.jpg")
            assert r_logo.status_code == 200
            assert r_logo.headers["content-type"].startswith("image/jpeg")
    finally:
        db.close()


async def test_web_dashboard_draft_edit_and_publish(tmp_path: Path) -> None:
    from PIL import Image

    app, db = _make_app(tmp_path)
    try:
        img1 = tmp_path / "f1.jpg"
        img2 = tmp_path / "f2.jpg"
        Image.new("RGB", (400, 400), (30, 60, 90)).save(img1, format="JPEG")
        Image.new("RGB", (400, 400), (90, 60, 30)).save(img2, format="JPEG")

        draft = db.create_draft(
            ExtractedContent(
                external_id="url:nota1",
                source_name="Portal Test",
                title="Titular de prueba",
                body="Cuerpo inicial de la nota",
                link_url="https://portal.test/1",
                local_media_paths=[str(img1), str(img2)],
                source_published_at="2020-01-01T12:00:00+00:00",
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            r_home = await client.get("/")
            assert r_home.status_code == 200
            assert f"/media/{draft.id}/0" in r_home.text
            assert "Publicará 2 de 2 fotos" in r_home.text
            assert "Publicación antigua" in r_home.text

            r_media = await client.get(f"/media/{draft.id}/0")
            assert r_media.status_code == 200
            assert r_media.headers["content-type"].startswith("image/jpeg")

            r_toggle_p = await client.post(f"/drafts/{draft.id}/photos/toggle")
            assert r_toggle_p.status_code == 303
            assert db.get_draft(draft.id).single_photo_only is True

            r_crop = await client.post(f"/drafts/{draft.id}/photos/crop/top")
            assert r_crop.status_code == 303
            with Image.open(img1) as cropped:
                assert cropped.size == (400, 200)

            r_pub = await client.post(
                f"/drafts/{draft.id}/publish",
                data={"caption": "Texto editado desde el panel"},
            )
            assert r_pub.status_code == 303
            updated = db.get_draft(draft.id)
            assert updated.caption == "Texto editado desde el panel"
            assert updated.status == DraftStatus.PUBLISHED
            assert updated.fb_post_id == f"dryrun_1511578112037084_{draft.id}"

            r_check_fb = await client.post("/facebook/check")
            assert r_check_fb.status_code == 303

            draft_web = db.create_draft(
                ExtractedContent(
                    external_id="url:nota_web_only",
                    source_name="Portal Test",
                    title="Nota solo portal",
                    body="Contenido exclusivo para portal web",
                    link_url="https://portal.test/2",
                )
            )
            r_pub_web = await client.post(f"/drafts/{draft_web.id}/publish-web")
            assert r_pub_web.status_code == 303
            updated_web = db.get_draft(draft_web.id)
            assert updated_web.status == DraftStatus.PUBLISHED
            assert updated_web.fb_post_id == f"web_only_{draft_web.id}"

            r_unpub_web = await client.post(f"/drafts/{draft_web.id}/unpublish")
            assert r_unpub_web.status_code == 303
            assert db.get_draft(draft_web.id).status == DraftStatus.DISCARDED
    finally:
        db.close()
