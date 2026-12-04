"""Generador de código QR con el emblema de Zumbido Informativo para buzón ciudadano."""

from __future__ import annotations

from pathlib import Path

import qrcode
from PIL import Image, ImageDraw, ImageFont

from bootfpub.media_watermark import DEFAULT_LOGO_PATH

_BOLD_FONT_CANDIDATES = (
    "/usr/share/fonts/liberation-sans-fonts/LiberationSans-Bold.ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
)
_REGULAR_FONT_CANDIDATES = (
    "/usr/share/fonts/liberation-sans-fonts/LiberationSans-Regular.ttf",
    "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",
)


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _BOLD_FONT_CANDIDATES if bold else _REGULAR_FONT_CANDIDATES
    for candidate in candidates:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size=size)
    return ImageFont.load_default(size=size)


def generate_branded_qr(
    target_url: str,
    output_path: str | Path,
    logo_path: Path = DEFAULT_LOGO_PATH,
    title_text: str = "ZUMBIDO INFORMATIVO",
    subtitle_text: str = "Escanea para enviar tu nota, foto o denuncia",
) -> Path:
    """Genera una tarjeta PNG con QR de alta redundancia y el logo del zancudo al centro."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_H,
        box_size=14,
        border=3,
    )
    qr.add_data(target_url)
    qr.make(fit=True)

    qr_img = qr.make_image(fill_color="#183d26", back_color="#ffffff").convert("RGBA")
    qw, qh = qr_img.size

    if logo_path.is_file():
        badge_size = int(qw * 0.24)
        with Image.open(logo_path) as raw_logo:
            rgba = raw_logo.convert("RGBA")
            lw, lh = rgba.size
            side = min(lw, lh)
            trim = int(side * 0.04)
            cropped = rgba.crop((
                (lw - side) // 2 + trim,
                (lh - side) // 2 + trim,
                (lw + side) // 2 - trim,
                (lh + side) // 2 - trim,
            ))
            badge = cropped.resize((badge_size, badge_size), Image.Resampling.LANCZOS)

        # Fondo blanco circular detrás del logo para que el QR sea fácil de leer
        bg_pad = 10
        bg_size = badge_size + bg_pad * 2
        bg = Image.new("RGBA", (bg_size, bg_size), (255, 255, 255, 255))
        bg_mask = Image.new("L", (bg_size, bg_size), 0)
        ImageDraw.Draw(bg_mask).ellipse((0, 0, bg_size - 1, bg_size - 1), fill=255)
        qr_img.paste(bg, ((qw - bg_size) // 2, (qh - bg_size) // 2), bg_mask)

        badge_mask = Image.new("L", (badge_size, badge_size), 0)
        ImageDraw.Draw(badge_mask).ellipse((0, 0, badge_size - 1, badge_size - 1), fill=255)
        qr_img.paste(badge, ((qw - badge_size) // 2, (qh - badge_size) // 2), badge_mask)

    # Tarjeta limpia con marco crema y pie explicativo
    card_w = qw + 80
    card_h = qh + 150
    card = Image.new("RGB", (card_w, card_h), "#f7f4ec")
    draw = ImageDraw.Draw(card)
    draw.rounded_rectangle(
        (12, 12, card_w - 13, card_h - 13),
        radius=24,
        outline="#1f4f32",
        width=4,
        fill="#ffffff",
    )
    card.paste(qr_img.convert("RGB"), (40, 62))

    font_title = _load_font(24, bold=True)
    font_sub = _load_font(16)
    draw.text((card_w // 2, 36), title_text, fill="#1f4f32", font=font_title, anchor="mm")
    draw.text((card_w // 2, qh + 95), subtitle_text, fill="#1f241f", font=font_sub, anchor="mm")
    draw.text((card_w // 2, qh + 120), "Revisión editorial antes de publicar", fill="#566058", font=font_sub, anchor="mm")

    card.save(out, format="PNG")
    return out
