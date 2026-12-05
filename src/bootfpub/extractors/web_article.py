"""Extractor de metadatos (OpenGraph, JSON-LD, HTML) para notas periodísticas por URL."""

from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup

from bootfpub.models import ExtractedContent

_TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
    "mibextid",
    "__tn__",
}

_URL_REGEX = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
}


def extract_urls_from_text(text: str) -> list[str]:
    """Extrae URLs HTTP/HTTPS válidas de un mensaje de texto."""
    if not text:
        return []
    matches = _URL_REGEX.findall(text)
    return [m.rstrip(".,;:!?)\"'") for m in matches]


def canonicalize_url(url: str) -> str:
    """Elimina parámetros de rastreo comunes manteniendo los parámetros esenciales."""
    parsed = urlparse(url.strip())
    kept_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith(("utm_", "__cft__")) and k.lower() not in _TRACKING_PARAMS
    ]
    cleaned = parsed._replace(query=urlencode(kept_params, doseq=True), fragment="")
    return urlunparse(cleaned)


def is_facebook_url(url: str) -> bool:
    """Indica si una URL pertenece a Facebook o su acortador fb.watch."""
    host = urlparse(url).netloc.lower()
    return any(
        host == domain or host.endswith(f".{domain}")
        for domain in ("facebook.com", "fb.com", "fb.watch")
    )


def make_external_id(prefix: str, value: str) -> str:
    """Genera un identificador determinista corto para deduplicación."""
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]
    return f"{prefix}:{digest}"


def _meta_content(soup: BeautifulSoup, *attrs_list: dict[str, str]) -> str | None:
    for attrs in attrs_list:
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            val = str(tag["content"]).strip()
            if val:
                return val
    return None


def _extract_json_ld(soup: BeautifulSoup) -> dict[str, str]:
    """Busca metadatos básicos en bloques JSON-LD de tipo Article/NewsArticle."""
    result: dict[str, str] = {}
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text() or ""
        if not raw.strip():
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        items = payload if isinstance(payload, list) else [payload]
        for item in items:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("@type", ""))
            if "Article" not in item_type and "News" not in item_type:
                continue
            if not result.get("title") and isinstance(item.get("headline"), str):
                result["title"] = item["headline"].strip()
            if not result.get("description") and isinstance(item.get("description"), str):
                result["description"] = item["description"].strip()
            image = item.get("image")
            if not result.get("image"):
                if isinstance(image, str):
                    result["image"] = image.strip()
                elif isinstance(image, dict) and isinstance(image.get("url"), str):
                    result["image"] = image["url"].strip()
                elif isinstance(image, list) and image:
                    first = image[0]
                    if isinstance(first, str):
                        result["image"] = first.strip()
                    elif isinstance(first, dict) and isinstance(first.get("url"), str):
                        result["image"] = first["url"].strip()
            publisher = item.get("publisher")
            if not result.get("site_name") and isinstance(publisher, dict):
                if isinstance(publisher.get("name"), str):
                    result["site_name"] = publisher["name"].strip()
            if not result.get("published_at") and isinstance(item.get("datePublished"), str):
                result["published_at"] = item["datePublished"].strip()
    return result


def parse_article_html(html: str, url: str) -> ExtractedContent:
    """Extrae título, resumen, imagen principal y medio desde el HTML de una nota."""
    clean_url = canonicalize_url(url)
    soup = BeautifulSoup(html, "lxml")
    json_ld = _extract_json_ld(soup)

    title = (
        _meta_content(
            soup,
            {"property": "og:title"},
            {"name": "twitter:title"},
        )
        or json_ld.get("title")
        or (soup.title.get_text(strip=True) if soup.title else None)
    )

    description = (
        _meta_content(
            soup,
            {"property": "og:description"},
            {"name": "twitter:description"},
            {"name": "description"},
        )
        or json_ld.get("description")
        or ""
    )

    site_name = (
        _meta_content(soup, {"property": "og:site_name"})
        or json_ld.get("site_name")
        or urlparse(clean_url).netloc.removeprefix("www.")
    )

    raw_image = (
        _meta_content(
            soup,
            {"property": "og:image"},
            {"property": "og:image:secure_url"},
            {"name": "twitter:image"},
        )
        or json_ld.get("image")
    )
    image_urls = [urljoin(clean_url, raw_image)] if raw_image else []

    published_at = (
        _meta_content(
            soup,
            {"property": "article:published_time"},
            {"property": "og:published_time"},
            {"name": "pubdate"},
            {"name": "publishdate"},
            {"name": "date"},
        )
        or json_ld.get("published_at")
    )
    if not published_at:
        time_tag = soup.find("time", attrs={"datetime": True})
        if time_tag and time_tag.get("datetime"):
            published_at = str(time_tag["datetime"]).strip() or None

    return ExtractedContent(
        external_id=make_external_id("url", clean_url),
        source_name=site_name,
        source_url=clean_url,
        title=title,
        body=description,
        link_url=clean_url,
        image_urls=image_urls,
        source_published_at=published_at,
    )


async def extract_web_article(
    url: str,
    client: httpx.AsyncClient | None = None,
) -> ExtractedContent:
    """Descarga una página web periodística y extrae su resumen e imagen."""
    clean_url = canonicalize_url(url)
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(
            headers=_DEFAULT_HEADERS,
            follow_redirects=True,
            timeout=20.0,
        )
    try:
        response = await client.get(clean_url)
        response.raise_for_status()
        final_url = canonicalize_url(str(response.url))
        return parse_article_html(response.text, final_url)
    finally:
        if owns_client:
            await client.aclose()
