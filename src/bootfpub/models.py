"""Modelos de dominio para fuentes, borradores, categorías y filtros."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import StrEnum
import re


class SourceType(StrEnum):
    """Tipo de fuente monitoreada."""

    FACEBOOK = "facebook"
    RSS = "rss"


class PostCategory(StrEnum):
    """Enfoque o categoría editorial de una publicación."""

    AUTO = "auto"
    NOTICIA = "noticia"
    LEYENDA = "leyenda"
    DEPORTES = "deportes"
    SUCESO = "suceso"
    NACIONAL = "nacional"
    CULTURA = "cultura"
    COMUNIDAD = "comunidad"
    CONSEJO = "consejo"


CATEGORY_LABELS: dict[PostCategory, str] = {
    PostCategory.AUTO: "Automático",
    PostCategory.NOTICIA: "📰 Noticia",
    PostCategory.LEYENDA: "📜 Leyenda / Historia",
    PostCategory.DEPORTES: "⚽ Deportes",
    PostCategory.SUCESO: "🚨 Suceso / Seguridad",
    PostCategory.NACIONAL: "🇲🇽 Nacional",
    PostCategory.CULTURA: "🎭 Cultura",
    PostCategory.COMUNIDAD: "📣 La Audiencia Zumba",
    PostCategory.CONSEJO: "💡 Consejo Viral",
}


class DraftStatus(StrEnum):
    """Estado de un borrador en la cola de publicación."""

    PENDING = "pending"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"
    DISCARDED = "discarded"
    FAILED = "failed"


@dataclass(slots=True)
class ExtractedContent:
    """Resultado normalizado de cualquier extractor (web, RSS, Facebook o mensaje)."""

    external_id: str
    source_name: str
    source_url: str | None = None
    title: str | None = None
    body: str = ""
    link_url: str | None = None
    image_urls: list[str] = field(default_factory=list)
    local_media_paths: list[str] = field(default_factory=list)
    category: PostCategory | None = None
    source_published_at: str | None = None

    def build_caption(self, include_attribution: bool = True) -> str:
        """Construye un texto base simple cuando no se aplica plantilla editorial."""
        parts: list[str] = []
        clean_title = (self.title or "").strip()
        clean_body = (self.body or "").strip()

        if clean_title and clean_title.lower() not in clean_body.lower():
            parts.append(clean_title)
        if clean_body:
            parts.append(clean_body)

        if include_attribution and self.source_name:
            attribution = f"Fuente: {self.source_name}"
            if self.source_url and self.source_url != self.link_url:
                attribution = f"{attribution} ({self.source_url})"
            parts.append(attribution)

        return "\n\n".join(parts).strip()


@dataclass(slots=True)
class Source:
    """Fuente configurada para monitoreo periódico."""

    id: int
    name: str
    source_type: SourceType
    url: str
    enabled: bool = True
    auto_publish: bool = False
    include_attribution: bool = False
    default_category: PostCategory = PostCategory.AUTO
    last_checked_at: str | None = None
    created_at: str = ""


@dataclass(slots=True)
class DraftPost:
    """Publicación pendiente, publicada o descartada en la cola."""

    id: int
    external_id: str
    source_name: str
    source_url: str | None
    title: str | None
    caption: str
    link_url: str | None
    image_urls: list[str]
    local_media_paths: list[str]
    status: DraftStatus
    category: PostCategory = PostCategory.NOTICIA
    raw_body: str = ""
    include_attribution: bool = False
    category_uncertain: bool = False
    single_photo_only: bool = False
    source_id: int | None = None
    telegram_chat_id: int | None = None
    telegram_message_id: int | None = None
    fb_post_id: str | None = None
    error_message: str | None = None
    created_at: str = ""
    published_at: str | None = None
    source_published_at: str | None = None
    event_cluster_id: str | None = None
    scheduled_for: str | None = None


@dataclass(slots=True)
class DailyRoutine:
    """Rutina diaria programada de Consejos Virales o Historias."""

    id: int
    kind: str
    daily_time: str
    topic: str = ""
    media_paths: list[str] = field(default_factory=list)
    caption: str = ""
    enabled: bool = True
    last_run_date: str | None = None
    created_at: str = ""


@dataclass(slots=True)
class WordFilterRule:
    """Regla de reemplazo para palabras sensibles en Facebook."""

    id: int
    word: str
    replacement: str
    enabled: bool = True


@dataclass(slots=True)
class LogoBankEntry:
    """Logo de tercero detectado y guardado en el banco para comparación automática."""

    id: int
    source_name: str
    location: str
    box_1000: list[int]
    dhash: str
    image_path: str
    action: str = "cover"
    description: str = ""
    hits: int = 1
    created_at: str = ""


def _parse_any_datetime(raw: str | None) -> datetime | None:
    if not raw or not raw.strip():
        return None
    val = raw.strip()
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(val)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def _format_delta(dt: datetime, now: datetime) -> tuple[str, int]:
    seconds = max(0, int((now - dt).total_seconds()))
    minutes = seconds // 60
    hours = seconds // 3600
    days = seconds // 86400
    if minutes < 2:
        return "hace unos segundos", hours
    if minutes < 60:
        return f"hace {minutes} min", hours
    if hours < 24:
        return f"hace {hours} h", hours
    if days == 1:
        return "hace 1 día", hours
    return f"hace {days} días", hours


def describe_source_age(
    source_published_at: str | None,
    created_at: str = "",
    now: datetime | None = None,
) -> tuple[str, bool]:
    """Devuelve (etiqueta legible de antigüedad, es_antigua >= 48h)."""
    ref_now = now or datetime.now(UTC)
    if source_published_at and source_published_at.strip():
        raw = source_published_at.strip()
        dt = _parse_any_datetime(raw)
        if dt is not None:
            rel, hours = _format_delta(dt, ref_now)
            local_str = dt.astimezone().strftime("%d/%m/%Y %H:%M")
            return f"Origen: {rel} ({local_str})", hours >= 48

        lower = raw.lower()
        is_old = bool(
            re.search(r"\b(\d+\s*(d|sem|mes|año|años|día|días)|sem|mes|año|de\s+202\d)\b", lower)
            or re.search(r"\b([2-9]|[12]\d|3\d)\s*d\b", lower)
        )
        return f"Origen: {raw}", is_old

    dt_created = _parse_any_datetime(created_at)
    if dt_created is not None:
        rel, hours = _format_delta(dt_created, ref_now)
        return f"Capturado {rel} (sin fecha original)", hours >= 48

    return "Sin fecha registrada", False
