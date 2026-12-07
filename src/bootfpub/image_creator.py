"""Generador de imágenes editoriales con las especificaciones visuales de Zumbido Informativo."""

from __future__ import annotations

import base64
import html
import logging
import re
import textwrap
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFont

from bootfpub.config import Settings
from bootfpub.media_watermark import DEFAULT_LOGO_PATH, _build_circular_badge, stamp_watermark
from bootfpub.models import CATEGORY_LABELS, PostCategory

logger = logging.getLogger(__name__)

_CATEGORY_THEMES: dict[PostCategory, dict[str, str]] = {
    PostCategory.NOTICIA: {"accent": "#2d6a4f", "bg1": "#10231b", "bg2": "#1f4d36", "tag": "NOTICIA"},
    PostCategory.SUCESO: {"accent": "#d9483b", "bg1": "#231214", "bg2": "#4f191d", "tag": "SUCESO"},
    PostCategory.LEYENDA: {"accent": "#c8963e", "bg1": "#21190d", "bg2": "#443218", "tag": "LEYENDA Y RELATO"},
    PostCategory.DEPORTES: {"accent": "#2a8567", "bg1": "#0f241f", "bg2": "#1b4a3d", "tag": "DEPORTES"},
    PostCategory.NACIONAL: {"accent": "#b8860b", "bg1": "#15211b", "bg2": "#254032", "tag": "NACIONAL"},
    PostCategory.CULTURA: {"accent": "#9a6b3b", "bg1": "#221811", "bg2": "#452f20", "tag": "CULTURA"},
    PostCategory.COMUNIDAD: {"accent": "#34845f", "bg1": "#102419", "bg2": "#1d452f", "tag": "LA AUDIENCIA ZUMBA"},
    PostCategory.CONSEJO: {"accent": "#d97706", "bg1": "#261a08", "bg2": "#4d3411", "tag": "CONSEJO VIRAL"},
    PostCategory.AUTO: {"accent": "#2d6a4f", "bg1": "#10231b", "bg2": "#1f4d36", "tag": "ZUMBIDO INFORMATIVO"},
}

_FONT_CANDIDATES = (
    "/usr/share/fonts/google-noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/inter/Inter-Bold.ttf",
    "/usr/share/fonts/liberation-sans/LiberationSans-Bold.ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
)


def _load_ttf(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


async def _try_gemini_direct_image(
    prompt_text: str,
    settings: Settings,
    output_path: Path,
) -> bool:
    image_model = getattr(settings, "gemini_image_model", "").strip()
    if not settings.gemini_api_key.strip() or not image_model:
        return False
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{image_model}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                url,
                headers={
                    "x-goog-api-key": settings.gemini_api_key.strip(),
                    "Content-Type": "application/json",
                },
                json={
                    "contents": [{"parts": [{"text": prompt_text}]}],
                    "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
                },
            )
            if resp.status_code != 200:
                logger.debug("Modelo de imagen %s no disponible (%s)", image_model, resp.status_code)
                return False
            data = resp.json()
        parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        for part in parts:
            inline = part.get("inlineData") or {}
            b64 = inline.get("data")
            if b64:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                raw = base64.b64decode(b64)
                from io import BytesIO

                with Image.open(BytesIO(raw)) as img:
                    img.convert("RGB").save(output_path, format="JPEG", quality=92)
                if settings.watermark_enabled:
                    stamp_watermark(output_path)
                return True
    except Exception as exc:
        logger.debug("Fallback tras intento de imagen directa Gemini: %s", exc)
    return False


