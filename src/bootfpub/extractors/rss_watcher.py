"""Monitor de feeds RSS/Atom para portales periodísticos."""

from __future__ import annotations

import calendar
from datetime import UTC, datetime

import feedparser
import httpx
from bs4 import BeautifulSoup

from bootfpub.extractors.web_article import (
    canonicalize_url,
    extract_web_article,
    make_external_id,
)
from bootfpub.models import ExtractedContent

_DEFAULT_HEADERS = {
    "User-Agent": "bootfpub/0.1 (+https://github.com/bootfpub)",
    "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}


def _strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "lxml")
    return " ".join(soup.get_text(" ", strip=True).split())


def _extract_entry_images(entry: feedparser.FeedParserDict) -> list[str]:
    urls: list[str] = []
    for media in entry.get("media_content", []) or []:
        url = media.get("url")
        if url and url not in urls:
            urls.append(str(url))
    for thumb in entry.get("media_thumbnail", []) or []:
        url = thumb.get("url")
        if url and url not in urls:
            urls.append(str(url))
    for enc in entry.get("enclosures", []) or []:
        enc_type = str(enc.get("type", ""))
        href = enc.get("href") or enc.get("url")
        if href and ("image" in enc_type or enc_type == "") and str(href) not in urls:
            urls.append(str(href))
    return urls


def parse_rss_xml(
    xml_text: str,
    source_name: str,
    feed_url: str,
    limit: int = 5,
) -> list[ExtractedContent]:
    """Convierte entradas de un XML RSS/Atom en objetos ExtractedContent."""
    parsed = feedparser.parse(xml_text)
    feed_title = getattr(parsed.feed, "title", None) or source_name
    results: list[ExtractedContent] = []

    for entry in (parsed.entries or [])[:limit]:
        raw_link = str(entry.get("link") or "").strip()
        link_url = canonicalize_url(raw_link) if raw_link else None
        raw_id = str(entry.get("id") or entry.get("guid") or link_url or entry.get("title") or "")
        if not raw_id:
            continue

        title = str(entry.get("title") or "").strip() or None
        raw_summary = str(entry.get("summary") or entry.get("description") or "")
        body = _strip_html(raw_summary)
        if len(body) > 500:
            body = f"{body[:497].rstrip()}..."

        image_urls = _extract_entry_images(entry)

        published_at: str | None = None
        parsed_struct = entry.get("published_parsed") or entry.get("updated_parsed")
        if parsed_struct:
            try:
                published_at = datetime.fromtimestamp(calendar.timegm(parsed_struct), tz=UTC).isoformat(timespec="seconds")
            except (TypeError, ValueError, OverflowError):
                published_at = None
        if not published_at:
            raw_pub = str(entry.get("published") or entry.get("updated") or "").strip()
            published_at = raw_pub or None

        results.append(
            ExtractedContent(
                external_id=make_external_id("rss", raw_id),
                source_name=str(feed_title),
                source_url=feed_url,
                title=title,
                body=body,
                link_url=link_url,
                image_urls=image_urls,
                source_published_at=published_at,
            )
        )

    return results


async def fetch_rss_entries(
    feed_url: str,
    source_name: str,
    limit: int = 5,
    enrich_missing_image: bool = True,
    client: httpx.AsyncClient | None = None,
) -> list[ExtractedContent]:
    """Descarga un feed RSS/Atom y opcionalmente completa imágenes faltantes desde OpenGraph."""
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(headers=_DEFAULT_HEADERS, follow_redirects=True, timeout=20.0)
    try:
        response = await client.get(feed_url)
        response.raise_for_status()
        entries = parse_rss_xml(
            xml_text=response.text,
            source_name=source_name,
            feed_url=feed_url,
            limit=limit,
        )
        if enrich_missing_image:
            for item in entries:
                if not item.image_urls and item.link_url:
                    try:
                        article = await extract_web_article(item.link_url, client=client)
                        if article.image_urls:
                            item.image_urls = article.image_urls
                        if not item.body and article.body:
                            item.body = article.body
                        if not item.source_published_at and article.source_published_at:
                            item.source_published_at = article.source_published_at
                    except httpx.HTTPError:
                        continue
        return entries
    finally:
        if owns_client:
            await client.aclose()
