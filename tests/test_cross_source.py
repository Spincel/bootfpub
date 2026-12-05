"""Pruebas de comparación entre medios con IA, auto-publicación y eliminación desde Telegram."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import respx

from bootfpub.bot.telegram_bot import TelegramController
from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.models import DraftStatus, ExtractedContent, SourceType
from bootfpub.publishers.facebook_graph import FacebookPagePublisher
from bootfpub.scheduler import SourceMonitorService


async def test_cross_source_trending_autopublish_and_telegram_delete(
    tmp_path: Path,
    monkeypatch,
) -> None:
    settings = Settings(
        _env_file=None,
        gemini_api_key="fake-key",
        gemini_model="gemini-3.5-flash-lite",
        telegram_bot_token="123:test",
        telegram_allowed_user_ids=[42],
        telegram_admin_chat_id=42,
        fb_page_id="page1",
        fb_page_access_token="tok",
        dry_run=False,
        trending_auto_publish_enabled=True,
        trending_min_sources=3,
        db_path=str(tmp_path / "cross.db"),
        downloads_dir=str(tmp_path / "downloads"),
        fb_storage_state_path=str(tmp_path / "fb_session.json"),
    )
    db = Database(settings.db_file)
    try:
        s1 = db.add_source("Medio Uno", SourceType.RSS, "https://uno.test/rss")
        s2 = db.add_source("Medio Dos", SourceType.RSS, "https://dos.test/rss")
        s3 = db.add_source("Medio Tres", SourceType.RSS, "https://tres.test/rss")
        s4 = db.add_source("Medio Cuatro", SourceType.RSS, "https://cuatro.test/rss")

        img = tmp_path / "downloads" / "accidente.jpg"
        img.parent.mkdir(parents=True, exist_ok=True)
        from PIL import Image
        Image.new("RGB", (300, 300), (40, 80, 120)).save(img, format="JPEG")

        items_by_source = {
            s1.id: [
                ExtractedContent(
                    external_id="rss:uno-1",
                    source_name="Medio Uno",
                    title="Vuelca tráiler en carretera Tepic-Mazatlán",
                    body="Un tráiler cargado con mango volcó a la altura del kilómetro 18 de la autopista.",
                )
            ],
            s2.id: [
                ExtractedContent(
                    external_id="rss:dos-1",
                    source_name="Medio Dos",
                    title="Accidente de tráiler en la autopista Tepic-Mazatlán",
                    body="Tráiler con mango sufrió volcadura en el kilómetro 18 dejando cierre parcial.",
                    local_media_paths=[str(img)],
                )
            ],
            s3.id: [
                ExtractedContent(
                    external_id="rss:tres-1",
                    source_name="Medio Tres",
                    title="Cierran tramo Tepic-Mazatlán tras volcadura de tráiler",
                    body="Elementos de emergencia atienden la volcadura del tráiler con mango en el km 18.",
                )
            ],
            s4.id: [],
        }

        async def fake_fetch(source):
            return items_by_source[source.id]

        # Simular respuestas de Gemini (reescritura + detección de logo + comparación semántica) y Meta Graph API
        with respx.mock(assert_all_called=False) as router:
            gemini_url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"

            def gemini_responder(request: httpx.Request) -> httpx.Response:
                import json as _json
                import re as _re

                payload = _json.loads(request.content.decode("utf-8"))
                prompt_text = payload["contents"][0]["parts"][0]["text"]
                if "NOTAS_RECIENTES" in prompt_text:
                    m = _re.search(r'"id":\s*(\d+)', prompt_text)
                    matched_id = int(m.group(1)) if m else None
                    return httpx.Response(
                        200,
                        json={"candidates": [{"content": {"parts": [{"text": _json.dumps({"matched_id": matched_id, "reason": "Mismo accidente"})}]}}]},
                    )
                if "boxes_1000" in prompt_text:
                    return httpx.Response(
                        200,
                        json={"candidates": [{"content": {"parts": [{"text": '{"has_overlay": false, "boxes_1000": [], "description": ""}'}]}}]},
                    )
                return httpx.Response(
                    200,
                    json={"candidates": [{"content": {"parts": [{"text": '{"title": "Vuelca tráiler en la autopista Tepic-Mazatlán", "body": "Un tráiler volcó en el kilómetro 18 de la autopista Tepic-Mazatlán."}'}]}}]},
                )

            router.post(gemini_url).mock(side_effect=gemini_responder)
            pub_route = router.post("https://graph.facebook.com/v22.0/page1/photos").mock(
                return_value=httpx.Response(200, json={"post_id": "page1_998877"})
            )
            del_route = router.delete("https://graph.facebook.com/v22.0/page1_998877").mock(
                return_value=httpx.Response(200, json={"success": True})
            )

            publisher = FacebookPagePublisher("page1", "tok", dry_run=False)
            monitor = SourceMonitorService(settings, db, publisher)
            monkeypatch.setattr(monitor, "fetch_source_items", fake_fetch)

            ctrl = TelegramController(settings, db, publisher, monitor)
            sent_bot = SimpleNamespace(
                send_message=AsyncMock(return_value=SimpleNamespace(message_id=501)),
                send_photo=AsyncMock(return_value=SimpleNamespace(message_id=502)),
            )

            trending_calls: list[tuple[int, list[str]]] = []

            async def on_trending(draft, sources):
                trending_calls.append((draft.id, sources))
                await ctrl.send_trending_published_notice(sent_bot, 42, draft, sources)

            summary = await monitor.poll_all_sources(on_trending_published=on_trending)
            assert pub_route.call_count == 1
            assert len(summary.auto_published) == 1
            published_draft = summary.auto_published[0]
            assert published_draft.fb_post_id == "page1_998877"
            assert len(trending_calls) == 1
            assert len(trending_calls[0][1]) == 3
            # Debe haber elegido el borrador con imagen (Medio Dos) y descartado las otras 2 réplicas
            assert published_draft.source_name == "Medio Dos"
            assert db.list_drafts(status=DraftStatus.PENDING) == []

            # Si entra una 4ª fuente del mismo evento, NO debe volver a publicarse ni quedar pendiente
            items_by_source[s4.id] = [
                ExtractedContent(
                    external_id="rss:cuatro-1",
                    source_name="Medio Cuatro",
                    title="Tráiler con mango volcó en km 18 Tepic-Mazatlán",
                    body="Persisten maniobras tras la volcadura del tráiler en la autopista Tepic-Mazatlán.",
                )
            ]
            summary2 = await monitor.poll_all_sources(on_trending_published=on_trending)
            assert pub_route.call_count == 1
            assert summary2.auto_published == []
            assert summary2.new_drafts == []

            # Ahora el editor toca "Eliminar de Facebook y Portal" en Telegram
            unpub_query = SimpleNamespace(
                data=f"unpub:{published_draft.id}",
                answer=AsyncMock(),
                message=SimpleNamespace(photo=[1], edit_message_caption=AsyncMock()),
                edit_message_caption=AsyncMock(),
            )
            await ctrl.handle_callback(
                SimpleNamespace(effective_user=SimpleNamespace(id=42), callback_query=unpub_query),
                SimpleNamespace(bot=sent_bot),
            )
            assert del_route.call_count == 1
            assert db.get_draft(published_draft.id).status == DraftStatus.DISCARDED
    finally:
        db.close()
