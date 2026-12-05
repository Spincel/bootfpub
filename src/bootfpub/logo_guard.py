"""Detección de logos de terceros con Gemini Visión y banco local de logos por hash perceptual."""

from __future__ import annotations

import base64
import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

import httpx
from PIL import Image, ImageFilter

from bootfpub.db import Database
from bootfpub.media_watermark import DEFAULT_LOGO_PATH, stamp_watermark
from bootfpub.models import LogoBankEntry

logger = logging.getLogger(__name__)

_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


@dataclass(slots=True)
class DetectedLogoResult:
    """Resultado de inspección de logo de tercero sobre una imagen."""

    matched_bank: bool
    location: str
    box_1000: list[int]
    action: str
    description: str = ""
    bank_entry_id: int | None = None


def compute_dhash(img: Image.Image, hash_size: int = 8) -> str:
    """Calcula un hash perceptual dHash de 64 bits para comparar regiones de logos."""
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = list(gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata())
    bits = 0
    bit_idx = 0
    for row in range(hash_size):
        row_offset = row * (hash_size + 1)
        for col in range(hash_size):
            if pixels[row_offset + col] > pixels[row_offset + col + 1]:
                bits |= 1 << bit_idx
            bit_idx += 1
    return f"{bits:016x}"


def hamming_distance(hash_a: str, hash_b: str) -> int:
    """Distancia de Hamming entre dos hashes hexadecimales de 64 bits."""
    try:
        return (int(hash_a, 16) ^ int(hash_b, 16)).bit_count()
    except ValueError:
        return 64


def _box_1000_to_pixels(box: list[int], width: int, height: int) -> tuple[int, int, int, int]:
    ymin, xmin, ymax, xmax = box
    y1 = max(0, min(height - 1, int(height * (ymin / 1000.0))))
    x1 = max(0, min(width - 1, int(width * (xmin / 1000.0))))
    y2 = max(y1 + 1, min(height, int(height * (ymax / 1000.0))))
    x2 = max(x1 + 1, min(width, int(width * (xmax / 1000.0))))
    return x1, y1, x2, y2


def _infer_location_and_action(box: list[int]) -> tuple[str, str]:
    ymin, xmin, ymax, xmax = box
    cx = (xmin + xmax) / 2.0
    cy = (ymin + ymax) / 2.0
    bw = xmax - xmin
    if ymin >= 680 and bw >= 550:
        return "bottom_banner", "crop_bottom"
    if cy >= 550 and cx >= 550:
        return "bottom_right", "cover"
    if cy >= 550 and cx < 550:
        return "bottom_left", "blur"
    if cy < 550 and cx >= 550:
        return "top_right", "blur"
    return "top_left", "blur"


def _is_valid_edge_box(box: object) -> list[int] | None:
    if not isinstance(box, list) or len(box) != 4:
        return None
    try:
        ymin, xmin, ymax, xmax = [int(v) for v in box]
    except (TypeError, ValueError):
        return None
    if not (0 <= ymin < ymax <= 1000 and 0 <= xmin < xmax <= 1000):
        return None
    area_ratio = ((ymax - ymin) * (xmax - xmin)) / 1_000_000.0
    if area_ratio < 0.008 or area_ratio > 0.48:
        return None
    # Debe tocar o estar en alguno de los bordes/esquinas (no un objeto suelto al centro)
    near_edge = ymin <= 220 or ymax >= 750 or xmin <= 220 or xmax >= 750
    if not near_edge:
        return None
    return [ymin, xmin, ymax, xmax]


def find_matching_logo_in_bank(
    img: Image.Image,
    bank: list[LogoBankEntry],
    threshold: int = 10,
) -> LogoBankEntry | None:
    """Busca si alguna región de la imagen coincide con un logo ya guardado en el banco."""
    w, h = img.size
    best_entry: LogoBankEntry | None = None
    best_dist = threshold + 1
    for entry in bank:
        if len(entry.box_1000) != 4:
            continue
        x1, y1, x2, y2 = _box_1000_to_pixels(entry.box_1000, w, h)
        if x2 - x1 < 20 or y2 - y1 < 20:
            continue
        crop = img.crop((x1, y1, x2, y2))
        cand_hash = compute_dhash(crop)
        dist = hamming_distance(cand_hash, entry.dhash)
        if dist <= threshold and dist < best_dist:
            best_dist = dist
            best_entry = entry
    return best_entry


