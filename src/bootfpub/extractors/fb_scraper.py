"""Extractor de publicaciones públicas de Facebook con Playwright y sesión autorizada.

IMPORTANTE: Este módulo no evade muros de inicio de sesión, checkpoints ni CAPTCHAs.
Si Facebook solicita autenticación o verificación, se detiene e informa al administrador
para que inicie sesión manualmente mediante `bootfpub login-fb`.
"""

from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from playwright.async_api import Page, async_playwright

from bootfpub.extractors.web_article import canonicalize_url, make_external_id
from bootfpub.models import ExtractedContent

logger = logging.getLogger(__name__)

_POST_URL_HINTS = ("/posts/", "/permalink/", "story_fbid=", "/videos/", "/reel/", "/photo")


class FacebookAuthRequiredError(RuntimeError):
    """Se lanza cuando Facebook exige inicio de sesión, checkpoint o verificación humana."""


def _detect_challenge_or_login(url: str, page_text: str) -> str | None:
    lower_url = url.lower()
    lower_text = page_text.lower()
    if "/login" in lower_url or "login_attempt" in lower_url:
        return "Facebook redirigió a inicio de sesión."
    if "/checkpoint" in lower_url:
        return "Facebook mostró un checkpoint de seguridad en la cuenta."
    if any(
        marker in lower_text
        for marker in (
            "captcha",
            "security check",
            "confirm you're human",
            "confirma que eres humano",
            "inicia sesión para continuar",
        )
    ):
        return "Facebook requiere verificación manual o inicio de sesión."
    return None


async def _download_images(
    image_urls: list[str],
    downloads_dir: Path,
    prefix: str,
) -> list[str]:
    """Descarga imágenes de CDN de Facebook localmente para subirlas de forma fiable."""
    if not image_urls:
        return []
    downloads_dir.mkdir(parents=True, exist_ok=True)
    local_paths: list[str] = []
    async with httpx.AsyncClient(follow_redirects=True, timeout=20.0) as client:
        for idx, img_url in enumerate(image_urls[:4]):
            try:
                resp = await client.get(img_url)
                resp.raise_for_status()
                content_type = resp.headers.get("content-type", "")
                ext = ".png" if "png" in content_type else ".jpg"
                digest = hashlib.sha256(img_url.encode("utf-8")).hexdigest()[:12]
                file_path = downloads_dir / f"{prefix}_{idx}_{digest}{ext}"
                file_path.write_bytes(resp.content)
                local_paths.append(str(file_path))
            except httpx.HTTPError as exc:
                logger.warning("No se pudo descargar imagen de Facebook (%s): %s", img_url, exc)
    return local_paths


