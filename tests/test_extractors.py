"""Pruebas para extractores web, RSS y utilidades de Facebook."""

from bootfpub.extractors.fb_scraper import (
    _detect_challenge_or_login,
    _export_fb_cookies_netscape,
    _unwrap_fb_redirect,
    is_facebook_video_url,
    parse_fb_video_og_metadata,
)
from bootfpub.extractors.rss_watcher import parse_rss_xml
from bootfpub.extractors.web_article import (
    canonicalize_url,
    extract_urls_from_text,
    is_facebook_url,
    parse_article_html,
)


def test_url_helpers_and_canonicalize() -> None:
    text = "Mira esta nota https://ejemplo.com/noticia?id=42&utm_source=fb&fbclid=XYZ123 gracias!"
    urls = extract_urls_from_text(text)
    assert urls == ["https://ejemplo.com/noticia?id=42&utm_source=fb&fbclid=XYZ123"]
    assert canonicalize_url(urls[0]) == "https://ejemplo.com/noticia?id=42"
    assert is_facebook_url("https://www.facebook.com/eluniversal/posts/123") is True
    assert is_facebook_url("https://fb.watch/abc123") is True
    assert is_facebook_url("https://jornada.com.mx/nota") is False


def test_parse_article_html_opengraph_and_jsonld() -> None:
    html = """
    <html>
      <head>
        <meta property="og:title" content="Titular de prueba" />
        <meta property="og:description" content="Bajada de la nota periodística." />
        <meta property="og:image" content="/imagenes/portada.jpg" />
        <meta property="og:site_name" content="Nayarit Noticias" />
      </head>
      <body></body>
    </html>
    """
    content = parse_article_html(html, "https://noticias.example.com/2026/nota?utm_medium=social")
    assert content.title == "Titular de prueba"
    assert content.body == "Bajada de la nota periodística."
    assert content.source_name == "Nayarit Noticias"
    assert content.link_url == "https://noticias.example.com/2026/nota"
    assert content.image_urls == ["https://noticias.example.com/imagenes/portada.jpg"]


def test_parse_rss_xml() -> None:
    rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
      <channel>
        <title>Periódico Central</title>
        <item>
          <guid>nota-001</guid>
          <title>Aprueban nueva ley local</title>
          <link>https://central.test/nota-001?utm_source=rss</link>
          <description>&lt;p&gt;Texto &lt;b&gt;importante&lt;/b&gt; de la nota.&lt;/p&gt;</description>
          <media:content url="https://central.test/foto.jpg" medium="image" />
        </item>
      </channel>
    </rss>"""
    items = parse_rss_xml(rss, source_name="Fallback", feed_url="https://central.test/rss")
    assert len(items) == 1
    assert items[0].source_name == "Periódico Central"
    assert items[0].title == "Aprueban nueva ley local"
    assert items[0].body == "Texto importante de la nota."
    assert items[0].link_url == "https://central.test/nota-001"
    assert items[0].image_urls == ["https://central.test/foto.jpg"]


def test_fb_redirect_unwrap_and_challenge_detection() -> None:
    wrapped = "https://l.facebook.com/l.php?u=https%3A%2F%2Fmedio.mx%2Fnota%3Ffbclid%3D123&h=abc"
    assert _unwrap_fb_redirect(wrapped) == "https://medio.mx/nota"
    assert _detect_challenge_or_login("https://www.facebook.com/login/", "Inicia sesión") is not None
    assert _detect_challenge_or_login("https://www.facebook.com/pagina", "Contenido normal") is None


def test_source_published_at_extraction_and_age_calculation() -> None:
    from datetime import UTC, datetime, timedelta
    from bootfpub.models import describe_source_age

    html = """
    <html><head>
      <meta property="og:title" content="Nota con fecha" />
      <meta property="article:published_time" content="2026-12-01T10:00:00+00:00" />
    </head><body></body></html>
    """
    article = parse_article_html(html, "https://noticias.example.com/nota-fecha")
    assert article.source_published_at == "2026-12-01T10:00:00+00:00"

    rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Medio</title><item>
      <guid>g1</guid><title>T</title><link>https://m.test/1</link>
      <pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate>
    </item></channel></rss>"""
    rss_items = parse_rss_xml(rss, "Fallback", "https://m.test/rss")
    assert rss_items[0].source_published_at == "2026-12-01T10:00:00+00:00"

    now = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)
    label_old, is_old = describe_source_age("2026-12-01T10:00:00+00:00", now=now)
    assert is_old is True
    assert "hace 3 días" in label_old

    recent_iso = (now - timedelta(hours=3)).isoformat(timespec="seconds")
    label_recent, is_old_recent = describe_source_age(recent_iso, now=now)
    assert is_old_recent is False
    assert "hace 3 h" in label_recent

    fb_label, fb_old = describe_source_age("4 d", now=now)
    assert fb_old is True
    assert "4 d" in fb_label


def test_facebook_video_url_detection_and_og_metadata_parsing() -> None:
    assert is_facebook_video_url("https://www.facebook.com/reel/1863979444645133/") is True
    assert (
        is_facebook_video_url(
            "https://www.facebook.com/MiguelAngelLunaNoticiasNayarit/videos/1958976648401222/"
        )
        is True
    )
    assert is_facebook_video_url("https://fb.watch/abc123/") is True
    assert is_facebook_video_url("https://www.facebook.com/EnPuntoNayarit/posts/123") is False

    body, page_name = parse_fb_video_og_metadata(
        "76 mil reproducciones · 1,1 mil reacciones | JOVEN MUJER PIERDE LA VIDA EN TEPIC... | Miguel Ángel Luna Noticias",
        "JOVEN MUJER PIERDE LA VIDA EN TEPIC. Un derrape de motocicleta desató el trágico suceso sobre la avenida Tecnológico.",
    )
    assert page_name == "Miguel Ángel Luna Noticias"
    assert "Un derrape de motocicleta" in body
    assert "reproducciones" not in body.lower()

    reel_body, reel_page = parse_fb_video_og_metadata(
        "CERRARON CARRILES CENTRALES DE AVENIDA TECNOLÓGICO | En Punto Nayarit",
        "Video.",
    )
    assert reel_page == "En Punto Nayarit"
    assert reel_body == "CERRARON CARRILES CENTRALES DE AVENIDA TECNOLÓGICO"


def test_export_fb_cookies_netscape(tmp_path) -> None:
    import json

    state_file = tmp_path / "fb_session.json"
    out_file = tmp_path / "cookies.txt"

    state_file.write_text(json.dumps({"cookies": [{"name": "datr", "value": "x", "domain": ".facebook.com"}]}))
    assert _export_fb_cookies_netscape(state_file, out_file) is False

    state_file.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "c_user", "value": "123", "domain": ".facebook.com", "path": "/", "secure": True, "expires": 1900000000},
                    {"name": "xs", "value": "abc", "domain": ".facebook.com", "path": "/", "secure": True, "expires": 1900000000},
                ]
            }
        )
    )
    assert _export_fb_cookies_netscape(state_file, out_file) is True
    written = out_file.read_text(encoding="utf-8")
    assert "c_user\t123" in written
    assert "xs\tabc" in written