async def detect_logo_with_gemini(
    image_path: Path,
    api_key: str,
    model: str,
) -> DetectedLogoResult | None:
    """Usa Gemini Visión para detectar logos o marcas de agua de terceros en bordes/esquinas."""
    if not api_key.strip() or not image_path.is_file():
        return None
    mime = "image/png" if image_path.suffix.lower() == ".png" else "image/jpeg"
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    prompt = (
        "Observa las 4 esquinas y bordes de esta imagen periodística. "
        "Detecta si existe algún logotipo, emblema, marca de agua, sello circular o franja añadida "
        "de un medio de comunicación o página (no cuentes objetos de la escena como vehículos o personas). "
        "Responde SOLO JSON válido: "
        '{"has_overlay": bool, "boxes_1000": [[ymin, xmin, ymax, xmax]], "description": "breve descripción"}'
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": api_key.strip()},
                json={
                    "contents": [
                        {
                            "parts": [
                                {"text": prompt},
                                {"inlineData": {"mimeType": mime, "data": b64}},
                            ]
                        }
                    ],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            raw_json = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw_json)
            if not parsed.get("has_overlay"):
                return None
            boxes = parsed.get("boxes_1000") or []
            for raw_box in boxes:
                valid_box = _is_valid_edge_box(raw_box)
                if valid_box:
                    loc, action = _infer_location_and_action(valid_box)
                    return DetectedLogoResult(
                        matched_bank=False,
                        location=loc,
                        box_1000=valid_box,
                        action=action,
                        description=str(parsed.get("description") or "").strip(),
                    )
    except Exception as exc:
        logger.warning("No se pudo analizar logo en %s con Gemini: %s", image_path.name, exc)
    return None


def apply_logo_cleanup_and_stamp(
    image_path: Path,
    detection: DetectedLogoResult | None,
    *,
    watermark_enabled: bool = True,
    logo_path: Path = DEFAULT_LOGO_PATH,
) -> Path:
    """Aplica recorte/difuminado según la ubicación del logo ajeno y estampa el sello propio."""
    if not image_path.is_file() or image_path.suffix.lower() not in _IMAGE_EXTENSIONS:
        return image_path

    orig_backup = image_path.parent / ".originals" / image_path.name
    if not orig_backup.is_file():
        orig_backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(image_path, orig_backup)

    min_badge_size = 0
    if detection is not None:
        with Image.open(orig_backup) as raw:
            rgb = raw.convert("RGB")
            w, h = rgb.size
            x1, y1, x2, y2 = _box_1000_to_pixels(detection.box_1000, w, h)

            if detection.action == "crop_bottom" and y1 >= int(h * 0.55):
                cropped = rgb.crop((0, 0, w, max(120, y1 - 4)))
                cropped.save(image_path, format="PNG" if image_path.suffix.lower() == ".png" else "JPEG", quality=92)
                shutil.copy2(image_path, orig_backup)
            elif detection.location == "bottom_right":
                # Suavizar bordes del logo detectado y escalar nuestro sello para taparlo limpio
                pad = 6
                bx1 = max(0, x1 - pad)
                by1 = max(0, y1 - pad)
                bx2 = min(w, x2 + pad)
                by2 = min(h, y2 + pad)
                patch = rgb.crop((bx1, by1, bx2, by2)).filter(ImageFilter.GaussianBlur(radius=14))
                rgb.paste(patch, (bx1, by1))
                rgb.save(image_path, format="PNG" if image_path.suffix.lower() == ".png" else "JPEG", quality=92)
                min_badge_size = max(x2 - x1, y2 - y1) + 14
            else:
                # Logo en otra esquina: difuminar suave esa región y estampar sello propio en inferior derecha
                pad = 8
                bx1 = max(0, x1 - pad)
                by1 = max(0, y1 - pad)
                bx2 = min(w, x2 + pad)
                by2 = min(h, y2 + pad)
                patch = rgb.crop((bx1, by1, bx2, by2)).filter(ImageFilter.GaussianBlur(radius=18))
                rgb.paste(patch, (bx1, by1))
                rgb.save(image_path, format="PNG" if image_path.suffix.lower() == ".png" else "JPEG", quality=92)

    if watermark_enabled:
        stamp_watermark(image_path, logo_path=logo_path, min_badge_size=min_badge_size)
    return image_path


async def process_images_with_logo_guard(
    paths: list[str],
    *,
    db: Database | None,
    downloads_dir: Path,
    source_name: str,
    api_key: str,
    model: str,
    watermark_enabled: bool = True,
    logo_path: Path = DEFAULT_LOGO_PATH,
) -> tuple[list[str], list[DetectedLogoResult]]:
    """Compara contra banco local, consulta IA si es nuevo, guarda en banco y limpia/cubre."""
    processed: list[str] = []
    detections: list[DetectedLogoResult] = []
    bank = db.list_logo_bank() if db else []
    bank_dir = downloads_dir / "logo_bank"

    for raw_path in paths:
        target = Path(raw_path)
        if not target.is_file() or target.suffix.lower() not in _IMAGE_EXTENSIONS:
            processed.append(raw_path)
            continue

        orig_backup = target.parent / ".originals" / target.name
        if not orig_backup.is_file():
            orig_backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, orig_backup)

        detection: DetectedLogoResult | None = None
        with Image.open(orig_backup) as clean_img:
            rgb_clean = clean_img.convert("RGB")
            matched = find_matching_logo_in_bank(rgb_clean, bank) if bank else None
            if matched is not None:
                if db:
                    db.increment_logo_hit(matched.id)
                detection = DetectedLogoResult(
                    matched_bank=True,
                    location=matched.location,
                    box_1000=matched.box_1000,
                    action=matched.action,
                    description=matched.description,
                    bank_entry_id=matched.id,
                )

        if detection is None and api_key.strip():
            detection = await detect_logo_with_gemini(orig_backup, api_key=api_key, model=model)
            if detection is not None and db is not None:
                with Image.open(orig_backup) as clean_img:
                    rgb_clean = clean_img.convert("RGB")
                    w, h = rgb_clean.size
                    x1, y1, x2, y2 = _box_1000_to_pixels(detection.box_1000, w, h)
                    crop = rgb_clean.crop((x1, y1, x2, y2))
                    dhash = compute_dhash(crop)
                    bank_dir.mkdir(parents=True, exist_ok=True)
                    bank_img_path = bank_dir / f"logo_{dhash}.png"
                    if not bank_img_path.is_file():
                        crop.save(bank_img_path, format="PNG")
                    entry = db.add_or_hit_logo_bank(
                        source_name=source_name,
                        location=detection.location,
                        box_1000=detection.box_1000,
                        dhash=dhash,
                        image_path=str(bank_img_path),
                        action=detection.action,
                        description=detection.description,
                    )
                    detection.bank_entry_id = entry.id
                    bank = db.list_logo_bank()

        apply_logo_cleanup_and_stamp(
            target,
            detection,
            watermark_enabled=watermark_enabled,
            logo_path=logo_path,
        )
        if detection is not None:
            detections.append(detection)
        processed.append(str(target))

    return processed, detections
