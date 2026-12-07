"""Analizador multimodal de videos y transmisiones en vivo con ffmpeg y Gemini."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import httpx

from bootfpub.config import Settings

logger = logging.getLogger(__name__)

_VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
_INLINE_VIDEO_MAX_BYTES = 14 * 1024 * 1024


@dataclass(slots=True)
class VideoAnalysisResult:
    """Resultado de inspeccionar un video/en vivo con IA."""

    facts_summary: str
    headline_hint: str
    frame_path: Path | None = None
    frame_is_usable: bool = False


def is_video_file(path: str | Path) -> bool:
    """Indica si una ruta corresponde a un archivo de video soportado."""
    return Path(path).suffix.lower() in _VIDEO_EXTENSIONS


def _resolve_bin(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    candidate = Path("/usr/bin") / name
    return str(candidate) if candidate.is_file() else None


async def _probe_duration(video_path: Path) -> float:
    ffprobe = _resolve_bin("ffprobe")
    if not ffprobe:
        return 30.0
    proc = await asyncio.create_subprocess_exec(
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(video_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10.0)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 30.0
    try:
        dur = float(stdout.decode("utf-8", errors="ignore").strip())
        return max(4.0, dur)
    except ValueError:
        return 30.0


async def extract_keyframes(
    video_path: Path,
    output_dir: Path,
    prefix: str,
    count: int = 4,
) -> list[Path]:
    """Extrae fotogramas clave espaciados de un video usando ffmpeg."""
    ffmpeg = _resolve_bin("ffmpeg")
    if not ffmpeg or not video_path.is_file():
        return []

    output_dir.mkdir(parents=True, exist_ok=True)
    duration = await _probe_duration(video_path)
    ratios = [0.15, 0.38, 0.62, 0.84][:max(1, count)]
    frames: list[Path] = []

    for idx, ratio in enumerate(ratios):
        ts = max(0.5, min(duration - 0.5, duration * ratio))
        frame_file = output_dir / f"{prefix}_frame_{idx}.jpg"
        proc = await asyncio.create_subprocess_exec(
            ffmpeg,
            "-y",
            "-ss",
            f"{ts:.2f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(frame_file),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(proc.communicate(), timeout=15.0)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            continue
        if frame_file.is_file() and frame_file.stat().st_size > 2048:
            frames.append(frame_file)

    return frames


async def _prepare_compact_video(video_path: Path, work_dir: Path) -> Path | None:
    """Asegura un clip MP4 <= 14 MB (audio e imagen) para análisis multimodal en Gemini."""
    if not video_path.is_file():
        return None
    if video_path.stat().st_size <= _INLINE_VIDEO_MAX_BYTES:
        return video_path

    ffmpeg = _resolve_bin("ffmpeg")
    if not ffmpeg:
        return None

    compact_path = work_dir / f"{video_path.stem}_compact.mp4"
    proc = await asyncio.create_subprocess_exec(
        ffmpeg,
        "-y",
        "-t",
        "90",
        "-i",
        str(video_path),
        "-vf",
        "scale='min(640,iw)':-2",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "31",
        "-c:a",
        "aac",
        "-b:a",
        "48k",
        "-movflags",
        "+faststart",
        str(compact_path),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await asyncio.wait_for(proc.communicate(), timeout=45.0)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        compact_path.unlink(missing_ok=True)
        return None

    if compact_path.is_file() and 0 < compact_path.stat().st_size <= _INLINE_VIDEO_MAX_BYTES:
        return compact_path
    compact_path.unlink(missing_ok=True)
    return None


def _parse_analysis_json(raw_text: str, frame_count: int) -> dict[str, object]:
    match = re.search(r"\{.*\}", raw_text, flags=re.DOTALL)
    if not match:
        return {}
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    idx = data.get("best_frame_index", 0)
    if not isinstance(idx, int) or idx < 0 or idx >= max(1, frame_count):
        data["best_frame_index"] = 0
    return data


async def inspect_video_for_note(
    video_path: Path,
    source_name: str,
    existing_caption: str,
    settings: Settings,
    downloads_dir: Path,
    prefix: str,
) -> VideoAnalysisResult | None:
    """Examina video/en vivo con Gemini para extraer hechos reales y el mejor fotograma."""
    if not video_path.is_file():
        return None

    frames = await extract_keyframes(video_path, downloads_dir, prefix=prefix, count=4)
    fallback_frame = frames[min(1, len(frames) - 1)] if frames else None

    if not settings.gemini_api_key.strip():
        for idx, fr in enumerate(frames):
            if fallback_frame and fr != fallback_frame:
                fr.unlink(missing_ok=True)
        return VideoAnalysisResult(
            facts_summary="",
            headline_hint="",
            frame_path=fallback_frame,
            frame_is_usable=fallback_frame is not None,
        )

    temp_dir = Path(tempfile.mkdtemp(prefix="bootfpub_vid_"))
    try:
        compact_video = await _prepare_compact_video(video_path, temp_dir)
        parts: list[dict[str, object]] = []

        if compact_video is not None:
            parts.append(
                {
                    "inlineData": {
                        "mimeType": "video/mp4",
                        "data": base64.b64encode(compact_video.read_bytes()).decode("ascii"),
                    }
                }
            )
        for idx, fr in enumerate(frames):
            parts.append({"text": f"Fotograma #{idx}:"})
            parts.append(
                {
                    "inlineData": {
                        "mimeType": "image/jpeg",
                        "data": base64.b64encode(fr.read_bytes()).decode("ascii"),
                    }
                }
            )

        prompt = (
            "Eres editor periodístico de Zumbido Informativo (Nayarit, México). "
            f"Examina este video o transmisión en vivo publicada originalmente por '{source_name}'. "
            f"Texto/descripción original disponible: '{existing_caption or '(sin texto)'}'.\n\n"
            "Instrucciones estrictas:\n"
            "1) Escucha lo que dicen quien narra, reporta o entrevista, y observa lo que muestran las imágenes.\n"
            "2) Redacta en 'facts_summary' un resumen factual periodístico en 3ª persona (2 a 4 párrafos claros) "
            "con ÚNICAMENTE hechos observables o dichos en el video y el texto original. PROHIBIDO inventar datos, "
            "nombres o lugares que no aparezcan.\n"
            "3) Propón en 'headline_hint' un titular informativo breve y serio (máximo 14 palabras).\n"
            "4) Evalúa los fotogramas adjuntos (0 a N-1): elige 'best_frame_index' con la escena más clara e informativa "
            "(evita pantallas negras, fotogramas borrosos o primeros planos de un presentador si hay toma real del lugar). "
            "Pon 'frame_is_usable': false SOLO si todos los fotogramas están borrosos, oscuros o son pura pantalla de texto ajena.\n"
            "Devuelve SOLO JSON válido con esta forma:\n"
            '{"facts_summary": "...", "headline_hint": "...", "best_frame_index": 0, "frame_is_usable": true}'
        )
        parts.append({"text": prompt})

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent"
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                url,
                headers={
                    "x-goog-api-key": settings.gemini_api_key.strip(),
                    "Content-Type": "application/json",
                },
                json={
                    "contents": [{"parts": parts}],
                    "generationConfig": {"temperature": 0.2, "maxOutputTokens": 900},
                },
            )
            resp.raise_for_status()
            payload = resp.json()

        raw_text = (
            payload.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
        )
        parsed = _parse_analysis_json(raw_text, len(frames))
        best_idx = int(parsed.get("best_frame_index", 0) or 0)
        usable = bool(parsed.get("frame_is_usable", bool(frames)))
        chosen_frame = frames[best_idx] if frames and 0 <= best_idx < len(frames) else fallback_frame
        if not usable:
            chosen_frame = None

        for fr in frames:
            if fr != chosen_frame:
                fr.unlink(missing_ok=True)

        return VideoAnalysisResult(
            facts_summary=str(parsed.get("facts_summary") or "").strip(),
            headline_hint=str(parsed.get("headline_hint") or "").strip(),
            frame_path=chosen_frame,
            frame_is_usable=usable and chosen_frame is not None,
        )
    except Exception as exc:
        logger.warning("No se pudo analizar el video %s con Gemini: %s", video_path.name, exc)
        for fr in frames:
            if fallback_frame and fr != fallback_frame:
                fr.unlink(missing_ok=True)
        return VideoAnalysisResult(
            facts_summary="",
            headline_hint="",
            frame_path=fallback_frame,
            frame_is_usable=fallback_frame is not None,
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