async def _extract_visible_feed_posts(
    page: Page,
    source_name: str,
    page_url: str,
    downloads_dir: Path,
) -> list[ExtractedContent]:
    """Extrae publicaciones reales visibles ([aria-posinset] o [role='article'] no comentario)."""
    raw_items = await page.evaluate(
        """() => {
            const isCommentNode = (node, rootPost) => {
                if (!node) return false;
                const art = node.closest('[role="article"]');
                if (!art) return false;
                // Si el propio contenedor raíz es un [role="article"] (fallback), no es comentario salvo que tenga señal de comentario
                if (rootPost && art === rootPost) {
                    const label = (art.getAttribute('aria-label') || '').toLowerCase();
                    if (label.includes('comentario') || label.includes('comment')) return true;
                    return false;
                }
                // Si estamos dentro de un [aria-posinset], cualquier [role="article"] interno es un comentario
                if (rootPost && rootPost.hasAttribute('aria-posinset')) {
                    return true;
                }
                const label = (art.getAttribute('aria-label') || '').toLowerCase();
                if (label.includes('comentario') || label.includes('comment')) return true;
                for (const a of art.querySelectorAll('a[href]')) {
                    if ((a.href || '').includes('comment_id=')) return true;
                }
                return false;
            };

            let containers = [...document.querySelectorAll('[aria-posinset]')];
            if (!containers.length) {
                containers = [...document.querySelectorAll('[role="article"]')].filter((art) => {
                    if (art.parentElement && art.parentElement.closest('[role="article"]')) return false;
                    const label = (art.getAttribute('aria-label') || '').toLowerCase();
                    if (label.includes('comentario') || label.includes('comment')) return false;
                    return true;
                });
            }

            const dateRe = /^(\\d+\\s*(min|m|h|hr|hrs|d|sem|mes|año|años|día|días)|ayer|.*de\\s+(enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre|january|february|march|april|may|june|july|august|september|october|november|december).*)/i;
            const results = [];

            for (const el of containers) {
                // Expandir "Ver más" del post (nunca de comentarios)
                for (const btn of el.querySelectorAll('[role="button"]')) {
                    if (isCommentNode(btn, el)) continue;
                    const label = (btn.innerText || '').trim().toLowerCase();
                    if (label.length <= 24 && (label === 'ver más' || label === 'see more' || label.endsWith('ver más'))) {
                        try { btn.click(); } catch (_) {}
                    }
                }

                const primaryMsgs = [...el.querySelectorAll('[data-ad-preview="message"], [data-ad-comet-preview="message"]')]
                    .filter((n) => !isCommentNode(n, el));
                const fallbackMsgs = primaryMsgs.length
                    ? primaryMsgs
                    : [...el.querySelectorAll('div[dir="auto"]')].filter((n) => !isCommentNode(n, el));

                const textChunks = [];
                const seenText = new Set();
                for (const node of fallbackMsgs) {
                    const txt = (node.innerText || '').trim();
                    const lower = txt.toLowerCase();
                    if (
                        lower.includes('mostrarme tu apoyo al enviarme estrellas') ||
                        lower.includes('send stars') ||
                        lower.includes('estrellas me ayudan a tener tu apoyo')
                    ) {
                        continue;
                    }
                    if (txt.length >= 20 && !seenText.has(txt)) {
                        seenText.add(txt);
                        textChunks.push(txt);
                    }
                }

                let postLink = null;
                let fallbackPhotoLink = null;
                let externalLink = null;
                let publishedText = null;
                for (const a of el.querySelectorAll('a[href], a[aria-label], abbr[aria-label]')) {
                    if (isCommentNode(a, el)) continue;
                    const aria = (a.getAttribute('aria-label') || a.innerText || '').replace(/\\s+/g, ' ').trim();
                    if (!publishedText && aria && aria.length <= 60 && dateRe.test(aria)) {
                        publishedText = aria;
                    }
                    const href = a.href || '';
                    if (/\\/posts\\/|\\/permalink\\/|story_fbid=|\\/videos\\/|\\/reel\\//.test(href)) {
                        if (!postLink) postLink = href;
                    } else if (/\\/photo/.test(href)) {
                        if (!fallbackPhotoLink) fallbackPhotoLink = href;
                    } else if (
                        !externalLink &&
                        href.startsWith('http') &&
                        !href.includes('facebook.com') &&
                        !href.includes('fb.com')
                    ) {
                        externalLink = href;
                    }
                }
                const bestPostLink = postLink || fallbackPhotoLink;

                const images = [];
                for (const img of el.querySelectorAll('img[src]')) {
                    if (isCommentNode(img, el)) continue;
                    const src = img.src || '';
                    const width = img.naturalWidth || img.width || 0;
                    const height = img.naturalHeight || img.height || 0;
                    if (
                        src.startsWith('http') &&
                        (src.includes('scontent') || src.includes('fbcdn')) &&
                        width >= 180 &&
                        height >= 120 &&
                        !images.includes(src)
                    ) {
                        images.push(src);
                    }
                }

                const body = textChunks.join('\\n\\n').trim();
                if (!body && !images.length && !externalLink) continue;
                results.push({
                    body,
                    postLink: bestPostLink,
                    externalLink,
                    images: images.slice(0, 10),
                    publishedText,
                });
            }
            return results;
        }"""
    )

    items: list[ExtractedContent] = []
    for data in raw_items:
        body = str(data.get("body") or "").strip()
        post_link = data.get("postLink")
        external_link = data.get("externalLink")
        image_urls = list(data.get("images") or [])
        if not body and not image_urls and not external_link:
            continue

        canonical_post_link = canonicalize_url(post_link) if post_link else None
        unique_seed = canonical_post_link or f"{page_url}::{body[:160]}"
        external_id = make_external_id("fb", unique_seed)
        short_hash = external_id.split(":", 1)[1][:10]
        local_media = await _download_images(image_urls, downloads_dir, prefix=f"fb_{short_hash}")
        clean_external_link = _unwrap_fb_redirect(external_link) if external_link else None

        items.append(
            ExtractedContent(
                external_id=external_id,
                source_name=source_name,
                source_url=canonical_post_link or page_url,
                title=None,
                body=body,
                link_url=clean_external_link or canonical_post_link,
                image_urls=image_urls,
                local_media_paths=local_media,
                source_published_at=(str(data.get("publishedText") or "").strip() or None),
            )
        )
    return items


