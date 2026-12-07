"""Generador de portadas ilustradas estilo infografía cómic editorial para Zumbido Informativo."""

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
from bootfpub.models import PostCategory

logger = logging.getLogger(__name__)

_IMG_WIDTH = 1080
_IMG_HEIGHT = 1350

_CATEGORY_STYLES: dict[PostCategory, dict[str, str]] = {
    PostCategory.CONSEJO: {
        "banner_bg": "linear-gradient(90deg, #5b3cc4 0%, #8338ec 55%, #6d28d9 100%)",
        "left_icon": "✅",
        "right_icon": "💡",
        "banner_text": "¿SIRVE O PURO CUENTO?",
        "sky1": "#29465b",
        "sky2": "#4f6d7a",
        "accent": "#f59e0b",
        "pillow_bg": "#243b4a",
    },
    PostCategory.SUCESO: {
        "banner_bg": "linear-gradient(90deg, #b91c1c 0%, #dc2626 55%, #991b1b 100%)",
        "left_icon": "🚨",
        "right_icon": "⚠️",
        "banner_text": "ALERTA EN LA REGIÓN",
        "sky1": "#2c2438",
        "sky2": "#4e3952",
        "accent": "#f59e0b",
        "pillow_bg": "#362538",
    },
    PostCategory.NOTICIA: {
        "banner_bg": "linear-gradient(90deg, #166534 0%, #15803d 55%, #14532d 100%)",
        "left_icon": "📰",
        "right_icon": "📡",
        "banner_text": "AL MOMENTO · NAYARIT",
        "sky1": "#1d3d4a",
        "sky2": "#356173",
        "accent": "#fbbf24",
        "pillow_bg": "#1c3b47",
    },
    PostCategory.LEYENDA: {
        "banner_bg": "linear-gradient(90deg, #78350f 0%, #b45309 55%, #92400e 100%)",
        "left_icon": "📜",
        "right_icon": "🕯️",
        "banner_text": "HISTORIA Y LEYENDA",
        "sky1": "#211d36",
        "sky2": "#3e3357",
        "accent": "#fcd34d",
        "pillow_bg": "#2b233d",
    },
    PostCategory.DEPORTES: {
        "banner_bg": "linear-gradient(90deg, #065f46 0%, #059669 55%, #047857 100%)",
        "left_icon": "⚽",
        "right_icon": "🏆",
        "banner_text": "PASIÓN DEPORTIVA",
        "sky1": "#143742",
        "sky2": "#255e6e",
        "accent": "#fde047",
        "pillow_bg": "#18424d",
    },
    PostCategory.NACIONAL: {
        "banner_bg": "linear-gradient(90deg, #1e3a8a 0%, #1d4ed8 55%, #1e40af 100%)",
        "left_icon": "🇲🇽",
        "right_icon": "🏛️",
        "banner_text": "PANORAMA NACIONAL",
        "sky1": "#1e304a",
        "sky2": "#33517a",
        "accent": "#fbbf24",
        "pillow_bg": "#1e324d",
    },
    PostCategory.CULTURA: {
        "banner_bg": "linear-gradient(90deg, #701a75 0%, #a21caf 55%, #86198f 100%)",
        "left_icon": "🎭",
        "right_icon": "🎨",
        "banner_text": "CULTURA Y TRADICIÓN",
        "sky1": "#2d1d42",
        "sky2": "#523173",
        "accent": "#fcd34d",
        "pillow_bg": "#37214f",
    },
    PostCategory.COMUNIDAD: {
        "banner_bg": "linear-gradient(90deg, #1f5a38 0%, #2d6a4f 55%, #b45309 100%)",
        "left_icon": "📣",
        "right_icon": "🦟",
        "banner_text": "LA AUDIENCIA ZUMBA",
        "sky1": "#1e3f47",
        "sky2": "#376570",
        "accent": "#fbbf24",
        "pillow_bg": "#21464f",
    },
    PostCategory.AUTO: {
        "banner_bg": "linear-gradient(90deg, #166534 0%, #15803d 55%, #14532d 100%)",
        "left_icon": "📰",
        "right_icon": "🦟",
        "banner_text": "ZUMBIDO INFORMATIVO",
        "sky1": "#1d3d4a",
        "sky2": "#356173",
        "accent": "#fbbf24",
        "pillow_bg": "#1c3b47",
    },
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


async def _try_hf_flux_image(
    scene_prompt: str,
    settings: Settings,
    output_path: Path,
) -> bool:
    """Opcional: genera escena ilustrada raster si HF_API_TOKEN está configurado."""
    hf_token = getattr(settings, "hf_api_token", "").strip()
    if not hf_token:
        return False
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                "https://router.huggingface.co/hf-inference/models/black-forest-labs/FLUX.1-schnell",
                headers={"Authorization": f"Bearer {hf_token}"},
                json={"inputs": scene_prompt},
            )
            if resp.status_code != 200 or not resp.headers.get("content-type", "").startswith("image"):
                return False
            from io import BytesIO

            with Image.open(BytesIO(resp.content)) as im:
                im.convert("RGB").resize((_IMG_WIDTH, _IMG_HEIGHT), Image.Resampling.LANCZOS).save(
                    output_path, format="JPEG", quality=92
                )
            return output_path.is_file()
    except Exception as exc:
        logger.debug("Fallback tras intento de imagen HF FLUX: %s", exc)
        return False


