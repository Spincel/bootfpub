"""Pruebas para el exportador al portal web (JSON estructurado, media y git sync)."""

import json
import subprocess
from pathlib import Path

from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.models import ExtractedContent, PostCategory
from bootfpub.publishers.web_exporter import WebPortalExporter


async def test_web_exporter_generates_structured_json_and_commits(tmp_path: Path) -> None:
    repo_dir = tmp_path / "portal-web"
    repo_dir.mkdir()
    subprocess.run(["git", "-C", str(repo_dir), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "Test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "t@test.local"], check=True, capture_output=True)

    img_file = tmp_path / "nota.jpg"
    img_file.write_bytes(b"fake-jpeg")

    settings = Settings(
        _env_file=None,
        gemini_api_key="",
        db_path=str(tmp_path / "boot.db"),
        downloads_dir=str(tmp_path / "downloads"),
        fb_page_id="1511578112037084",
        web_repo_path=str(repo_dir),
        web_site_domain="https://zumbidoinformativo.online",
        web_auto_push=True,
    )
    db = Database(settings.db_file)
    try:
        draft = db.create_draft(
            ExtractedContent(
                external_id="url:p1",
                source_name="Medio",
                title="Inauguran nueva carretera en Nayarit",
                body="Autoridades estatales entregaron la obra.\n\nBeneficiará a miles de familias.",
                local_media_paths=[str(img_file)],
                category=PostCategory.NOTICIA,
            ),
            include_attribution=False,
            slogan=settings.page_slogan,
        )
        db.mark_draft_published(draft.id, "1511578112037084_999")

        exporter = WebPortalExporter(settings, db)
        result = await exporter.sync_and_push("feat: primera nota")
        assert result.exported_count == 1
        assert result.committed is True
        assert result.pushed is False  # sin remoto configurado en tmp_path

        posts_json = json.loads((repo_dir / "data" / "posts.json").read_text(encoding="utf-8"))
        assert len(posts_json["posts"]) == 1
        post = posts_json["posts"][0]
        assert post["title"] == "Inauguran nueva carretera en Nayarit"
        assert post["category"] == "noticia"
        assert len(post["paragraphs"]) >= 2
        assert post["media"][0]["type"] == "image"
        assert (repo_dir / "public" / post["media"][0]["url"].lstrip("/")).is_file()

        # Segunda sincronización sin cambios no debe crear otro commit
        result2 = await exporter.sync_and_push("feat: sin cambios")
        assert result2.committed is False
    finally:
        db.close()
