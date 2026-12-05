"""Servicio de monitoreo periódico para fuentes RSS y páginas/perfiles de Facebook."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.editorial import prepare_content_for_draft
from bootfpub.extractors.fb_scraper import (
    FacebookAuthRequiredError,
    fetch_facebook_page_posts,
)
from bootfpub.extractors.rss_watcher import fetch_rss_entries
from bootfpub.models import DraftPost, ExtractedContent, Source, SourceType
from bootfpub.publishers.facebook_graph import FacebookPagePublisher, FacebookPublishError
from bootfpub.publishers.web_exporter import WebPortalExporter

logger = logging.getLogger(__name__)

DraftNotifyCallback = Callable[[DraftPost], Awaitable[None]]
AlertNotifyCallback = Callable[[str], Awaitable[None]]


@dataclass(slots=True)
class PollSummary:
    """Resumen de una ronda de revisión de fuentes."""

    checked_sources: int = 0
    new_drafts: list[DraftPost] = field(default_factory=list)
    auto_published: list[DraftPost] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class SourceMonitorService:
    """Orquesta la lectura de fuentes RSS/Facebook y la creación de borradores."""

    def __init__(
        self,
        settings: Settings,
        db: Database,
        publisher: FacebookPagePublisher,
        web_exporter: WebPortalExporter | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.publisher = publisher
        self.web_exporter = web_exporter

    async def fetch_source_items(self, source: Source) -> list[ExtractedContent]:
        """Obtiene publicaciones recientes de una fuente según su tipo."""
        if source.source_type == SourceType.RSS:
            return await fetch_rss_entries(
                feed_url=source.url,
                source_name=source.name,
                limit=self.settings.max_items_per_source,
            )
        if source.source_type == SourceType.FACEBOOK:
            return await fetch_facebook_page_posts(
                page_url=source.url,
                source_name=source.name,
                storage_state_path=self.settings.fb_session_path,
                downloads_dir=self.settings.downloads_path,
                limit=self.settings.max_items_per_source,
                headless=self.settings.fb_headless,
            )
        raise ValueError(f"Tipo de fuente no soportado: {source.source_type}")

    async def poll_all_sources(
        self,
        on_new_draft: DraftNotifyCallback | None = None,
        on_alert: AlertNotifyCallback | None = None,
    ) -> PollSummary:
        """Revisa todas las fuentes activas, evita duplicados y encola nuevos borradores."""
        summary = PollSummary()
        sources = self.db.list_sources(only_enabled=True)

        for source in sources:
            summary.checked_sources += 1
            try:
                items = await self.fetch_source_items(source)
            except FacebookAuthRequiredError as exc:
                msg = f"[{source.name}] {exc}"
                logger.warning(msg)
                summary.errors.append(msg)
                if on_alert:
                    await on_alert(f"⚠️ *Sesión de Facebook requerida*\n{msg}")
                continue
            except Exception as exc:
                msg = f"[{source.name}] Error al revisar fuente: {exc}"
                logger.exception(msg)
                summary.errors.append(msg)
                if on_alert:
                    await on_alert(f"⚠️ {msg}")
                continue
            finally:
                self.db.mark_source_checked(source.id)

            for item in items:
                if self.db.has_external_id(item.external_id):
                    continue

                item = await prepare_content_for_draft(
                    item,
                    self.settings,
                    category_hint=source.default_category,
                    db=self.db,
                )

                draft = self.db.create_draft(
                    content=item,
                    source_id=source.id,
                    include_attribution=source.include_attribution or self.settings.include_source_attribution,
                    category=source.default_category,
                    slogan=self.settings.page_slogan,
                )

                if source.auto_publish:
                    try:
                        fb_id = await self.publisher.publish_draft(draft)
                        updated = self.db.mark_draft_published(draft.id, fb_id)
                        if updated:
                            summary.auto_published.append(updated)
                        if on_alert:
                            prefix = "🧪 [DRY_RUN]" if self.settings.dry_run else "✅"
                            await on_alert(
                                f"{prefix} Publicado automáticamente desde *{source.name}* "
                                f"(Borrador #{draft.id} → FB `{fb_id}`)"
                            )
                    except FacebookPublishError as exc:
                        self.db.mark_draft_failed(draft.id, str(exc))
                        summary.errors.append(f"[{source.name}] Error auto-publicando #{draft.id}: {exc}")
                        if on_new_draft:
                            await on_new_draft(draft)
                else:
                    summary.new_drafts.append(draft)
                    if on_new_draft:
                        await on_new_draft(draft)

        if summary.auto_published and self.web_exporter:
            await self.web_exporter.sync_and_push("chore: auto-publicación hacia portal web")

        return summary
