"""Autodetección de nombre, tipo (Facebook/RSS) y feed a partir de una sola URL."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlparse

import feedparser
import httpx
from bs4 import BeautifulSoup

from bootfpub.extractors.web_article import canonicalize_url, is_facebook_url
from bootfpub.models import SourceType

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
}


class SourceDiscoveryError(ValueError):
    """Se lanza cuando la URL no corresponde a Facebook ni contiene un feed RSS detectable."""


@dataclass(slots=True)
class DiscoveredSource:
    """Metadatos detectados automáticamente desde una URL."""

    name: str
    source_type: SourceType
    url: str


def _name_from_fb_url(url: str) -> str:
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        return "Página de Facebook"
    if parts[0] == "profile.php":
        qs = parse_qs(parsed.query)
        pid = qs.get("id", [""])[0]
        return f"Facebook {pid}".strip()
    if parts[0] in ("pages", "pg") and len(parts) >= 2:
        return parts[1].replace("-", " ").replace("_", " ")
    return parts[0].replace(".", " ").replace("-", " ").replace("_", " ").strip() or "Página de Facebook"


def _clean_fb_title(raw_title: str) -> str:
    cleaned = raw_title.strip()
    for suffix in (" | Facebook", " - Facebook", " - Inicio", " | Meta"):
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
    lower = cleaned.lower()
    if any(bad in lower for bad in ("log into facebook", "inicia sesión", "facebook")):
        if lower in ("facebook", "log into facebook", "inicia sesión en facebook"):
            return ""
    return cleaned


def _looks_like_feed(text: str, content_type: str) -> bool:
    ct = content_type.lower()
    if any(k in ct for k in ("rss", "atom", "xml")):
        return True
    head = text.lstrip()[:300].lower()
    return "<rss" in head or "<feed" in head or "<?xml" in head


async def discover_source_from_url(
    raw_url: str,
    preferred_type: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> DiscoveredSource:
    """Detecta automáticamente si una URL es Facebook o RSS y extrae su nombre."""
    url = canonicalize_url(raw_url)
    if not url.startswith(("http://", "https://")):
        raise SourceDiscoveryError("La URL debe iniciar con http:// o https://.")

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(headers=_HEADERS, follow_redirects=True, timeout=15.0)

    try:
        if is_facebook_url(url) or preferred_type == SourceType.FACEBOOK.value:
            fallback_name = _name_from_fb_url(url)
            detected_name = ""
            try:
                resp = await client.get(url)
                if resp.status_code < 400:
                    soup = BeautifulSoup(resp.text, "lxml")
                    og = soup.find("meta", attrs={"property": "og:title"})
                    if og and og.get("content"):
                        detected_name = _clean_fb_title(str(og["content"]))
                    elif soup.title:
                        detected_name = _clean_fb_title(soup.title.get_text(strip=True))
            except httpx.HTTPError:
                pass
            return DiscoveredSource(
                name=detected_name or fallback_name,
                source_type=SourceType.FACEBOOK,
                url=url,
            )

        # Sitio web o feed RSS directo
        resp = await client.get(url)
        resp.raise_for_status()
        final_url = canonicalize_url(str(resp.url))
        content_type = resp.headers.get("content-type", "")

        if _looks_like_feed(resp.text, content_type):
            parsed = feedparser.parse(resp.text)
            title = str(getattr(parsed.feed, "title", "") or "").strip()
            host_name = urlparse(final_url).netloc.removeprefix("www.")
            return DiscoveredSource(
                name=title or host_name,
                source_type=SourceType.RSS,
                url=final_url,
            )

        # Si es HTML, buscar <link rel="alternate" type="application/rss+xml|atom+xml">
        soup = BeautifulSoup(resp.text, "lxml")
        site_title = ""
        og_site = soup.find("meta", attrs={"property": "og:site_name"})
        if og_site and og_site.get("content"):
            site_title = str(og_site["content"]).strip()
        elif soup.title:
            site_title = soup.title.get_text(strip=True)

        for link_tag in soup.find_all("link", attrs={"rel": True, "href": True}):
            rels = [str(r).lower() for r in (link_tag.get("rel") or [])]
            ltype = str(link_tag.get("type") or "").lower()
            if "alternate" in rels and any(t in ltype for t in ("rss", "atom", "xml")):
                feed_url = canonicalize_url(urljoin(final_url, str(link_tag["href"])))
                return DiscoveredSource(
                    name=site_title or urlparse(feed_url).netloc.removeprefix("www."),
                    source_type=SourceType.RSS,
                    url=feed_url,
                )

        # Fallback: probar rutas RSS comunes (/feed, /rss, /rss.xml)
        base_root = f"{urlparse(final_url).scheme}://{urlparse(final_url).netloc}"
        for suffix in ("/feed", "/rss", "/rss.xml", "/feed.xml"):
            candidate = f"{base_root}{suffix}"
            try:
                r_cand = await client.get(candidate)
                if r_cand.status_code < 400 and _looks_like_feed(
                    r_cand.text,
                    r_cand.headers.get("content-type", ""),
                ):
                    parsed = feedparser.parse(r_cand.text)
                    ftitle = str(getattr(parsed.feed, "title", "") or "").strip()
                    return DiscoveredSource(
                        name=ftitle or site_title or urlparse(base_root).netloc.removeprefix("www."),
                        source_type=SourceType.RSS,
                        url=canonicalize_url(str(r_cand.url)),
                    )
            except httpx.HTTPError:
                continue

        raise SourceDiscoveryError(
            "Ese sitio web no publicó un feed RSS automático. Pega la URL directa del RSS o una página de Facebook."
        )
    finally:
        if owns_client:
            await client.aclose()
