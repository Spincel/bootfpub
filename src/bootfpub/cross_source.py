"""Comparación semántica con IA entre fuentes para detectar notas repetidas y auto-publicar."""

from __future__ import annotations

import json
import logging
import re
import unicodedata

import httpx

from bootfpub.db import Database
from bootfpub.models import DraftPost, DraftStatus

logger = logging.getLogger(__name__)

_STOPWORDS = {
    "para",
    "como",
    "sobre",
    "entre",
    "desde",
    "hasta",
    "esta",
    "este",
    "esto",
    "estos",
    "estas",
    "donde",
    "cuando",
    "quien",
    "quienes",
    "porque",
    "pero",
    "solo",
    "tras",
    "ante",
    "bajo",
    "hacia",
    "segun",
    "luego",
    "durante",
    "mientras",
    "tambien",
    "admas",
    "ademas",
    "siendo",
    "fueron",
    "habria",
    "habian",
    "tiene",
    "tienen",
    "tener",
    "hacer",
    "hecho",
    "hechos",
    "dijo",
    "informo",
    "senalo",
    "indico",
    "indicaron",
    "reportan",
    "noticia",
    "noticias",
    "nayarit",
    "tepic",
    "mexico",
    "zumbido",
    "informativo",
    "zumbando",
    "autoridades",
    "locales",
    "municipio",
    "ciudad",
    "personas",
    "persona",
    "tarde",
    "noche",
    "manana",
    "junto",
    "parte",
    "traves",
    "canales",
    "oficiales",
    "comparte",
    "mantener",
    "comunidad",
    "informacion",
    "seguimiento",
    "puntual",
}


def _strip_accents(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def tokenize_keywords(text: str) -> set[str]:
    """Extrae palabras clave significativas normalizadas sin stopwords ni sello."""
    clean = _strip_accents(text.lower())
    words = re.findall(r"[a-z0-9]{4,}", clean)
    return {w for w in words if w not in _STOPWORDS}


def _draft_keywords(draft: DraftPost) -> set[str]:
    source_text = f"{draft.title or ''} {draft.raw_body or draft.caption}"
    return tokenize_keywords(source_text)


def _same_source(a: DraftPost, b: DraftPost) -> bool:
    if a.source_id is not None and b.source_id is not None:
        return a.source_id == b.source_id
    return a.source_name.strip().lower() == b.source_name.strip().lower()


def find_candidate_matches(
    target: DraftPost,
    pool: list[DraftPost],
    max_candidates: int = 8,
) -> list[DraftPost]:
    """Pre-filtra notas recientes de otras fuentes con al menos 2 palabras clave en común."""
    target_kw = _draft_keywords(target)
    if len(target_kw) < 2:
        return []

    scored: list[tuple[float, DraftPost]] = []
    for cand in pool:
        if cand.id == target.id or _same_source(target, cand):
            continue
        cand_kw = _draft_keywords(cand)
        if not cand_kw:
            continue
        shared = target_kw & cand_kw
        if len(shared) < 2:
            continue
        union = target_kw | cand_kw
        jaccard = len(shared) / len(union)
        scored.append((len(shared) + jaccard, cand))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [cand for _, cand in scored[:max_candidates]]


async def confirm_same_event_with_gemini(
    target: DraftPost,
    candidates: list[DraftPost],
    *,
    api_key: str,
    model: str,
) -> int | None:
    """Usa Gemini para confirmar si la nota trata exactamente el mismo hecho que algún candidato."""
    if not candidates:
        return None

    if not api_key.strip():
        target_kw = _draft_keywords(target)
        for cand in candidates:
            cand_kw = _draft_keywords(cand)
            shared = target_kw & cand_kw
            union = target_kw | cand_kw
            if len(shared) >= 4 and (len(shared) / max(1, len(union))) >= 0.42:
                return cand.id
        return None

    target_summary = f"{target.title or ''}. {target.raw_body or target.caption}".strip()[:450]
    cand_payload = [
        {
            "id": c.id,
            "source": c.source_name,
            "text": f"{c.title or ''}. {c.raw_body or c.caption}".strip()[:400],
        }
        for c in candidates
    ]
    prompt = (
        "Eres editor periodístico. Compara la NOTA_NUEVA contra las NOTAS_RECIENTES de otros medios.\n"
        "Determina si alguna de NOTAS_RECIENTES trata EXACTAMENTE del mismo acontecimiento específico "
        "(mismo lugar, mismas personas/hecho concreto; NO basta con que sea un tema parecido en otro lugar).\n"
        'Responde únicamente JSON válido: {"matched_id": <int o null>, "reason": "<breve explicación>"}.\n\n'
        f"NOTA_NUEVA (medio: {target.source_name}): {target_summary}\n\n"
        f"NOTAS_RECIENTES:\n{json.dumps(cand_payload, ensure_ascii=False)}"
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": api_key.strip()},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
                },
            )
            resp.raise_for_status()
            raw_json = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw_json)
            matched_id = parsed.get("matched_id")
            if isinstance(matched_id, int) and any(c.id == matched_id for c in candidates):
                return matched_id
    except Exception as exc:
        logger.warning("No se pudo comparar nota #%s con Gemini: %s", target.id, exc)
    return None


async def assign_event_cluster(
    db: Database,
    draft: DraftPost,
    *,
    api_key: str,
    model: str,
) -> tuple[str, list[DraftPost]]:
    """Agrupa un borrador con notas recientes del mismo evento y devuelve el cluster completo."""
    pool = db.list_recent_drafts_for_clustering(hours=36, limit=80)
    candidates = find_candidate_matches(draft, pool)
    matched_id = await confirm_same_event_with_gemini(
        draft,
        candidates,
        api_key=api_key,
        model=model,
    )
    if matched_id is not None:
        matched = db.get_draft(matched_id)
        if matched:
            cluster_id = matched.event_cluster_id or f"evt_{matched.id}"
            if not matched.event_cluster_id:
                db.set_draft_cluster(matched.id, cluster_id)
            db.set_draft_cluster(draft.id, cluster_id)
            return cluster_id, db.list_cluster_drafts(cluster_id)

    cluster_id = draft.event_cluster_id or f"evt_{draft.id}"
    db.set_draft_cluster(draft.id, cluster_id)
    return cluster_id, db.list_cluster_drafts(cluster_id)


def distinct_cluster_sources(cluster_drafts: list[DraftPost]) -> list[str]:
    """Devuelve los nombres únicos de medios/fuentes presentes en un grupo de evento."""
    seen: dict[str, str] = {}
    for d in cluster_drafts:
        key = f"id:{d.source_id}" if d.source_id is not None else f"name:{d.source_name.strip().lower()}"
        if key not in seen:
            seen[key] = d.source_name
    return list(seen.values())


def pick_best_cluster_draft(cluster_drafts: list[DraftPost]) -> DraftPost | None:
    """Elige el mejor borrador pendiente dentro de un grupo (prioriza multimedia y texto)."""
    pending = [d for d in cluster_drafts if d.status == DraftStatus.PENDING]
    if not pending:
        return None

    def _score(d: DraftPost) -> tuple[int, int, int]:
        media_count = len(d.local_media_paths)
        body_len = len((d.raw_body or d.caption).strip())
        return (1 if media_count > 0 else 0, min(media_count, 10), body_len)

    pending.sort(key=_score, reverse=True)
    return pending[0]