def _unwrap_fb_redirect(url: str) -> str:
    """Extrae el destino real cuando Facebook envuelve enlaces en l.facebook.com/l.php?u=..."""
    parsed = urlparse(url)
    if parsed.netloc.endswith("facebook.com") and parsed.path == "/l.php":
        match = re.search(r"(?:^|&)u=([^&]+)", parsed.query)
        if match:
            from urllib.parse import unquote

            return canonicalize_url(unquote(match.group(1)))
    return canonicalize_url(url)


async def fetch_facebook_page_posts(
    page_url: str,
    source_name: str,
    storage_state_path: Path | None,
    downloads_dir: Path,
    limit: int = 5,
    headless: bool = True,
) -> list[ExtractedContent]:
    """Lee publicaciones recientes de un perfil o página pública de Facebook usando Playwright."""
    storage_arg = str(storage_state_path) if storage_state_path and storage_state_path.exists() else None

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        context = await browser.new_context(
            storage_state=storage_arg,
            locale="es-MX",
            viewport={"width": 1280, "height": 900},
        )
        page = await context.new_page()
        try:
            await page.goto(page_url, wait_until="domcontentloaded", timeout=35000)
            await page.wait_for_timeout(3500)

            body_text = await page.inner_text("body")
            challenge = _detect_challenge_or_login(page.url, body_text[:2000])
            if challenge:
                raise FacebookAuthRequiredError(
                    f"{challenge} Ejecuta `uv run bootfpub login-fb` para renovar tu sesión manualmente."
                )

            items: list[ExtractedContent] = []
            seen_ids: set[str] = set()

            # Capturar antes y durante el scroll para no perder los primeros posts por virtualización
            for step in range(3):
                visible = await _extract_visible_feed_posts(
                    page=page,
                    source_name=source_name,
                    page_url=page_url,
                    downloads_dir=downloads_dir,
                )
                for extracted in visible:
                    if extracted.external_id not in seen_ids:
                        seen_ids.add(extracted.external_id)
                        items.append(extracted)
                        if len(items) >= limit:
                            return items
                if step < 2:
                    await page.mouse.wheel(0, 950)
                    await page.wait_for_timeout(1600)

            return items
        finally:
            await context.close()
            await browser.close()