async def _generate_ai_editorial_svg(
    headline: str,
    summary: str,
    category: PostCategory,
    settings: Settings,
    custom_prompt: str | None = None,
) -> str:
    """Usa Gemini texto para generar una ilustración vectorial SVG limpia acorde al tema."""
    theme = _CATEGORY_THEMES.get(category, _CATEGORY_THEMES[PostCategory.NOTICIA])
    fallback_svg = (
        '<svg viewBox="0 0 1200 675" xmlns="http://www.w3.org/2000/svg">'
        f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0%" stop-color="{theme["bg1"]}"/><stop offset="100%" stop-color="{theme["bg2"]}"/>'
        '</linearGradient></defs>'
        '<rect width="1200" height="675" fill="url(#g)"/>'
        f'<circle cx="960" cy="210" r="240" fill="{theme["accent"]}" opacity="0.22"/>'
        '<circle cx="1010" cy="240" r="150" fill="#e8dfd0" opacity="0.08"/>'
        '<path d="M0 540 Q 320 460 660 525 T 1200 470 L 1200 675 L 0 675 Z" fill="#000000" opacity="0.24"/>'
        "</svg>"
    )
    if not settings.gemini_api_key.strip():
        return fallback_svg

    topic = custom_prompt or f"{headline}. {summary[:240]}"
    prompt = (
        "Genera exclusivamente un código SVG limpio de ilustración editorial moderna "
        "(viewBox='0 0 1200 675', width='1200', height='675') para ilustrar una portada de noticias.\n"
        f"Tema visual: {topic}\n"
        f"Categoría: {theme['tag']} | Paleta principal: {theme['bg1']}, {theme['bg2']}, acento {theme['accent']}, crema #e8dfd0.\n"
        "Reglas estrictas:\n"
        "- Solo formas geométricas, paisajes estilizados o siluetas vectoriales elegantes situadas especialmente hacia el lado derecho.\n"
        "- NO incluyas etiquetas <text>, NO pongas letras ni palabras dentro del SVG.\n"
        "- NO uses <script>, <foreignObject>, ni enlaces externos.\n"
        "Devuelve SOLO el bloque <svg ...>...</svg>."
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(
                url,
                headers={
                    "x-goog-api-key": settings.gemini_api_key.strip(),
                    "Content-Type": "application/json",
                },
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.45, "maxOutputTokens": 1800},
                },
            )
            if resp.status_code != 200:
                return fallback_svg
            raw = (
                resp.json()
                .get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
        match = re.search(r"<svg\b[^>]*>.*?</svg>", raw, flags=re.DOTALL | re.IGNORECASE)
        if not match:
            return fallback_svg
        svg = match.group(0)
        svg = re.sub(r"<(script|foreignObject|text)[^>]*>.*?</\1>", "", svg, flags=re.DOTALL | re.IGNORECASE)
        svg = re.sub(r"\son\w+\s*=\s*(['\"]).*?\1", "", svg, flags=re.IGNORECASE)
        return svg
    except Exception:
        return fallback_svg


async def _render_html_editorial_card(
    headline: str,
    summary: str,
    category: PostCategory,
    svg_art: str,
    settings: Settings,
    output_path: Path,
) -> bool:
    """Renderiza portada editorial HD 1200x675 en Chromium headless con sello Zumbido."""
    try:
        from playwright.async_api import async_playwright
    except Exception:
        return False

    theme = _CATEGORY_THEMES.get(category, _CATEGORY_THEMES[PostCategory.NOTICIA])
    cat_label = CATEGORY_LABELS.get(category, "📰 Noticia")
    clean_headline = " ".join(headline.split())[:130] or "Información de última hora"
    clean_lead = " ".join(summary.split())
    if len(clean_lead) > 195:
        clean_lead = clean_lead[:192].rstrip() + "..."

    logo_data_uri = ""
    if DEFAULT_LOGO_PATH.is_file():
        b64 = base64.b64encode(DEFAULT_LOGO_PATH.read_bytes()).decode("ascii")
        logo_data_uri = f"data:image/jpeg;base64,{b64}"

    logo_img = (
        f'<img class="brand-logo" src="{logo_data_uri}" alt="Zumbido Informativo">'
        if settings.watermark_enabled and logo_data_uri
        else ""
    )

    page_html = f"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: 1200px; height: 675px; overflow: hidden; position: relative;
    font-family: 'Inter', 'Noto Sans', 'Liberation Sans', sans-serif;
    background: linear-gradient(135deg, {theme["bg1"]}, {theme["bg2"]});
    color: #f8f5ee;
  }}
  .art-layer {{
    position: absolute; inset: 0; width: 1200px; height: 675px; z-index: 1; opacity: 0.92;
  }}
  .art-layer svg {{ width: 100%; height: 100%; display: block; }}
  .scrim {{
    position: absolute; inset: 0; z-index: 2;
    background: linear-gradient(92deg, rgba(10, 18, 14, 0.90) 0%, rgba(10, 18, 14, 0.72) 55%, rgba(10, 18, 14, 0.25) 100%);
  }}
  .frame {{
    position: relative; z-index: 3; width: 100%; height: 100%;
    padding: 46px 56px 38px;
    display: flex; flex-direction: column; justify-content: space-between;
  }}
  .top-row {{ display: flex; justify-content: space-between; align-items: center; }}
  .cat-pill {{
    display: inline-flex; align-items: center; gap: 10px;
    background: {theme["accent"]}; color: #ffffff;
    padding: 10px 22px; border-radius: 999px;
    font-size: 22px; font-weight: 800; letter-spacing: 0.04em;
    box-shadow: 0 8px 24px rgba(0,0,0,0.32);
  }}
  .brand-pill {{
    display: inline-flex; align-items: center; gap: 12px;
    background: rgba(248, 245, 238, 0.12);
    border: 1px solid rgba(248, 245, 238, 0.26);
    padding: 8px 18px 8px 10px; border-radius: 999px;
    font-size: 20px; font-weight: 700; color: #f6eedf;
    backdrop-filter: blur(6px);
  }}
  .brand-logo {{ width: 52px; height: 52px; border-radius: 50%; object-fit: cover; border: 2px solid #e8dfd0; }}
  .center {{ max-width: 820px; }}
  .accent-bar {{ width: 84px; height: 7px; border-radius: 4px; background: {theme["accent"]}; margin-bottom: 22px; }}
  h1 {{
    font-size: 50px; line-height: 1.12; font-weight: 900; color: #ffffff;
    text-shadow: 0 3px 16px rgba(0,0,0,0.45);
    margin-bottom: 18px;
  }}
  .lead {{
    font-size: 24px; line-height: 1.38; color: #e9e4d9; font-weight: 500;
  }}
  .footer {{
    border-top: 1px solid rgba(255,255,255,0.20);
    padding-top: 16px;
    display: flex; justify-content: space-between; align-items: center;
    font-size: 20px; color: #d8d1c2; font-weight: 600;
  }}
</style>
</head>
<body>
  <div class="art-layer">{svg_art}</div>
  <div class="scrim"></div>
  <div class="frame">
    <div class="top-row">
      <div class="cat-pill">{html.escape(cat_label.upper())}</div>
      <div class="brand-pill">{logo_img}<span>ZUMBIDO INFORMATIVO</span></div>
    </div>
    <div class="center">
      <div class="accent-bar"></div>
      <h1>{html.escape(clean_headline)}</h1>
      <p class="lead">{html.escape(clean_lead)}</p>
    </div>
    <div class="footer">
      <span>{html.escape(settings.page_slogan)}</span>
      <span>zumbidoinformativo.online</span>
    </div>
  </div>
</body>
</html>"""

    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            page = await browser.new_page(viewport={"width": 1200, "height": 675}, device_scale_factor=1)
            await page.set_content(page_html, wait_until="domcontentloaded")
            await page.screenshot(path=str(output_path), type="jpeg", quality=92)
            await browser.close()
        return output_path.is_file() and output_path.stat().st_size > 1000
    except Exception as exc:
        logger.warning("No se pudo renderizar portada HTML con Chromium: %s", exc)
        return False


def _render_pillow_fallback(
    headline: str,
    summary: str,
    category: PostCategory,
    settings: Settings,
    output_path: Path,
) -> Path:
    theme = _CATEGORY_THEMES.get(category, _CATEGORY_THEMES[PostCategory.NOTICIA])
    img = Image.new("RGB", (1200, 675), theme["bg2"])
    draw = ImageDraw.Draw(img)

    draw.rectangle((0, 0, 1200, 675), fill=theme["bg1"])
    draw.rectangle((56, 48, 360, 94), fill=theme["accent"])
    f_cat = _load_ttf(24)
    f_title = _load_ttf(48)
    f_body = _load_ttf(26)
    f_foot = _load_ttf(20)

    draw.text((74, 58), theme["tag"], fill="#ffffff", font=f_cat)
    y = 145
    for line in textwrap.wrap(headline.strip() or "Zumbido Informativo", width=36)[:3]:
        draw.text((56, y), line, fill="#ffffff", font=f_title)
        y += 60
    y += 18
    for line in textwrap.wrap(" ".join(summary.split()), width=58)[:3]:
        draw.text((56, y), line, fill="#e8dfd0", font=f_body)
        y += 36

    draw.line((56, 598, 1144, 598), fill=theme["accent"], width=2)
    draw.text((56, 616), settings.page_slogan[:70], fill="#d8d1c2", font=f_foot)

    if settings.watermark_enabled and DEFAULT_LOGO_PATH.is_file():
        badge = _build_circular_badge(DEFAULT_LOGO_PATH, 112)
        rgba = img.convert("RGBA")
        rgba.paste(badge, (1200 - 150, 44), badge)
        img = rgba.convert("RGB")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, format="JPEG", quality=92)
    return output_path


async def create_editorial_image(
    headline: str,
    summary: str,
    category: PostCategory,
    output_path: Path,
    settings: Settings,
    custom_prompt: str | None = None,
) -> Path:
    """Crea una imagen editorial 1200x675 con estilo y sello de Zumbido Informativo."""
    clean_head = headline.strip() or (custom_prompt or "Zumbido Informativo").strip()
    clean_summary = summary.strip() or clean_head

    direct_prompt = (
        "Fotografía o ilustración editorial periodística profesional, formato horizontal 16:9, "
        f"sobre: {custom_prompt or clean_head}. {clean_summary[:180]}. "
        "Sin texto incrustado, sin marcas de agua de otros medios, iluminación realista limpia."
    )
    if await _try_gemini_direct_image(direct_prompt, settings, output_path):
        return output_path

    svg_art = await _generate_ai_editorial_svg(
        headline=clean_head,
        summary=clean_summary,
        category=category,
        settings=settings,
        custom_prompt=custom_prompt,
    )
    if await _render_html_editorial_card(clean_head, clean_summary, category, svg_art, settings, output_path):
        return output_path

    return _render_pillow_fallback(clean_head, clean_summary, category, settings, output_path)