def _default_scene_svg(style: dict[str, str]) -> str:
    return (
        f'<svg viewBox="0 0 {_IMG_WIDTH} {_IMG_HEIGHT}" xmlns="http://www.w3.org/2000/svg">'
        f'<defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" stop-color="{style["sky1"]}"/><stop offset="100%" stop-color="{style["sky2"]}"/>'
        '</linearGradient></defs>'
        f'<rect width="{_IMG_WIDTH}" height="{_IMG_HEIGHT}" fill="url(#sky)"/>'
        '<circle cx="540" cy="640" r="320" fill="#fbbf24" opacity="0.14"/>'
        '<rect x="0" y="790" width="1080" height="560" fill="#2d3a32" stroke="#18120d" stroke-width="6"/>'
        '<rect x="90" y="540" width="210" height="320" rx="10" fill="#d97757" stroke="#18120d" stroke-width="6"/>'
        '<rect x="780" y="510" width="220" height="350" rx="10" fill="#4f7cac" stroke="#18120d" stroke-width="6"/>'
        '<rect x="130" y="600" width="55" height="65" rx="6" fill="#fef08a" stroke="#18120d" stroke-width="4"/>'
        '<rect x="210" y="600" width="55" height="65" rx="6" fill="#fef08a" stroke="#18120d" stroke-width="4"/>'
        '<rect x="820" y="575" width="60" height="75" rx="6" fill="#fef08a" stroke="#18120d" stroke-width="4"/>'
        '<rect x="910" y="575" width="60" height="75" rx="6" fill="#fef08a" stroke="#18120d" stroke-width="4"/>'
        '<ellipse cx="540" cy="1090" rx="460" ry="180" fill="#475569" stroke="#18120d" stroke-width="6"/>'
        '<path d="M120 1120 L960 1120" stroke="#fbbf24" stroke-width="10" stroke-dasharray="38 28" stroke-linecap="round"/>'
        "</svg>"
    )


