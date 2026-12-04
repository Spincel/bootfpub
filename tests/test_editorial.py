"""Pruebas para motor editorial, filtro de palabras, autodetección por URL y cambios de enfoque."""

from pathlib import Path

import httpx
import respx

from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.editorial import (
    DEFAULT_WORD_FILTERS,
    apply_word_filter,
    clean_source_noise,
    detect_category,
    detect_category_with_confidence,
    format_editorial_post,
)
from bootfpub.media_watermark import stamp_watermark
from bootfpub.extractors.source_discovery import discover_source_from_url
from bootfpub.models import ExtractedContent, PostCategory, SourceType
from bootfpub.publishers.facebook_graph import FacebookPagePublisher
from bootfpub.scheduler import SourceMonitorService
from bootfpub.web.app import create_web_app


def test_detect_category_and_word_filter() -> None:
    assert detect_category("La leyenda del callejón en Santiago", "Cuentan los abuelos del fantasma.") == PostCategory.LEYENDA
    assert detect_category("Victoria en el estadio", "Gol al minuto 89 en la jornada de Liga MX.") == PostCategory.DEPORTES
    assert detect_category("Operativo de la Fiscalía", "Reportan balacera y detenido tras choque.") == PostCategory.SUCESO
    cat_uncertain, confident = detect_category_with_confidence(None, "Texto muy general sin pistas claras.")
    assert cat_uncertain == PostCategory.NOTICIA
    assert confident is False

    filtered = apply_word_filter(
        "Intentaron matar a la víctima; el asesinato conmocionó, no la matemática.",
        DEFAULT_WORD_FILTERS,
    )
    assert "m4t4r" in filtered
    assert "4s3s1n4t0" in filtered
    # No debe romper palabras que solo contienen subcadenas (como 'matemática')
    assert "matemática" in filtered


def test_editorial_rewrite_and_noise_cleanup() -> None:
    raw = (
        "Síguenos en nuestra página.\n"
        "Detienen a sujeto tras intentar matar a otro en Tepic… Ver más\n"
        "Ahora puedes mostrarme tu apoyo al enviarme estrellas. "
        "Las estrellas me ayudan a tener tu apoyo para seguir en mi caminar.\n"
        "Dale like"
    )
    cleaned = clean_source_noise(raw)
    assert "Síguenos" not in cleaned
    assert "Dale like" not in cleaned
    assert "estrellas" not in cleaned
    assert "Ver más" not in cleaned

    formatted = format_editorial_post(
        title=None,
        body="Vehículo Kia choca en avenida principal de Tepic. Autoridades acudieron al sitio tras el reporte ciudadano.",
        category=PostCategory.SUCESO,
        source_name="Medio Local",
        filters=DEFAULT_WORD_FILTERS,
        seed="item-1",
    )
    assert "Vehículo Kia choca en avenida principal de Tepic" in formatted
    assert "ℹ️ Vía: Medio Local" not in formatted
    assert formatted.endswith("🦟 Zumbido Informativo — Zumbando la Noticia en Nayarit y México")

    # No debe duplicar 'DE ÚLTIMA HORA' ni dejar 'EN UN MOMENTO MÁS INFORMACIÓN...'
    rephrased = format_editorial_post(
        title=None,
        body=(
            "DE ÚLTIMA HORA...\n"
            "Hombre m4t4 a su mamá esto en Lerdo de Tejada, donde comentan no soportó y muere.\n"
            "Que en paz descanse\n"
            "EN UN MOMENTO MÁS INFORMACIÓN..."
        ),
        category=PostCategory.SUCESO,
        source_name="Otro",
        filters=DEFAULT_WORD_FILTERS,
        seed="item-2",
    )
    assert "DE ÚLTIMA HORA" not in rephrased
    assert "EN UN MOMENTO MÁS INFORMACIÓN" not in rephrased
    assert "en la localidad de" in rephrased
    assert "perdió la vida" in rephrased


def test_watermark_stamps_circular_badge(tmp_path: Path) -> None:
    from PIL import Image

    photo = tmp_path / "noticia.jpg"
    Image.new("RGB", (600, 400), (120, 140, 160)).save(photo, format="JPEG")
    before_bytes = photo.read_bytes()
    out = stamp_watermark(photo)
    assert out == photo
    assert photo.read_bytes() != before_bytes


async def test_discover_source_from_url_only() -> None:
    with respx.mock(assert_all_called=True) as router:
        router.get("https://www.facebook.com/NayaritAlDia").mock(
            return_value=httpx.Response(
                200,
                text='<html><head><meta property="og:title" content="Nayarit al Día | Facebook"></head></html>',
            )
        )
        router.get("https://portalnoticias.mx/").mock(
            return_value=httpx.Response(
                200,
                text=(
                    '<html><head><meta property="og:site_name" content="Portal Noticias MX">'
                    '<link rel="alternate" type="application/rss+xml" href="/rss.xml"></head></html>'
                ),
            )
        )
        async with httpx.AsyncClient() as client:
            fb = await discover_source_from_url("https://www.facebook.com/NayaritAlDia?mibextid=123", client=client)
            assert fb.source_type == SourceType.FACEBOOK
            assert fb.name == "Nayarit al Día"
            assert fb.url == "https://www.facebook.com/NayaritAlDia"

            rss = await discover_source_from_url("https://portalnoticias.mx/", client=client)
            assert rss.source_type == SourceType.RSS
            assert rss.name == "Portal Noticias MX"
            assert rss.url == "https://portalnoticias.mx/rss.xml"