async def _extract_single_post_from_container(
    page: Page,
    final_url: str,
    doc_title: str,
    downloads_dir: Path,
) -> ExtractedContent | None:
    """Extrae el post principal de una página de permalink/share ignorando comentarios."""
    data = await page.evaluate(
        """({ finalUrl, docTitle }) => {
            const isCommentArticle = (el) => {
                const art = el.closest('[role="article"]');
                if (!art) return false;
                const label = (art.getAttribute('aria-label') || '').toLowerCase();
                if (label.includes('comentario') || label.includes('comment')) return true;
                for (const a of art.querySelectorAll('a[href]')) {
                    if ((a.href || '').includes('comment_id=')) return true;
                }
                return false;
            };

            const cleanTitle = docTitle
                .replace(/^\\(\\d+\\+?\\)\\s*/, '')
                .replace(/\\s*[|\\-]\\s*Facebook.*$/i, '')
                .split(' - ')[0]
                .replace(/\\.\\.\\.$/, '')
                .trim()
                .toLowerCase();

            // Elegir contenedor raíz: dialog que tenga mensaje o imagen del post, si no main
            const dialogs = [...document.querySelectorAll('[role="dialog"]')];
            let root = dialogs.find((d) =>
                d.querySelector('[data-ad-preview="message"], [data-ad-comet-preview="message"]')
            ) || dialogs.find((d) => {
                const txt = (d.innerText || '').toLowerCase();
                return cleanTitle.length >= 10 && txt.includes(cleanTitle.slice(0, 20));
            }) || document.querySelector('[role="main"]') || document.body;

            // Expandir "Ver más" fuera de comentarios
            for (const btn of root.querySelectorAll('[role="button"]')) {
                if (isCommentArticle(btn)) continue;
                const label = (btn.innerText || '').trim().toLowerCase();
                if (label.length <= 24 && (label === 'ver más' || label === 'see more' || label.endsWith('ver más'))) {
                    try { btn.click(); } catch (_) {}
                }
            }

            const msgNodes = [...root.querySelectorAll('[data-ad-preview="message"], [data-ad-comet-preview="message"]')]
                .filter((n) => !isCommentArticle(n));

            const textChunks = [];
            const seen = new Set();
            for (const node of msgNodes) {
                const txt = (node.innerText || '').trim();
                const lower = txt.toLowerCase();
                if (
                    lower.includes('mostrarme tu apoyo al enviarme estrellas') ||
                    lower.includes('send stars') ||
                    lower.includes('estrellas me ayudan a tener tu apoyo')
                ) {
                    continue;
                }
                if (txt.length >= 10 && !seen.has(txt)) {
                    seen.add(txt);
                    textChunks.push(txt);
                }
            }

            // Si no había data-ad-preview, buscar texto largo fuera de comentarios
            if (!textChunks.length) {
                for (const node of root.querySelectorAll('div[dir="auto"]')) {
                    if (isCommentArticle(node)) continue;
                    const txt = (node.innerText || '').trim();
                    if (txt.length >= 30 && !seen.has(txt)) {
                        seen.add(txt);
                        textChunks.push(txt);
                    }
                }
            }

            const images = [];
            for (const img of root.querySelectorAll('img[src]')) {
                if (isCommentArticle(img)) continue;
                const src = img.src || '';
                const width = img.naturalWidth || img.width || 0;
                const height = img.naturalHeight || img.height || 0;
                if (
                    src.startsWith('http') &&
                    (src.includes('scontent') || src.includes('fbcdn')) &&
                    width >= 250 &&
                    height >= 200 &&
                    !images.includes(src)
                ) {
                    images.push(src);
                }
            }

            let externalLink = null;
            let publishedText = null;
            const dateRe = /^(\\d+\\s*(min|m|h|hr|hrs|d|sem|mes|año|años|día|días)|ayer|.*de\\s+(enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre|january|february|march|april|may|june|july|august|september|october|november|december).*)/i;
            for (const a of root.querySelectorAll('a[href]')) {
                if (isCommentArticle(a)) continue;
                const href = a.href || '';
                if (!publishedText && /\\/posts\\/|\\/permalink\\/|story_fbid=|\\/videos\\/|\\/reel\\/|\\/photo/.test(href)) {
                    const cand = (a.getAttribute('aria-label') || a.innerText || '').replace(/\\s+/g, ' ').trim();
                    if (cand && cand.length <= 60 && dateRe.test(cand)) {
                        publishedText = cand;
                    }
                }
                if (!externalLink && href.startsWith('http') && !href.includes('facebook.com') && !href.includes('fb.com')) {
                    externalLink = href;
                }
            }

            if (!textChunks.length && !images.length && !externalLink) {
                return null;
            }

            const bodyText = textChunks.join('\\n\\n').trim();
            // Intentar detectar autor/página real desde el encabezado del post antes de usar docTitle
            let pageName = 'Facebook';
            for (const headerEl of root.querySelectorAll('h2, h3, [data-ad-rendering-role="profile_name"]')) {
                if (isCommentArticle(headerEl)) continue;
                const cand = (headerEl.innerText || '').split('\\n')[0].trim();
                if (cand && cand.length >= 3 && cand.length <= 70 && !cand.includes('...')) {
                    pageName = cand;
                    break;
                }
            }
            if (pageName === 'Facebook') {
                const titleParts = docTitle.replace(/\\s*[|\\-]\\s*Facebook.*$/i, '').split(' - ');
                if (titleParts.length >= 2) {
                    const cand = titleParts[titleParts.length - 1].trim();
                    if (
                        cand &&
                        cand.length <= 60 &&
                        !cand.endsWith('...') &&
                        !bodyText.toLowerCase().startsWith(cand.slice(0, 15).toLowerCase())
                    ) {
                        pageName = cand;
                    }
                }
            }

            return {
                body: bodyText,
                externalLink,
                images: images.slice(0, 10),
                pageName,
                publishedText,
            };
        }""",
        {"finalUrl": final_url, "docTitle": doc_title},
    )
    if not data:
        return None

    body = str(data.get("body") or "").strip()
    image_urls = list(data.get("images") or [])
    external_link = data.get("externalLink")
    external_id = make_external_id("fb", final_url)
    short_hash = external_id.split(":", 1)[1][:10]
    local_media = await _download_images(image_urls, downloads_dir, prefix=f"fb_{short_hash}")
    clean_external = _unwrap_fb_redirect(external_link) if external_link else None

    return ExtractedContent(
        external_id=external_id,
        source_name=str(data.get("pageName") or "Facebook"),
        source_url=final_url,
        title=None,
        body=body,
        link_url=clean_external or final_url,
        image_urls=image_urls,
        local_media_paths=local_media,
        source_published_at=(str(data.get("publishedText") or "").strip() or None),
    )