async def _generate_comic_scene_svg(
    headline: str,
    summary: str,
    category: PostCategory,
    settings: Settings,
    custom_prompt: str | None = None,
) -> str:
    """Usa Gemini para ilustrar una escena estilo cómic 2D alusiva al tema de la nota."""
    style = _CATEGORY_STYLES.get(category, _CATEGORY_STYLES[PostCategory.NOTICIA])
    fallback_svg = _default_scene_svg(style)
    if not settings.gemini_api_key.strip():
        return fallback_svg

    topic = custom_prompt or f"{headline}. {summary[:300]}"
    prompt = (
        f"Genera un SVG limpio y profesional (viewBox='0 0 {_IMG_WIDTH} {_IMG_HEIGHT}', width='{_IMG_WIDTH}', height='{_IMG_HEIGHT}') "
        "en estilo **ilustración editorial vectorial moderna (estilo Kurzgesagt / gráfico informativo moderno)** que represente visualmente esta nota:\n"
        f"TEMA: {topic}\n\n"
        "REGLAS DE COMPOSICIÓN ESTRICTAS:\n"
        "1. Mitad superior (y=0 a y=460): fondo limpio en cielo/ambiente atmosférico con degradado suave para que el titular dorado resalte perfecto.\n"
        "2. Mitad inferior y centro (y=460 a y=1320): ilustra objetos, lugares e íconos CLAROS y bien proporcionados del tema "
        "(ej. coladeras abiertas/baches: perspectiva de calle y banqueta limpia, registro circular abierto con agua/profundidad, conos naranjas reflejantes bien trazados, cinta de precaución, casas urbanas; "
        "sopas instantáneas/comida: tazón humeante bien detallado en mesa, palillos, reloj de arena/tiempo, ícono anatómico estilizado brillante; "
        "vialidad: carretera con líneas, semáforo brillante, patrulla estilizada limpia con torreta; "
        "historia/leyenda: puente antiguo de piedra con arcos, farol encendido, neblina cálida, luna).\n"
        "3. MUY IMPORTANTE: NO dibujes personajes con brazos de palito ni caras caricaturezcas deformes. Enfócate en los objetos principales, edificios, naturaleza, íconos y siluetas limpias si hicieran falta.\n"
        "4. Usa trazos limpios (stroke='#1b1410' stroke-width='3.5'), colores vivos armónicos, sombras suaves y degradados SVG (<linearGradient>/<radialGradient>). Usa entre 20 y 40 elementos bien formados cerrando siempre con </svg>.\n"
        "5. PROHIBIDO incluir <text>, <tspan>, letras, <script>, <foreignObject> o URLs externas.\n"
        "Responde SOLO con el bloque <svg ...>...</svg>."
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=40.0) as client:
            resp = await client.post(
                url,
                headers={
                    "x-goog-api-key": settings.gemini_api_key.strip(),
                    "Content-Type": "application/json",
                },
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.55, "maxOutputTokens": 8192},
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
        if match:
            svg = match.group(0)
        else:
            start_match = re.search(r"<svg\b[^>]*>.*", raw, flags=re.DOTALL | re.IGNORECASE)
            if not start_match:
                return fallback_svg
            svg = re.sub(r"<[^>]*$", "", start_match.group(0)).rstrip() + "</svg>"
        svg = re.sub(r"<(script|foreignObject|text)[^>]*>.*?</\1>", "", svg, flags=re.DOTALL | re.IGNORECASE)
        svg = re.sub(r"\son\w+\s*=\s*(['\"]).*?\1", "", svg, flags=re.IGNORECASE)
        return svg
    except Exception:
        return fallback_svg