async def test_web_url_only_add_category_switch_and_word_filters(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        gemini_api_key="",
        telegram_bot_token="123:test",
        telegram_allowed_user_ids=[42],
        fb_page_id="1511578112037084",
        fb_page_access_token="tok",
        dry_run=True,
        db_path=str(tmp_path / "ed.db"),
        downloads_dir=str(tmp_path / "downloads"),
        fb_storage_state_path=str(tmp_path / "fb_session.json"),
    )
    db = Database(settings.db_file)
    publisher = FacebookPagePublisher(settings.fb_page_id, settings.fb_page_access_token, dry_run=True)
    monitor = SourceMonitorService(settings, db, publisher)
    app = create_web_app(settings, db, publisher, monitor)

    try:
        draft = db.create_draft(
            ExtractedContent(
                external_id="url:leyenda1",
                source_name="Crónicas",
                title="El fantasma del puente",
                body="Relato antiguo sobre un misterio y asesinato en la hacienda.",
                link_url="https://cronicas.test/1",
            )
        )
        # Se aplica filtro y auto-detección
        assert "4s3s1n4t0" in draft.caption

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # Agregar regla personalizada de filtro desde web
            r_filter = await client.post(
                "/filters",
                data={"word": "misterio", "replacement": "m1st3r10"},
            )
            assert r_filter.status_code == 303

            # Cambiar categoría del borrador (sin referencia por defecto y con referencia)
            r_cat = await client.post(
                f"/drafts/{draft.id}/category",
                data={"category": PostCategory.LEYENDA.value},
            )
            assert r_cat.status_code == 303
            updated = db.get_draft(draft.id)
            assert updated.category == PostCategory.LEYENDA
            assert updated.include_attribution is False
            assert "Vía: Crónicas" not in updated.caption
            assert "m1st3r10" in updated.caption
            assert "4s3s1n4t0" in updated.caption

            r_cat_ref = await client.post(
                f"/drafts/{draft.id}/category",
                data={"category": PostCategory.LEYENDA.value, "include_attribution": "true"},
            )
            assert r_cat_ref.status_code == 303
            updated_ref = db.get_draft(draft.id)
            assert updated_ref.include_attribution is True
            assert "Vía: Crónicas" in updated_ref.caption
    finally:
        db.close()


def test_institutional_source_attribution_and_clean_splits() -> None:
    raw_body = (
        "Por instrucciones del presidente municipal, C. Gabriel Correa Alvarado, se realizan trabajos de limpieza "
        "y mantenimiento sobre la calle Chapultepec.\n"
        "El presidente municipal en compañía del regidor, Lic. Jocsan Abraham Martínez acudió a supervisar estas acciones. "
        "Queremos que nuestra gente y quienes nos visitan encuentren un espacio limpio.\n"
        "#EsTiempoDeTuxpan #EsTiempoDeNuestraGente"
    )
    without_origin = format_editorial_post(
        title=None,
        body=raw_body,
        category=PostCategory.NOTICIA,
        source_name="Gobierno de Tuxpan Nayarit",
        include_attribution=False,
        seed="tuxpan-76",
    )
    assert "Gobierno de Tuxpan Nayarit" not in without_origin
    assert "Queremos que" not in without_origin
    assert "Indicaron que buscan que" in without_origin
    assert "#EsTiempoDeTuxpan" not in without_origin
    assert "Lic.\n\nJocsan" not in without_origin
    assert "\nC. Gabriel Correa Alvarado" not in without_origin

    with_origin = format_editorial_post(
        title=None,
        body=raw_body,
        category=PostCategory.NOTICIA,
        source_name="Gobierno de Tuxpan Nayarit",
        include_attribution=True,
        seed="tuxpan-76",
    )
    assert "el Gobierno de Tuxpan Nayarit" in with_origin
    assert "ℹ️ Vía: Gobierno de Tuxpan Nayarit" in with_origin


def test_tags_at_bottom_skips_standalone_oficial_and_crops_cleanly(tmp_path: Path) -> None:
    from PIL import Image
    from bootfpub.media_watermark import crop_image_top

    body = (
        "OFICIAL\n"
        "CARAVANA COCA-COLA EN TEPIC\n"
        "La Caravana Coca-Cola recorrerá las principales avenidas de la capital nayarita."
    )
    formatted = format_editorial_post(
        title=None,
        body=body,
        category=PostCategory.CULTURA,
        source_name="Facebook",
        seed="caravana-92",
    )
    lines = [ln for ln in formatted.splitlines() if ln.strip()]
    assert lines[0] == "CARAVANA COCA-COLA EN TEPIC"
    assert "AGENDA CULTURAL | OFICIAL" not in formatted
    assert "Lo que debes conocer" not in formatted
    assert "🎭 #Cultura" in lines[-2]

    collage = tmp_path / "collage.jpg"
    Image.new("RGB", (500, 500), (20, 40, 60)).save(collage, format="JPEG")
    stamp_watermark(collage)
    assert (tmp_path / ".originals" / "collage.jpg").is_file()
    crop_image_top(collage, keep_top_fraction=0.50, watermark_enabled=True)
    with Image.open(collage) as cropped:
        assert cropped.size == (500, 250)
