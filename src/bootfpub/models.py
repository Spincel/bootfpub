"""Modelos de dominio para fuentes, borradores, categorías y filtros."""

from dataclasses import dataclass, field
from enum import StrEnum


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


CATEGORY_LABELS: dict[PostCategory, str] = {
    PostCategory.AUTO: "Automático",
    PostCategory.NOTICIA: "📰 Noticia",
    PostCategory.LEYENDA: "📜 Leyenda / Historia",
    PostCategory.DEPORTES: "⚽ Deportes",
    PostCategory.SUCESO: "🚨 Suceso / Seguridad",
    PostCategory.NACIONAL: "🇲🇽 Nacional",
    PostCategory.CULTURA: "🎭 Cultura",
    PostCategory.COMUNIDAD: "📣 La Audiencia Zumba",
}


class DraftStatus(StrEnum):
    """Estado de un borrador en la cola de publicación."""

    PENDING = "pending"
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


@dataclass(slots=True)
class WordFilterRule:
    """Regla de reemplazo para palabras sensibles en Facebook."""

    id: int
    word: str
    replacement: str
    enabled: bool = True
