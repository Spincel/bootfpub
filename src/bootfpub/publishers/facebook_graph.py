"""Publicador oficial para Páginas de Facebook mediante Meta Graph API."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx

from bootfpub.models import DraftPost

logger = logging.getLogger(__name__)

_VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


class FacebookPublishError(RuntimeError):
    """Error devuelto por Meta Graph API o por configuración faltante."""


class FacebookPagePublisher:
    """Publica borradores aprobados en una Página de Facebook usando Graph API."""

    def __init__(
        self,
        page_id: str,
        access_token: str,
        api_version: str = "v22.0",
        dry_run: bool = False,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.page_id = page_id.strip()
        self.access_token = access_token.strip()
        self.api_version = api_version.strip() or "v22.0"
        self.dry_run = dry_run
        self._external_client = client

    @property
    def base_url(self) -> str:
        return f"https://graph.facebook.com/{self.api_version}/{self.page_id}"

    @property
    def video_base_url(self) -> str:
        return f"https://graph-video.facebook.com/{self.api_version}/{self.page_id}"

    async def publish_draft(self, draft: DraftPost) -> str:
        """Publica un borrador (texto, enlace, fotos o video) en la Página de Facebook."""
        if self.dry_run:
            fake_id = f"dryrun_{self.page_id or 'page'}_{draft.id}"
            logger.info("[DRY_RUN] Simulando publicación de borrador #%s -> %s", draft.id, fake_id)
            return fake_id

        if not self.page_id or not self.access_token:
            raise FacebookPublishError(
                "Faltan FB_PAGE_ID o FB_PAGE_ACCESS_TOKEN en el archivo .env."
            )

        existing_files = [Path(p) for p in draft.local_media_paths if Path(p).is_file()]
        video_files = [p for p in existing_files if p.suffix.lower() in _VIDEO_EXTENSIONS]
        image_files = [p for p in existing_files if p.suffix.lower() not in _VIDEO_EXTENSIONS]
        if draft.single_photo_only and len(image_files) > 1:
            image_files = image_files[:1]
        message = self._compose_message(draft)

        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=120.0)
        try:
            if video_files:
                return await self._publish_local_video(
                    client,
                    video_files[0],
                    message,
                    title=draft.title,
                )
            if len(image_files) == 1:
                return await self._publish_single_local_photo(client, image_files[0], message)
            if len(image_files) > 1:
                return await self._publish_multi_local_photos(client, image_files, message)
            if draft.link_url and "facebook.com" not in draft.link_url:
                return await self._publish_link_post(client, message, draft.link_url)
            if draft.image_urls:
                return await self._publish_remote_photo(client, draft.image_urls[0], message)
            return await self._publish_text_post(client, message)
        finally:
            if owns_client:
                await client.aclose()

    @staticmethod
    def _compose_message(draft: DraftPost) -> str:
        text = draft.caption.strip()
        if (
            draft.include_attribution
            and draft.link_url
            and "facebook.com" not in draft.link_url
            and "fb.com" not in draft.link_url
            and draft.link_url not in text
            and draft.local_media_paths
        ):
            return f"{text}\n\n{draft.link_url}".strip()
        return text

    async def _post_graph(
        self,
        client: httpx.AsyncClient,
        endpoint: str,
        data: dict[str, str],
        files: dict[str, tuple[str, bytes, str]] | None = None,
        use_video_host: bool = False,
    ) -> dict:
        payload = {**data, "access_token": self.access_token}
        root = self.video_base_url if use_video_host else self.base_url
        url = f"{root}/{endpoint.lstrip('/')}"
        response = await client.post(url, data=payload, files=files)
        try:
            body = response.json()
        except ValueError:
            body = {"raw_text": response.text}

        if response.is_error or "error" in body:
            raise FacebookPublishError(self._format_graph_error(response, body))

        return body

    @staticmethod
    def _format_graph_error(response: httpx.Response, body: dict | object) -> str:
        err = body.get("error", {}) if isinstance(body, dict) else {}
        msg = err.get("message") or response.text or f"HTTP {response.status_code}"
        code = err.get("code")
        base = f"Meta Graph API error ({code}): {msg}" if code else f"Meta Graph API error: {msg}"
        if code == 190 or "not accessible" in str(msg).lower():
            return (
                f"{base} — La Página de Facebook no está accesible (puede estar restringida, "
                "no publicada o su token expiró). Revisa Meta Business/Calidad de página y renueva FB_PAGE_ACCESS_TOKEN."
            )
        return base

    async def verify_page_access(self) -> tuple[bool, str]:
        """Verifica si FB_PAGE_ID y FB_PAGE_ACCESS_TOKEN tienen acceso activo a la Página."""
        if self.dry_run:
            return True, "Modo DRY_RUN activo (sin conexión real a Meta Graph API)."
        if not self.page_id or not self.access_token:
            return False, "Faltan FB_PAGE_ID o FB_PAGE_ACCESS_TOKEN en .env."

        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=20.0)
        try:
            url = f"https://graph.facebook.com/{self.api_version}/{self.page_id}"
            resp = await client.get(
                url,
                params={"fields": "id,name,is_published", "access_token": self.access_token},
            )
            try:
                body = resp.json()
            except ValueError:
                body = {"raw_text": resp.text}
            if resp.is_error or (isinstance(body, dict) and "error" in body):
                return False, self._format_graph_error(resp, body)
            name = body.get("name") or self.page_id
            published = body.get("is_published")
            pub_text = "Publicada" if published is True else ("No publicada" if published is False else "Accesible")
            return True, f"Página '{name}' ({self.page_id}) conectada correctamente · Estado: {pub_text}."
        except httpx.HTTPError as exc:
            return False, f"Error de red consultando Meta Graph API: {exc}"
        finally:
            if owns_client:
                await client.aclose()

    @staticmethod
    def _extract_hint_id_and_name(target_hint: str) -> tuple[str | None, str]:
        hint = target_hint.strip()
        if not hint:
            return None, ""
        if hint.isdigit():
            return hint, ""
        if hint.startswith(("http://", "https://")):
            parsed = urlparse(hint)
            qs = parse_qs(parsed.query)
            if "id" in qs and qs["id"] and qs["id"][0].strip().isdigit():
                return qs["id"][0].strip(), ""
            parts = [seg for seg in parsed.path.split("/") if seg and seg not in ("people",)]
            for seg in reversed(parts):
                if seg.isdigit():
                    return seg, ""
            return None, (parts[0].replace("-", " ") if parts else "")
        return None, hint

    async def _exchange_long_lived_token(
        self,
        client: httpx.AsyncClient,
        token: str,
        app_id: str,
        app_secret: str,
    ) -> str:
        if not app_id.strip() or not app_secret.strip():
            return token
        try:
            resp = await client.get(
                f"https://graph.facebook.com/{self.api_version}/oauth/access_token",
                params={
                    "grant_type": "fb_exchange_token",
                    "client_id": app_id.strip(),
                    "client_secret": app_secret.strip(),
                    "fb_exchange_token": token,
                },
            )
            if not resp.is_error:
                data = resp.json()
                exchanged = str(data.get("access_token") or "").strip()
                if exchanged:
                    return exchanged
        except Exception as exc:
            logger.debug("No se pudo extender el token FB con oauth/access_token: %s", exc)
        return token

    async def resolve_page_connection(
        self,
        token: str,
        target_hint: str = "",
        *,
        app_id: str = "",
        app_secret: str = "",
    ) -> tuple[str, str, str]:
        """Resuelve (page_id, page_name, page_token) y extiende su duración si hay app_id/app_secret."""
        clean_token = token.strip()
        if not clean_token:
            raise FacebookPublishError("Pega un Token de Acceso válido de Meta Graph API.")

        hint_id, hint_name = self._extract_hint_id_and_name(target_hint)
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=20.0)
        try:
            clean_token = await self._exchange_long_lived_token(client, clean_token, app_id, app_secret)
            # 1) Probar si es User Access Token con lista de páginas en /me/accounts
            acc_resp = await client.get(
                f"https://graph.facebook.com/{self.api_version}/me/accounts",
                params={"fields": "id,name,access_token,link", "access_token": clean_token},
            )
            if not acc_resp.is_error:
                acc_data = acc_resp.json()
                pages = acc_data.get("data", []) if isinstance(acc_data, dict) else []
                if pages:
                    chosen = None
                    if hint_id:
                        chosen = next(
                            (p for p in pages if str(p.get("id")) == hint_id or hint_id in str(p.get("link") or "")),
                            None,
                        )
                    if not chosen and hint_name:
                        lowered = hint_name.lower()
                        chosen = next((p for p in pages if lowered in str(p.get("name") or "").lower()), None)
                    if not chosen and len(pages) == 1:
                        chosen = pages[0]
                    if not chosen:
                        available = ", ".join(f"{p.get('name')} ({p.get('id')})" for p in pages)
                        raise FacebookPublishError(
                            f"El token tiene varias páginas ({available}); indica el ID o nombre exacto."
                        )
                    p_id = str(chosen.get("id") or "").strip()
                    p_name = str(chosen.get("name") or p_id).strip()
                    p_tok = str(chosen.get("access_token") or clean_token).strip()
                    if not p_id:
                        raise FacebookPublishError("Meta no devolvió el ID de la página seleccionada.")
                    return p_id, p_name, p_tok

            # 2) Probar si el token ya es un Page Access Token directo (/me?fields=id,name)
            me_resp = await client.get(
                f"https://graph.facebook.com/{self.api_version}/me",
                params={"fields": "id,name,link", "access_token": clean_token},
            )
            try:
                me_body = me_resp.json()
            except ValueError:
                me_body = {"raw_text": me_resp.text}
            if me_resp.is_error or (isinstance(me_body, dict) and "error" in me_body):
                raise FacebookPublishError(self._format_graph_error(me_resp, me_body))

            p_id = str(me_body.get("id") or "").strip()
            p_name = str(me_body.get("name") or p_id).strip()
            if not p_id:
                raise FacebookPublishError("No se pudo leer el ID de la Página desde /me.")

            # Verificar que el endpoint de la Página responda (si es User token sin pages_show_list fallará aquí)
            page_resp = await client.get(
                f"https://graph.facebook.com/{self.api_version}/{p_id}",
                params={"fields": "id,name,is_published", "access_token": clean_token},
            )
            try:
                page_body = page_resp.json()
            except ValueError:
                page_body = {"raw_text": page_resp.text}
            if page_resp.is_error or (isinstance(page_body, dict) and "error" in page_body):
                raise FacebookPublishError(
                    "El token parece ser de usuario sin acceso a la página o falta seleccionar la Página en Graph API Explorer. "
                    + self._format_graph_error(page_resp, page_body)
                )
            return p_id, str(page_body.get("name") or p_name), clean_token
        finally:
            if owns_client:
                await client.aclose()

    async def delete_post(self, fb_post_id: str) -> None:
        """Elimina una publicación ya creada en la Página de Facebook."""
        clean_id = (fb_post_id or "").strip()
        if not clean_id:
            raise FacebookPublishError("El borrador no tiene un ID de publicación de Facebook.")
        if clean_id.startswith("web_only_"):
            return
        if self.dry_run or clean_id.startswith("dryrun_"):
            logger.info("[DRY_RUN] Simulando eliminación en Facebook de %s", clean_id)
            return
        if not self.access_token:
            raise FacebookPublishError("Falta FB_PAGE_ACCESS_TOKEN en el archivo .env.")

        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(timeout=30.0)
        try:
            url = f"https://graph.facebook.com/{self.api_version}/{clean_id}"
            response = await client.delete(url, params={"access_token": self.access_token})
            try:
                body = response.json()
            except ValueError:
                body = {"raw_text": response.text}
            if response.is_error or (isinstance(body, dict) and "error" in body):
                raise FacebookPublishError(self._format_graph_error(response, body))
        finally:
            if owns_client:
                await client.aclose()

    async def _publish_text_post(self, client: httpx.AsyncClient, message: str) -> str:
        body = await self._post_graph(client, "feed", {"message": message})
        return str(body.get("id", ""))

    async def _publish_link_post(
        self,
        client: httpx.AsyncClient,
        message: str,
        link_url: str,
    ) -> str:
        body = await self._post_graph(
            client,
            "feed",
            {"message": message, "link": link_url},
        )
        return str(body.get("id", ""))

    async def _publish_remote_photo(
        self,
        client: httpx.AsyncClient,
        image_url: str,
        caption: str,
    ) -> str:
        body = await self._post_graph(
            client,
            "photos",
            {"url": image_url, "caption": caption, "published": "true"},
        )
        return str(body.get("post_id") or body.get("id") or "")

    async def _publish_single_local_photo(
        self,
        client: httpx.AsyncClient,
        file_path: Path,
        caption: str,
    ) -> str:
        mime = "image/png" if file_path.suffix.lower() == ".png" else "image/jpeg"
        files = {"source": (file_path.name, file_path.read_bytes(), mime)}
        body = await self._post_graph(
            client,
            "photos",
            {"caption": caption, "published": "true"},
            files=files,
        )
        return str(body.get("post_id") or body.get("id") or "")

    async def _publish_multi_local_photos(
        self,
        client: httpx.AsyncClient,
        file_paths: list[Path],
        message: str,
    ) -> str:
        media_ids: list[dict[str, str]] = []
        for file_path in file_paths[:10]:
            mime = "image/png" if file_path.suffix.lower() == ".png" else "image/jpeg"
            files = {"source": (file_path.name, file_path.read_bytes(), mime)}
            upload = await self._post_graph(
                client,
                "photos",
                {"published": "false"},
                files=files,
            )
            photo_id = upload.get("id")
            if photo_id:
                media_ids.append({"media_fbid": str(photo_id)})

        if not media_ids:
            return await self._publish_text_post(client, message)

        body = await self._post_graph(
            client,
            "feed",
            {
                "message": message,
                "attached_media": json.dumps(media_ids),
            },
        )
        return str(body.get("id", ""))

    async def _publish_local_video(
        self,
        client: httpx.AsyncClient,
        file_path: Path,
        description: str,
        title: str | None = None,
    ) -> str:
        files = {"source": (file_path.name, file_path.read_bytes(), "video/mp4")}
        data = {"description": description}
        if title:
            data["title"] = title[:255]
        body = await self._post_graph(
            client,
            "videos",
            data,
            files=files,
            use_video_host=True,
        )
        return str(body.get("id", ""))
