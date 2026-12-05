"""Pruebas para detección de logos con Gemini Visión, banco local dHash y panel web."""

from pathlib import Path

import httpx
import respx
from PIL import Image, ImageDraw

from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.logo_guard import process_images_with_logo_guard
from bootfpub.publishers.facebook_graph import FacebookPagePublisher
from bootfpub.scheduler import SourceMonitorService
from bootfpub.web.app import create_web_app


def _make_image_with_corner_logo(path: Path, bg_color: tuple[int, int, int]) -> None:
    img = Image.new("RGB", (600, 600), bg_color)
    draw = ImageDraw.Draw(img)
    # Círculo amarillo llamativo simulando logo de otro medio en esquina inferior derecha
    draw.ellipse((430, 430, 585, 585), fill=(245, 205, 30), outline=(140, 40, 40), width=4)
    img.save(path, format="JPEG")


async def test_logo_guard_detects_with_ai_saves_bank_and_matches_locally(tmp_path: Path) -> None:
    db = Database(tmp_path / "logo.db")
    downloads_dir = tmp_path / "downloads"
    downloads_dir.mkdir(parents=True, exist_ok=True)

    img1 = downloads_dir / "post1.jpg"
    img2 = downloads_dir / "post2.jpg"
    _make_image_with_corner_logo(img1, (20, 50, 80))
    _make_image_with_corner_logo(img2, (70, 35, 25))

    try:
        gemini_url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
        with respx.mock(assert_all_called=True) as router:
            route = router.post(gemini_url).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "text": (
                                                '{"has_overlay": true, '
                                                '"boxes_1000": [[700, 700, 980, 980]], '
                                                '"description": "Círculo amarillo en esquina inferior derecha"}'
                                            )
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                )
            )

            # 1ª imagen: consulta Gemini y guarda en el banco de logos
            _, det1 = await process_images_with_logo_guard(
                [str(img1)],
                db=db,
                downloads_dir=downloads_dir,
                source_name="Medio Externo",
                api_key="fake-key",
                model="gemini-3.5-flash-lite",
                watermark_enabled=True,
            )
            assert len(det1) == 1
            assert det1[0].matched_bank is False
            assert det1[0].location == "bottom_right"
            assert route.call_count == 1

            bank = db.list_logo_bank()
            assert len(bank) == 1
            assert bank[0].hits == 1
            assert Path(bank[0].image_path).is_file()

            # 2ª imagen con el mismo logo: hace match local con el banco SIN volver a llamar a Gemini
            _, det2 = await process_images_with_logo_guard(
                [str(img2)],
                db=db,
                downloads_dir=downloads_dir,
                source_name="Medio Externo",
                api_key="fake-key",
                model="gemini-3.5-flash-lite",
                watermark_enabled=True,
            )
            assert len(det2) == 1
            assert det2[0].matched_bank is True
            assert route.call_count == 1  # No volvió a llamar a la IA
            assert db.list_logo_bank()[0].hits == 2

        # Verificar que el panel web sirve la imagen del banco y permite eliminarla
        settings = Settings(
            _env_file=None,
            gemini_api_key="",
            db_path=str(tmp_path / "logo.db"),
            downloads_dir=str(downloads_dir),
            fb_page_id="1511578112037084",
            fb_page_access_token="tok",
            dry_run=True,
        )
        pub = FacebookPagePublisher(settings.fb_page_id, settings.fb_page_access_token, dry_run=True)
        mon = SourceMonitorService(settings, db, pub)
        app = create_web_app(settings, db, pub, mon)
        logo_id = db.list_logo_bank()[0].id
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            r_home = await client.get("/")
            assert r_home.status_code == 200
            assert "Banco de Logos Detectados (1)" in r_home.text
            r_img = await client.get(f"/logos/{logo_id}/image")
            assert r_img.status_code == 200
            assert r_img.headers["content-type"].startswith("image/png")
            r_del = await client.post(f"/logos/{logo_id}/delete")
            assert r_del.status_code == 303
            assert db.list_logo_bank() == []
    finally:
        db.close()
