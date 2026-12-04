"""Pruebas unitarias para la capa SQLite (fuentes, borradores y estado de edición)."""

from pathlib import Path

from bootfpub.db import Database
from bootfpub.models import DraftStatus, ExtractedContent, SourceType


def test_sources_crud_and_toggle(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    try:
        src = db.add_source("Medio Local", SourceType.RSS, "https://medio.test/rss.xml")
        assert src.id > 0
        assert src.enabled is True
        assert src.source_type == SourceType.RSS

        assert len(db.list_sources(only_enabled=True)) == 1
        assert db.toggle_source(src.id, False) is True
        assert len(db.list_sources(only_enabled=True)) == 0
        assert db.get_source_by_url("https://medio.test/rss.xml") is not None

        assert db.delete_source(src.id) is True
        assert db.get_source(src.id) is None
    finally:
        db.close()


def test_drafts_lifecycle_and_edit_state(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    try:
        content = ExtractedContent(
            external_id="url:abc123",
            source_name="Diario Sur",
            source_url="https://diario.test/nota-1",
            title="Noticia Importante",
            body="Resumen de la nota periodística.",
            link_url="https://diario.test/nota-1",
            image_urls=["https://diario.test/img.jpg"],
        )
        draft = db.create_draft(content)
        assert draft.status == DraftStatus.PENDING
        assert draft.include_attribution is False
        assert db.has_external_id("url:abc123") is True
        assert "Noticia Importante" in draft.caption
        assert "Vía: Diario Sur" not in draft.caption

        with_ref = db.update_draft_category(draft.id, draft.category, include_attribution=True)
        assert with_ref is not None
        assert with_ref.include_attribution is True
        assert "Vía: Diario Sur" in with_ref.caption

        db.set_editing_draft(user_id=999, draft_id=draft.id)
        assert db.get_editing_draft_id(999) == draft.id
        updated = db.update_draft_caption(draft.id, "Nuevo texto editado")
        assert updated is not None
        assert updated.caption == "Nuevo texto editado"
        db.clear_editing_draft(999)
        assert db.get_editing_draft_id(999) is None

        published = db.mark_draft_published(draft.id, "12345_67890")
        assert published is not None
        assert published.status == DraftStatus.PUBLISHED
        assert published.fb_post_id == "12345_67890"
        assert published.published_at is not None
    finally:
        db.close()
