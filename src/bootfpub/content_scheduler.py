"""Cola programada anti-spam, rutinas diarias y generación de Consejos Virales / Historias."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.editorial import prepare_content_for_draft
from bootfpub.image_creator import create_editorial_image
from bootfpub.models import DailyRoutine, DraftPost, ExtractedContent, PostCategory
from bootfpub.publishers.facebook_graph import FacebookPagePublisher
from bootfpub.publishers.publish_flow import PublishOutcome, publish_draft_with_fallback
from bootfpub.publishers.web_exporter import WebPortalExporter

logger = logging.getLogger(__name__)

_TIME_RE = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm|hrs?|h)?\s*$", re.IGNORECASE)


def parse_local_time_hhmm(raw: str) -> tuple[int, int] | None:
    """Convierte entradas humanas ('9:00', '18:30', '7:15 pm', '8 pm') a (hora_24, minuto)."""
    match = _TIME_RE.match(raw or "")
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    suffix = (match.group(3) or "").lower()

    if suffix in ("am", "pm"):
        if hour < 1 or hour > 12 or minute > 59:
            return None
        if suffix == "pm" and hour != 12:
            hour += 12
        elif suffix == "am" and hour == 12:
            hour = 0
        return hour, minute

    if hour > 23 or minute > 59:
        return None
    return hour, minute


def compute_next_occurrence_utc(
    hour: int,
    minute: int,
    *,
    now_local: datetime | None = None,
) -> tuple[str, str]:
    """Calcula la próxima ocurrencia UTC (hoy o mañana si la hora ya pasó) y su etiqueta local."""
    ref = now_local or datetime.now().astimezone()
    target_local = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
    day_label = "hoy"
    if target_local <= ref + timedelta(seconds=30):
        target_local += timedelta(days=1)
        day_label = "mañana"
    target_utc = target_local.astimezone(UTC).isoformat(timespec="seconds")
    return target_utc, f"{day_label} {hour:02d}:{minute:02d}"


def format_local_schedule(utc_iso: str | None) -> str:
    """Formatea un timestamp UTC ISO a fecha/hora local legible."""
    if not utc_iso:
        return ""
    try:
        dt = datetime.fromisoformat(utc_iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        local_dt = dt.astimezone()
        return local_dt.strftime("%d/%m %H:%M")
    except ValueError:
        return utc_iso


def _parse_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except ValueError:
        return None


def is_in_publish_cooldown(
    db: Database,
    min_interval_minutes: int,
    *,
    now_utc: datetime | None = None,
) -> bool:
    """Indica si hace menos de `min_interval_minutes` se publicó otra nota."""
    if min_interval_minutes <= 0:
        return False
    now = now_utc or datetime.now(UTC)
    last_pub_iso, _ = db.get_latest_publish_or_scheduled_iso()
    last_pub = _parse_utc(last_pub_iso)
    if not last_pub:
        return False
    return (now - last_pub) < timedelta(minutes=min_interval_minutes)


def compute_spaced_slot_utc(
    db: Database,
    min_interval_minutes: int,
    *,
    min_delay_minutes: int = 0,
    now_utc: datetime | None = None,
) -> str:
    """Devuelve el próximo horario UTC libre separado por `min_interval_minutes`."""
    now = now_utc or datetime.now(UTC)
    gap = max(1, min_interval_minutes)
    anchor = now + timedelta(minutes=max(0, min_delay_minutes))

    last_pub_iso, last_sched_iso = db.get_latest_publish_or_scheduled_iso()
    for raw in (last_pub_iso, last_sched_iso):
        dt = _parse_utc(raw)
        if dt is not None:
            candidate = dt + timedelta(minutes=gap)
            if candidate > anchor:
                anchor = candidate

    return anchor.isoformat(timespec="seconds")


async def generate_creative_content(
    *,
    kind: str,
    topic: str,
    settings: Settings,
    db: Database,
) -> ExtractedContent:
    """Genera un Consejo Viral o Historia breve original con Gemini + imagen editorial."""
    clean_kind = "consejo" if kind == "consejo" else "historia"
    category = PostCategory.CONSEJO if clean_kind == "consejo" else PostCategory.LEYENDA

    recent = db.list_drafts(limit=18)
    avoid_titles = [
        (d.title or d.caption.splitlines()[0] if d.caption else "").strip()[:80]
        for d in recent
        if d.category == category
    ]
    avoid_txt = "; ".join(t for t in avoid_titles if t)[:500] or "ninguno"

    title = ""
    body = ""
    clean_topic = topic.strip()

    if settings.gemini_api_key.strip():
        role_desc = (
            "un CONSEJO VIRAL práctico, útil, directo y altamente compartible (salud cotidiana, finanzas, hogar, seguridad o hábitos)"
            if clean_kind == "consejo"
            else "una HISTORIA O RELATO BREVE cautivador ambientado en Nayarit o México (tradición popular, crónica humana o leyenda)"
        )
        topic_line = f"Tema sugerido: {clean_topic}" if clean_topic else "Elige un tema fresco e interesante para audiencia general en México."
        prompt = (
            "Eres editor creativo de 'Zumbido Informativo'. "
            f"Redacta {role_desc}.\n"
            f"{topic_line}\n"
            f"Evita repetir estos títulos recientes: {avoid_txt}\n\n"
            "Devuelve SOLO JSON válido con esta forma exacta:\n"
            '{"title": "Titular atractivo (máx 12 palabras)", "body": "2 a 3 párrafos breves y claros separados por \\n\\n"}'
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent"
        try:
            async with httpx.AsyncClient(timeout=25.0) as client:
                resp = await client.post(
                    url,
                    headers={"x-goog-api-key": settings.gemini_api_key.strip()},
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.75},
                    },
                )
                resp.raise_for_status()
                raw_json = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                parsed = json.loads(raw_json)
                title = str(parsed.get("title") or "").strip()
                body = str(parsed.get("body") or "").strip()
        except Exception as exc:
            logger.warning("No se pudo generar %s con Gemini: %s", clean_kind, exc)

    if not title or not body:
        if clean_kind == "consejo":
            title = clean_topic or "Regla práctica 50-30-20 para cuidar tu quincena"
            body = (
                "Organizar el ingreso mensual en tres bloques simples ayuda a reducir el estrés financiero sin privarte de lo necesario.\n\n"
                "Destina 50% a gastos esenciales, 30% a bienestar o gustos personales y guarda al menos 20% para ahorro o emergencias."
            )
        else:
            title = clean_topic or "Relatos nocturnos del antiguo camino real en Nayarit"
            body = (
                "Entre los poblados tradicionales aún se recuerdan las crónicas de caminantes que recorrían los senderos antes de la carretera moderna.\n\n"
                "Cada relato conserva nombres, oficios y costumbres que forman parte de la memoria viva de nuestra gente."
            )

    stamp = datetime.now(UTC).isoformat(timespec="microseconds")
    seed_hash = hashlib.sha256(f"{clean_kind}:{title}:{stamp}".encode("utf-8")).hexdigest()[:12]
    out_img = settings.downloads_path / f"ai_{clean_kind}_{seed_hash}.jpg"
    await create_editorial_image(
        headline=title,
        summary=body,
        category=category,
        output_path=out_img,
        settings=settings,
        custom_prompt=clean_topic or title,
    )

    content = ExtractedContent(
        external_id=f"gen:{clean_kind}:{seed_hash}",
        source_name="Zumbido Informativo",
        title=title,
        body=body,
        local_media_paths=[str(out_img)],
        category=category,
    )
    return content


async def materialize_routine_draft(
    db: Database,
    settings: Settings,
    routine: DailyRoutine,
) -> DraftPost:
    """Construye el borrador del día para una rutina diaria (con medios propios o IA)."""
    category = PostCategory.CONSEJO if routine.kind == "consejo" else PostCategory.LEYENDA
    existing_media = [p for p in routine.media_paths if Path(p).is_file()]
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")

    if existing_media:
        content = ExtractedContent(
            external_id=f"routine:{routine.id}:{stamp}",
            source_name="Zumbido Informativo",
            title=routine.topic or None,
            body=routine.caption or routine.topic or "Publicación programada del día.",
            local_media_paths=existing_media,
            category=category,
        )
        content = await prepare_content_for_draft(content, settings, category_hint=category, db=db)
    else:
        content = await generate_creative_content(
            kind=routine.kind,
            topic=routine.topic,
            settings=settings,
            db=db,
        )

    return db.create_draft(
        content=content,
        include_attribution=False,
        category=category,
        slogan=settings.page_slogan,
    )


async def run_scheduled_tick(
    db: Database,
    settings: Settings,
    publisher: FacebookPagePublisher,
    web_exporter: WebPortalExporter | None = None,
) -> list[tuple[DraftPost, PublishOutcome]]:
    """Dispara rutinas diarias cuya hora llegó y publica máximo 1 borrador vencido por tick."""
    now_local = datetime.now().astimezone()
    today_str = now_local.strftime("%Y-%m-%d")
    now_hhmm = now_local.strftime("%H:%M")

    # 1. Encolar rutinas diarias cuya hora local ya se cumplió hoy
    for routine in db.list_daily_routines(only_enabled=True):
        if routine.last_run_date == today_str:
            continue
        if routine.daily_time <= now_hhmm:
            db.mark_routine_ran(routine.id, today_str)
            try:
                created = await materialize_routine_draft(db, settings, routine)
                slot = compute_spaced_slot_utc(db, settings.min_publish_interval_minutes, min_delay_minutes=0)
                db.schedule_draft(created.id, slot)
            except Exception:
                logger.exception("Error materializando rutina diaria #%s", routine.id)

    # 2. Publicar como máximo 1 nota vencida respetando el intervalo anti-spam
    if is_in_publish_cooldown(db, settings.min_publish_interval_minutes):
        return []

    now_utc_iso = datetime.now(UTC).isoformat(timespec="seconds")
    due = db.list_due_scheduled_drafts(now_iso=now_utc_iso, limit=1)
    if not due:
        return []

    draft = due[0]
    outcome = await publish_draft_with_fallback(
        db,
        publisher,
        draft,
        web_exporter=web_exporter,
        commit_msg=f"feat: publicación programada #{draft.id}",
    )
    return [(draft, outcome)]