async def extract_single_facebook_post(
    post_url: str,
    storage_state_path: Path | None,
    downloads_dir: Path,
    headless: bool = True,
) -> ExtractedContent:
    """Extrae el contenido de un enlace específico de publicación en Facebook."""
    clean_post_url = canonicalize_url(post_url)
    storage_arg = str(storage_state_path) if storage_state_path and storage_state_path.exists() else None

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        context = await browser.new_context(
            storage_state=storage_arg,
            locale="es-MX",
            viewport={"width": 1280, "height": 900},
        )
        page = await context.new_page()
        try:
            await page.goto(clean_post_url, wait_until="domcontentloaded", timeout=35000)
            await page.wait_for_timeout(3500)

            body_text = await page.inner_text("body")
            challenge = _detect_challenge_or_login(page.url, body_text[:2000])
            if challenge:
                raise FacebookAuthRequiredError(
                    f"{challenge} Ejecuta `uv run bootfpub login-fb` para renovar tu sesión manualmente."
                )

            final_url = canonicalize_url(page.url)
            doc_title = await page.title()

            extracted = await _extract_single_post_from_container(
                page=page,
                final_url=final_url,
                doc_title=doc_title,
                downloads_dir=downloads_dir,
            )
            if extracted:
                return extracted

            # Fallback instantáneo sin timeouts de locator si no hay role=article válido
            meta = await page.evaluate(
                """() => ({
                    ogTitle: document.querySelector('meta[property="og:title"]')?.content || null,
                    ogDesc: document.querySelector('meta[property="og:description"]')?.content || null,
                    ogImage: document.querySelector('meta[property="og:image"]')?.content || null,
                    docTitle: document.title || '',
                })"""
            )
            og_title = meta.get("ogTitle") or meta.get("docTitle") or None
            og_desc = meta.get("ogDesc") or ""
            og_image = meta.get("ogImage")
            img_urls = [urljoin(final_url, og_image)] if og_image else []
            local_media = await _download_images(img_urls, downloads_dir, prefix="fb_og")

            return ExtractedContent(
                external_id=make_external_id("fb", final_url),
                source_name="Facebook",
                source_url=final_url,
                title=og_title,
                body=og_desc,
                link_url=final_url,
                image_urls=img_urls,
                local_media_paths=local_media,
            )
        finally:
            await context.close()
            await browser.close()


async def interactive_facebook_login(storage_state_path: Path) -> None:
    """Abre un navegador visible para que el usuario inicie sesión manualmente en Facebook."""
    storage_state_path.parent.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        context = await browser.new_context(locale="es-MX", viewport={"width": 1280, "height": 900})
        page = await context.new_page()
        await page.goto("https://www.facebook.com/", wait_until="domcontentloaded")
        print("\n[bootfpub] Se abrió el navegador en Facebook.")
        print("[bootfpub] Inicia sesión manualmente y completa cualquier verificación si te la pide.")
        input("[bootfpub] Cuando ya veas tu feed normal, presiona ENTER aquí para guardar la sesión... ")
        await context.storage_state(path=str(storage_state_path))
        await context.close()
        await browser.close()
        print(f"[bootfpub] Sesión guardada en: {storage_state_path}")