async def _render_comic_card_html(
    headline: str,
    category: PostCategory,
    svg_art: str,
    settings: Settings,
    output_path: Path,
) -> bool:
    """Renderiza portada vertical 1080x1350 estilo infografía cómic editorial con sello circular."""
    try:
        from playwright.async_api import async_playwright
    except Exception:
        return False

    style = _CATEGORY_STYLES.get(category, _CATEGORY_STYLES[PostCategory.NOTICIA])
    short_title = " ".join(headline.split()).upper()
    if len(short_title) > 74:
        short_title = short_title[:71].rsplit(" ", 1)[0].rstrip(".,;:") + "..."

    title_size = "74px" if len(short_title) <= 44 else ("62px" if len(short_title) <= 62 else "54px")

    logo_data_uri = ""
    if DEFAULT_LOGO_PATH.is_file():
        b64 = base64.b64encode(DEFAULT_LOGO_PATH.read_bytes()).decode("ascii")
        logo_data_uri = f"data:image/jpeg;base64,{b64}"

    stamp_html = (
        f'<img class="corner-seal" src="{logo_data_uri}" alt="Zumbido Informativo">'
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
    width: {_IMG_WIDTH}px; height: {_IMG_HEIGHT}px; overflow: hidden; position: relative;
    font-family: 'Inter', 'Noto Sans', 'Liberation Sans', sans-serif;
    background: linear-gradient(180deg, {style["sky1"]} 0%, {style["sky2"]} 45%, #1e2420 100%);
  }}
  .scene-layer {{
    position: absolute; inset: 0; width: {_IMG_WIDTH}px; height: {_IMG_HEIGHT}px; z-index: 1;
  }}
  .scene-layer svg {{ width: 100%; height: 100%; display: block; }}
  .top-scrim {{
    position: absolute; top: 0; left: 0; right: 0; height: 500px; z-index: 2;
    background: linear-gradient(180deg, rgba(12, 16, 20, 0.72) 0%, rgba(12, 16, 20, 0.36) 65%, rgba(12, 16, 20, 0) 100%);
  }}
  .header-overlay {{
    position: relative; z-index: 3; width: 100%;
    padding: 36px 52px 0;
    display: flex; flex-direction: column; align-items: center; text-align: center;
  }}
  .top-pill {{
    display: inline-flex; align-items: center; justify-content: space-between; gap: 18px;
    width: 100%; max-width: 900px;
    background: {style["banner_bg"]};
    border: 4px solid #1b1410;
    border-radius: 999px;
    padding: 12px 24px;
    box-shadow: 0 8px 0 rgba(27, 20, 16, 0.72);
    margin-bottom: 26px;
  }}
  .pill-icon {{
    width: 56px; height: 56px; border-radius: 50%;
    background: rgba(255,255,255,0.18);
    border: 3px solid #1b1410;
    display: flex; align-items: center; justify-content: center;
    font-size: 32px;
  }}
  .pill-title {{
    font-size: 36px; font-weight: 900; letter-spacing: 0.03em; color: #ffffff;
    text-shadow: 0 3px 0 #1b1410;
  }}
  .comic-headline {{
    font-size: {title_size};
    line-height: 1.07;
    font-weight: 900;
    text-transform: uppercase;
    letter-spacing: -0.01em;
    color: #fbbf24;
    -webkit-text-stroke: 4px #18120d;
    paint-order: stroke fill;
    text-shadow: 0 7px 0 #18120d, 0 12px 24px rgba(0, 0, 0, 0.55);
    max-width: 960px;
  }}
  .corner-seal {{
    position: absolute; right: 28px; bottom: 28px; z-index: 4;
    width: 176px; height: 176px; border-radius: 50%; object-fit: cover;
    border: 5px solid #e8dfd0;
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.55);
  }}
</style>
</head>
<body>
  <div class="scene-layer">{svg_art}</div>
  <div class="top-scrim"></div>
  <div class="header-overlay">
    <div class="top-pill">
      <div class="pill-icon">{html.escape(style["left_icon"])}</div>
      <div class="pill-title">{html.escape(style["banner_text"])}</div>
      <div class="pill-icon">{html.escape(style["right_icon"])}</div>
    </div>
    <h1 class="comic-headline">{html.escape(short_title)}</h1>
  </div>
  {stamp_html}
