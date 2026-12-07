"""Flujo unificado de publicación en Facebook con respaldo automático en el portal web."""

from __future__ import annotations

from dataclasses import dataclass

from bootfpub.db import Database
from bootfpub.models import DraftPost
from bootfpub.publishers.facebook_graph import FacebookPagePublisher, FacebookPublishError
from bootfpub.publishers.web_exporter import WebPortalExporter


@dataclass(slots=True)
class PublishOutcome:
    """Resultado consolidado por canal al intentar publicar un borrador."""

    draft: DraftPost
    fb_ok: bool
    web_ok: bool
    fb_post_id: str | None = None
    fb_error: str | None = None
    web_error: str | None = None

    @property
    def published_anywhere(self) -> bool:
        return self.fb_ok or self.web_ok

    def badge(self, has_web: bool = True) -> str:
        fb_icon = "✅" if self.fb_ok else "❌"
        if not has_web:
            return f"FB {fb_icon}"
        web_icon = "✅" if self.web_ok else "❌"
        return f"FB {fb_icon} · Portal {web_icon}"


def _sync_succeeded(message: str, pushed: bool) -> bool:
    if pushed:
        return True
    lower = message.lower()
    return not any(word in lower for word in ("error", "falló", "no se pudo", "no existe", "falta"))


async def publish_draft_with_fallback(
    db: Database,
    publisher: FacebookPagePublisher,
    draft: DraftPost,
    web_exporter: WebPortalExporter | None = None,
    commit_msg: str | None = None,
) -> PublishOutcome:
    """Intenta publicar en Facebook y respalda automáticamente en el portal web si FB falla."""
    fb_ok = False
    fb_post_id: str | None = None
    fb_error: str | None = None

    try:
        fb_post_id = await publisher.publish_draft(draft)
        fb_ok = True
        updated = db.mark_draft_published(draft.id, fb_post_id) or draft
    except FacebookPublishError as exc:
        fb_error = str(exc)
        if not web_exporter:
            failed = db.mark_draft_failed(draft.id, fb_error) or draft
            return PublishOutcome(
                draft=failed,
                fb_ok=False,
                web_ok=False,
                fb_error=fb_error,
            )
        fb_post_id = f"web_only_{draft.id}"
        updated = db.mark_draft_published(draft.id, fb_post_id) or draft

    if not web_exporter:
        return PublishOutcome(
            draft=updated,
            fb_ok=fb_ok,
            web_ok=False,
            fb_post_id=fb_post_id,
            fb_error=fb_error,
        )

    sync_res = await web_exporter.sync_and_push(commit_msg or f"feat: publicar nota #{draft.id}")
    web_ok = _sync_succeeded(sync_res.message, sync_res.pushed)
    web_error = None if web_ok else sync_res.message

    if not fb_ok and not web_ok:
        combined_err = f"FB: {fb_error} | Portal: {web_error}"
        failed = db.mark_draft_failed(draft.id, combined_err) or updated
        return PublishOutcome(
            draft=failed,
            fb_ok=False,
            web_ok=False,
            fb_error=fb_error,
            web_error=web_error,
        )

    return PublishOutcome(
        draft=db.get_draft(draft.id) or updated,
        fb_ok=fb_ok,
        web_ok=web_ok,
        fb_post_id=fb_post_id,
        fb_error=fb_error,
        web_error=web_error,
    )
