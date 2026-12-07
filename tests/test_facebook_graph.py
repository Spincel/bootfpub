"""Pruebas para FacebookPagePublisher con DRY_RUN y Meta Graph API simulada."""

from pathlib import Path

import httpx
import pytest
import respx

from bootfpub.models import DraftPost, DraftStatus
from bootfpub.publishers.facebook_graph import FacebookPagePublisher, FacebookPublishError


def _make_draft(**overrides: object) -> DraftPost:
    defaults: dict[str, object] = {
        "id": 1,
        "external_id": "url:1",
        "source_name": "Diario",
        "source_url": "https://diario.test/1",
        "title": "Nota",
        "caption": "Titular de prueba",
        "link_url": "https://diario.test/1",
        "image_urls": [],
        "local_media_paths": [],
        "status": DraftStatus.PENDING,
    }
    defaults.update(overrides)
    return DraftPost(**defaults)  # type: ignore[arg-type]


async def test_dry_run_skips_http_calls() -> None:
    pub = FacebookPagePublisher(page_id="12345", access_token="", dry_run=True)
    post_id = await pub.publish_draft(_make_draft())
    assert post_id == "dryrun_12345_1"


async def test_publish_link_post_success() -> None:
    with respx.mock(assert_all_called=True) as router:
        route = router.post("https://graph.facebook.com/v22.0/999/feed").mock(
            return_value=httpx.Response(200, json={"id": "999_111"})
        )
        async with httpx.AsyncClient() as client:
            pub = FacebookPagePublisher("999", "tok_secret", dry_run=False, client=client)
            post_id = await pub.publish_draft(_make_draft())
            assert post_id == "999_111"
            assert route.called


async def test_publish_multi_local_photos(tmp_path: Path) -> None:
    img1 = tmp_path / "a.jpg"
    img2 = tmp_path / "b.png"
    img1.write_bytes(b"jpeg-bytes")
    img2.write_bytes(b"png-bytes")

    with respx.mock(assert_all_called=True) as router:
        router.post("https://graph.facebook.com/v22.0/999/photos").mock(
            side_effect=[
                httpx.Response(200, json={"id": "photo_1"}),
                httpx.Response(200, json={"id": "photo_2"}),
            ]
        )
        router.post("https://graph.facebook.com/v22.0/999/feed").mock(
            return_value=httpx.Response(200, json={"id": "999_album_1"})
        )
        async with httpx.AsyncClient() as client:
            pub = FacebookPagePublisher("999", "tok_secret", dry_run=False, client=client)
            draft = _make_draft(local_media_paths=[str(img1), str(img2)], link_url=None)
            post_id = await pub.publish_draft(draft)
            assert post_id == "999_album_1"


async def test_publish_raises_graph_error() -> None:
    with respx.mock(assert_all_called=True) as router:
        router.post("https://graph.facebook.com/v22.0/999/feed").mock(
            return_value=httpx.Response(
                400,
                json={"error": {"message": "Invalid OAuth access token", "code": 190}},
            )
        )
        async with httpx.AsyncClient() as client:
            pub = FacebookPagePublisher("999", "bad_token", dry_run=False, client=client)
            with pytest.raises(FacebookPublishError, match="190"):
                await pub.publish_draft(_make_draft())


async def test_publish_local_video_success(tmp_path: Path) -> None:
    video_file = tmp_path / "promo.mp4"
    video_file.write_bytes(b"mp4-bytes")

    with respx.mock(assert_all_called=True) as router:
        route = router.post("https://graph-video.facebook.com/v22.0/999/videos").mock(
            return_value=httpx.Response(200, json={"id": "vid_999_1"})
        )
        async with httpx.AsyncClient() as client:
            pub = FacebookPagePublisher("999", "tok_secret", dry_run=False, client=client)
            draft = _make_draft(local_media_paths=[str(video_file)], link_url=None)
            post_id = await pub.publish_draft(draft)
            assert post_id == "vid_999_1"
            assert route.called


def test_compose_message_never_leaks_facebook_or_unattributed_links() -> None:
    draft = _make_draft(
        caption="Texto de Zumbido Informativo",
        link_url="https://www.facebook.com/OtroMedio/posts/12345",
        local_media_paths=["/tmp/foto.jpg"],
        include_attribution=False,
    )
    msg = FacebookPagePublisher._compose_message(draft)
    assert "facebook.com" not in msg
    assert msg == "Texto de Zumbido Informativo"


async def test_verify_page_access_and_web_only_delete() -> None:
    with respx.mock(assert_all_called=True) as router:
        router.get("https://graph.facebook.com/v22.0/999").mock(
            side_effect=[
                httpx.Response(200, json={"id": "999", "name": "Zumbido", "is_published": True}),
                httpx.Response(
                    400,
                    json={
                        "error": {
                            "message": "This Page access token belongs to a Page that is not accessible.",
                            "code": 190,
                        }
                    },
                ),
            ]
        )
        async with httpx.AsyncClient() as client:
            pub = FacebookPagePublisher("999", "tok_secret", dry_run=False, client=client)
            ok, msg_ok = await pub.verify_page_access()
            assert ok is True
            assert "Zumbido" in msg_ok

            ok_bad, msg_bad = await pub.verify_page_access()
            assert ok_bad is False
            assert "190" in msg_bad
            assert "no está accesible" in msg_bad

            # Eliminar un borrador publicado solo en web no debe llamar a Meta Graph API
            await pub.delete_post("web_only_42")
