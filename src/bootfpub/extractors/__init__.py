"""Extractores de contenido desde URLs web, feeds RSS y Facebook."""

from bootfpub.extractors.fb_scraper import (
    FacebookAuthRequiredError,
    extract_single_facebook_post,
    fetch_facebook_page_posts,
    interactive_facebook_login,
)
from bootfpub.extractors.rss_watcher import fetch_rss_entries
from bootfpub.extractors.source_discovery import (
    DiscoveredSource,
    SourceDiscoveryError,
    discover_source_from_url,
)
from bootfpub.extractors.web_article import (
    canonicalize_url,
    extract_urls_from_text,
    extract_web_article,
    is_facebook_url,
)

__all__ = [
    "DiscoveredSource",
    "FacebookAuthRequiredError",
    "SourceDiscoveryError",
    "canonicalize_url",
    "discover_source_from_url",
    "extract_single_facebook_post",
    "extract_urls_from_text",
    "extract_web_article",
    "fetch_facebook_page_posts",
    "fetch_rss_entries",
    "interactive_facebook_login",
    "is_facebook_url",
]
