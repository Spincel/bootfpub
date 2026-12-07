"""Servicio de monitoreo periódico para fuentes RSS y páginas/perfiles de Facebook."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from bootfpub.config import Settings
from bootfpub.content_scheduler import (
    compute_spaced_slot_utc,
    format_local_schedule,
    is_in_publish_cooldown,
)
from bootfpub.cross_source import (
    assign_event_cluster,
    distinct_cluster_sources,
    pick_best_cluster_draft,
)
from bootfpub.db import Database
from bootfpub.editorial import prepare_content_for_draft
from bootfpub.extractors.fb_scraper import (
    FacebookAuthRequiredError,
    fetch_facebook_page_posts,
)
from bootfpub.extractors.rss_watcher import fetch_rss_entries
from bootfpub.models import DraftPost, DraftStatus, ExtractedContent, Source, SourceType
from bootfpub.publishers.facebook_graph import FacebookPagePublisher, FacebookPublishError
from bootfpub.publishers.publish_flow import publish_draft_with_fallback
from bootfpub.publishers.web_exporter import WebPortalExporter

logger = logging.getLogger(__name__)

DraftNotifyCallback = Callable[[DraftPost], Awaitable[None]]
AlertNotifyCallback = Callable[[str], Awaitable[None]]
TrendingNotifyCallback = Callable[[DraftPost, list[str]], Awaitable[None]]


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
        on_trending_published: TrendingNotifyCallback | None = None,
    ) -> PollSummary:
        """Revisa todas las fuentes activas, detecta notas repetidas y auto-publica o notifica."""
        summary = PollSummary()
        sources = self.db.list_sources(only_enabled=True)
        pending_candidates: list[DraftPost] = []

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
                    if is_in_publish_cooldown(self.db, self.settings.min_publish_interval_minutes):
                        slot = compute_spaced_slot_utc(self.db, self.settings.min_publish_interval_minutes)
                        scheduled = self.db.schedule_draft(draft.id, slot) or draft
                        if on_alert:
                            await on_alert(
                                f"⏰ Espaciado automático · #{scheduled.id} ({source.name}) → {format_local_schedule(slot)}"
                            )
                        continue
                    outcome = await publish_draft_with_fallback(
                        self.db,
                        self.publisher,
                        draft,
                        web_exporter=self.web_exporter,
                        commit_msg=f"feat: auto-publicar nota #{draft.id}",
                    )
                    if outcome.published_anywhere:
                        summary.auto_published.append(outcome.draft)
                        if on_alert:
                            prefix = "🧪 [DRY_RUN] " if self.settings.dry_run else "🗞 "
                            status_badge = outcome.badge(has_web=self.web_exporter is not None)
                            await on_alert(
                                f"{prefix}#{outcome.draft.id} ({source.name}) · {status_badge}"
                            )
                    else:
                        summary.errors.append(
                            f"[{source.name}] Error auto-publicando #{draft.id}: {outcome.fb_error or outcome.web_error}"
                        )
                        if on_new_draft:
                            await on_new_draft(outcome.draft)
                else:
                    pending_candidates.append(draft)

        # Agrupar notas recientes entre páginas para evitar duplicados y auto-publicar tendencias
        if pending_candidates and self.settings.trending_auto_publish_enabled:
            handled_clusters: set[str] = set()
            for draft in pending_candidates:
                if self.db.get_draft(draft.id).status != DraftStatus.PENDING:  # type: ignore[union-attr]
                    continue
                cluster_id, cluster_drafts = await assign_event_cluster(
                    self.db,
                    draft,
                    api_key=self.settings.gemini_api_key,
                    model=self.settings.gemini_model,
                )
                already_published = any(d.status == DraftStatus.PUBLISHED for d in cluster_drafts)
                if already_published:
                    self.db.mark_draft_discarded(draft.id)
                    continue

                if cluster_id in handled_clusters:
                    continue

                sources_in_cluster = distinct_cluster_sources(cluster_drafts)
                if len(sources_in_cluster) >= max(2, self.settings.trending_min_sources):
                    handled_clusters.add(cluster_id)
                    best = pick_best_cluster_draft(cluster_drafts)
                    if best:
                        if is_in_publish_cooldown(self.db, self.settings.min_publish_interval_minutes):
                            slot = compute_spaced_slot_utc(self.db, self.settings.min_publish_interval_minutes)
                            scheduled = self.db.schedule_draft(best.id, slot) or best
                            self.db.discard_cluster_pending_others(cluster_id, keep_draft_id=best.id)
                            if on_alert:
                                await on_alert(
                                    f"⏰ Tendencia ({len(sources_in_cluster)} medios) espaciada · #{scheduled.id} → {format_local_schedule(slot)}"
                                )
                            continue
                        outcome = await publish_draft_with_fallback(
                            self.db,
                            self.publisher,
                            best,
                            web_exporter=self.web_exporter,
                            commit_msg=f"feat: tendencia #{best.id}",
                        )
                        if outcome.published_anywhere:
                            self.db.discard_cluster_pending_others(cluster_id, keep_draft_id=best.id)
                            summary.auto_published.append(outcome.draft)
                            if on_trending_published:
                                await on_trending_published(outcome.draft, sources_in_cluster)
                            elif on_alert:
                                status_badge = outcome.badge(has_web=self.web_exporter is not None)
                                await on_alert(
                                    f"🔥 Tendencia ({len(sources_in_cluster)} medios) · #{outcome.draft.id} · {status_badge}"
                                )
                            continue
                        summary.errors.append(
                            f"[Tendencia {cluster_id}] Error auto-publicando #{best.id}: {outcome.fb_error or outcome.web_error}"
                        )

            for draft in pending_candidates:
                latest = self.db.get_draft(draft.id)
                if latest and latest.status in (DraftStatus.PENDING, DraftStatus.FAILED):
                    summary.new_drafts.append(latest)
                    if on_new_draft:
                        await on_new_draft(latest)
        else:
            for draft in pending_candidates:
                summary.new_drafts.append(draft)
                if on_new_draft:
                    await on_new_draft(draft)

        return summary
