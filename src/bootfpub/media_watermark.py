"""Marca de agua circular de Zumbido Informativo para imágenes de publicaciones."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

logger = logging.getLogger(__name__)

DEFAULT_LOGO_PATH = Path(__file__).resolve().parent / "assets" / "zumbido_logo.jpg"
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def _build_circular_badge(logo_path: Path, size: int) -> Image.Image:
    """Recorta el emblema en círculo limpio con borde sutil y sombra suave."""
    with Image.open(logo_path) as raw:
        rgba = raw.convert("RGBA")
        w, h = rgba.size
        # Recorte ligero para centrar en el anillo verde del emblema
        side = min(w, h)
        trim = int(side * 0.04)
        left = (w - side) // 2 + trim
        top = (h - side) // 2 + trim
        cropped = rgba.crop((left, top, left + side - 2 * trim, top + side - 2 * trim))
        badge = cropped.resize((size, size), Image.Resampling.LANCZOS)

    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, size - 1, size - 1), fill=242)

    # Sombra suave detrás del emblema circular
    pad = max(4, size // 16)
    canvas = Image.new("RGBA", (size + pad * 2, size + pad * 2), (0, 0, 0, 0))
    shadow_mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(shadow_mask).ellipse((0, 0, size - 1, size - 1), fill=130)
    shadow = Image.new("RGBA", (size, size), (15, 20, 15, 255))
    shadow.putalpha(shadow_mask)
    canvas.paste(shadow, (pad, pad + max(2, pad // 3)), shadow)
    canvas = canvas.filter(ImageFilter.GaussianBlur(radius=max(2, pad // 2)))

    # Borde fino claro alrededor del sello
    border_layer = Image.new("RGBA", (size, size), (247, 244, 236, 230))
    border_mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(border_mask).ellipse((0, 0, size - 1, size - 1), fill=235)
    canvas.paste(border_layer, (pad, pad), border_mask)

    inner_pad = max(2, size // 36)
    inner_size = size - inner_pad * 2
    inner_badge = badge.resize((inner_size, inner_size), Image.Resampling.LANCZOS)
    inner_mask = mask.resize((inner_size, inner_size), Image.Resampling.LANCZOS)
    canvas.paste(inner_badge, (pad + inner_pad, pad + inner_pad), inner_mask)
    return canvas


def stamp_watermark(
    image_path: str | Path,
    logo_path: Path = DEFAULT_LOGO_PATH,
    min_badge_size: int = 0,
) -> Path:
    """Estampa el sello circular del zancudo en la esquina inferior derecha de la imagen."""
    target = Path(image_path)
    if not target.is_file() or target.suffix.lower() not in _IMAGE_EXTENSIONS:
        return target
    if not logo_path.is_file():
        logger.warning("No se encontró el logo de marca de agua en %s", logo_path)
        return target
    if target.name.startswith("zumbido_"):
        return target

    try:
        orig_backup = target.parent / ".originals" / target.name
        if not orig_backup.is_file():
            orig_backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, orig_backup)

        with Image.open(target) as base_raw:
            base = base_raw.convert("RGBA")
            bw, bh = base.size
            if bw < 160 or bh < 160:
                return target

            default_size = max(56, min(150, int(min(bw, bh) * 0.16)))
            max_cover = int(min(bw, bh) * 0.36)
            badge_size = max(default_size, min(max_cover, min_badge_size)) if min_badge_size > 0 else default_size
            badge = _build_circular_badge(logo_path, badge_size)
            margin = max(12, int(min(bw, bh) * 0.03))
            x = max(0, bw - badge.width - margin)
            y = max(0, bh - badge.height - margin)

            base.paste(badge, (x, y), badge)

            if target.suffix.lower() == ".png":
                base.save(target, format="PNG")
            else:
                base.convert("RGB").save(target, format="JPEG", quality=92)
    except Exception as exc:
        logger.warning("No se pudo aplicar marca de agua a %s: %s", target, exc)

    return target


def stamp_watermark_paths(
    paths: list[str],
    enabled: bool = True,
    logo_path: Path = DEFAULT_LOGO_PATH,
) -> list[str]:
    """Aplica marca de agua a todas las imágenes locales de una lista."""
    if not enabled:
        return paths
    return [str(stamp_watermark(p, logo_path=logo_path)) for p in paths]


def crop_image_top(
    image_path: str | Path,
    keep_top_fraction: float = 0.72,
    *,
    watermark_enabled: bool = True,
    logo_path: Path = DEFAULT_LOGO_PATH,
) -> Path:
    """Recorta la franja inferior (logos/banners) desde la copia limpia y re-estampa el sello."""
    target = Path(image_path)
    if not target.is_file() or target.suffix.lower() not in _IMAGE_EXTENSIONS:
        return target

    orig_backup = target.parent / ".originals" / target.name
    source_file = orig_backup if orig_backup.is_file() else target
    fraction = max(0.35, min(0.95, keep_top_fraction))

    with Image.open(source_file) as raw:
        rgb = raw.convert("RGB")
        w, h = rgb.size
        crop_h = max(120, int(h * fraction))
        cropped = rgb.crop((0, 0, w, min(h, crop_h)))
        if target.suffix.lower() == ".png":
            cropped.save(target, format="PNG")
        else:
            cropped.save(target, format="JPEG", quality=92)
        orig_backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, orig_backup)

    if watermark_enabled:
        stamp_watermark(target, logo_path=logo_path)
    return target