</body>
</html>"""

    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            page = await browser.new_page(viewport={"width": _IMG_WIDTH, "height": _IMG_HEIGHT}, device_scale_factor=1)
            await page.set_content(page_html, wait_until="domcontentloaded")
            await page.screenshot(path=str(output_path), type="jpeg", quality=92)
            await browser.close()
        return output_path.is_file() and output_path.stat().st_size > 1000
    except Exception as exc:
        logger.warning("No se pudo renderizar portada cómic con Chromium: %s", exc)
        return False


def _render_pillow_fallback(
    headline: str,
    summary: str,
    category: PostCategory,
    settings: Settings,
    output_path: Path,
) -> Path:
    style = _CATEGORY_STYLES.get(category, _CATEGORY_STYLES[PostCategory.NOTICIA])
    img = Image.new("RGB", (_IMG_WIDTH, _IMG_HEIGHT), style["pillow_bg"])
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle((70, 44, _IMG_WIDTH - 70, 126), radius=40, fill=style["accent"], outline="#18120d", width=4)
    f_banner = _load_ttf(34)
    f_title = _load_ttf(62)
    f_sub = _load_ttf(30)

    draw.text((135, 64), style["banner_text"], fill="#18120d", font=f_banner)
    y = 175
    for line in textwrap.wrap((headline.strip() or "ZUMBIDO INFORMATIVO").upper(), width=22)[:4]:
        draw.text((74, y), line, fill="#fbbf24", font=f_title, stroke_width=5, stroke_fill="#18120d")
        y += 74

    draw.rectangle((0, 760, _IMG_WIDTH, _IMG_HEIGHT), fill="#2e4038", outline="#18120d", width=5)
    y_sub = 830
    for line in textwrap.wrap(" ".join(summary.split()), width=42)[:4]:
        draw.text((74, y_sub), line, fill="#f5efe2", font=f_sub)
        y_sub += 42

    if settings.watermark_enabled and DEFAULT_LOGO_PATH.is_file():
        badge = _build_circular_badge(DEFAULT_LOGO_PATH, 168)
        rgba = img.convert("RGBA")
        rgba.paste(badge, (_IMG_WIDTH - 196, _IMG_HEIGHT - 196), badge)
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
    """Crea una imagen alusiva 1080x1350 estilo cómic/infografía editorial de Zumbido Informativo."""
    clean_head = headline.strip() or (custom_prompt or "Zumbido Informativo").strip()
    clean_summary = summary.strip() or clean_head
    style = _CATEGORY_STYLES.get(category, _CATEGORY_STYLES[PostCategory.NOTICIA])

    direct_prompt = (
        "Vibrant expressive 2D comic cartoon editorial illustration (vertical 4:5), "
        f"clearly depicting the scene of: {custom_prompt or clean_head}. {clean_summary[:180]}. "
        f"Top colorful pill banner reading '{style['banner_text']}' and bold outlined golden headline "
        f"in Spanish '{clean_head[:70].upper()}'. Expressive characters and scenery in bottom 60%. "
        "Clean ink linework, warm colorful lighting, no competitor logos."
    )
    if await _try_gemini_direct_image(direct_prompt, settings, output_path):
        return output_path

    if await _try_hf_flux_image(
        f"vibrant 2D cartoon Pixar comic illustration, {custom_prompt or clean_head}, colorful warm lighting, empty top third, no text, no letters",
        settings,
        output_path,
    ):
        bg_b64 = base64.b64encode(output_path.read_bytes()).decode("ascii")
        bg_svg = (
            f'<svg viewBox="0 0 {_IMG_WIDTH} {_IMG_HEIGHT}" xmlns="http://www.w3.org/2000/svg">'
            f'<image href="data:image/jpeg;base64,{bg_b64}" width="{_IMG_WIDTH}" height="{_IMG_HEIGHT}" preserveAspectRatio="xMidYMid slice"/>'
            "</svg>"
        )
        if await _render_comic_card_html(clean_head, category, bg_svg, settings, output_path):
            return output_path

    svg_art = await _generate_comic_scene_svg(
        headline=clean_head,
        summary=clean_summary,
        category=category,
        settings=settings,
        custom_prompt=custom_prompt,
    )
    if await _render_comic_card_html(clean_head, category, svg_art, settings, output_path):
        return output_path

    return _render_pillow_fallback(clean_head, clean_summary, category, settings, output_path)
