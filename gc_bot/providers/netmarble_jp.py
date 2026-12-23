from __future__ import annotations

import html
import logging
import re
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin

import httpx

from gc_bot.config import JP_CATEGORY_MAP
from gc_bot.models import ForumPost, ProviderError, RateLimitError
from gc_bot.providers import ForumProvider
from gc_bot.text_utils import (
    clean_html_to_text,
    extract_first_image_url,
    strip_boilerplate_greeting,
    unescape_title,
)

logger = logging.getLogger(__name__)

_JP_BASE = "https://7taizai.netmarble.jp"
_JP_LIST_API = f"{_JP_BASE}/notice/api/list.aspx"
_JST = timezone(timedelta(hours=9))
_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, */*",
}

_CONT_DIV_RE = re.compile(
    r'<div\s+class=["\']cont["\']\s*>(.*?)</div>\s*'
    r'(?:<div\s+class=["\'](?:btn|page|list|share|nav)|<p\s+class=["\']btn|</section>|<!--)',
    re.IGNORECASE | re.DOTALL,
)
_CONT_DIV_FALLBACK_RE = re.compile(
    r'<div\s+class=["\']cont["\']\s*>(.*?)</div>',
    re.IGNORECASE | re.DOTALL,
)
_OG_DESC_RE = re.compile(
    r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']*)["\']',
    re.IGNORECASE,
)


def parse_jp_viewtime(raw: str | None) -> datetime | None:
    """Parse JP notice viewtime strings (JST UTC+9) into timezone-aware UTC datetimes."""
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip()
    for fmt in ("%m.%d.%Y %I:%M:%S %p", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d"):
        try:
            dt = datetime.strptime(cleaned, fmt).replace(tzinfo=_JST)
            return dt.astimezone(UTC)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_JST)
        return parsed.astimezone(UTC)
    except ValueError:
        return None


def _resolve_jp_image(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    resolved = urljoin(_JP_BASE, cleaned)
    return resolved if resolved.startswith(("http://", "https://")) else None


def _parse_retry_after(response: httpx.Response) -> float:
    raw = response.headers.get("Retry-After")
    if not raw:
        return 60.0
    try:
        return max(1.0, float(raw.strip()))
    except ValueError:
        return 60.0


def extract_jp_article_content(page_html: str) -> tuple[str, str | None]:
    """Extract cleaned body text and fallback image URL from a JP notice HTML page."""
    match = _CONT_DIV_RE.search(page_html) or _CONT_DIV_FALLBACK_RE.search(page_html)
    if match:
        raw_section = match.group(1)
        image_url = extract_first_image_url(raw_section, base_url=_JP_BASE)
        cleaned = strip_boilerplate_greeting(clean_html_to_text(raw_section), lang="ja")
        if cleaned:
            return cleaned, image_url
    else:
        image_url = None

    og_match = _OG_DESC_RE.search(page_html)
    if og_match:
        og_text = html.unescape(og_match.group(1)).replace("\xa0", " ").strip()
        return strip_boilerplate_greeting(og_text, lang="ja"), image_url
    return "", image_url


class NetmarbleJpProvider(ForumProvider):
    """Official Netmarble JP notice site provider (7taizai.netmarble.jp/notice/)."""

    source_key = "jp_notice"
    source_label = "7DS: Grand Cross • JP Forum"
    board_url = f"{_JP_BASE}/notice/"

    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        categories: tuple[str, ...] = (),
        pages: tuple[int, ...] = (1, 2),
        timeout: float = 15.0,
    ) -> None:
        self.client = client
        self.categories = frozenset(c.strip() for c in categories if c.strip())
        self.pages = pages or (1, 2)
        self.timeout = timeout

    def _parse_item(self, item: dict[str, Any]) -> ForumPost | None:
        seq = str(item.get("seq") or "").strip()
        if not seq:
            return None
        cat_code = str(item.get("category") or "").strip()
        if self.categories and cat_code not in self.categories:
            return None

        title = unescape_title(item.get("title"))
        if not title:
            return None

        category = JP_CATEGORY_MAP.get(cat_code, "Notice")
        is_pinned = str(item.get("topyn") or "").strip().upper() == "Y"
        created_at = parse_jp_viewtime(item.get("viewtime"))
        image_url = _resolve_jp_image(item.get("imgurl"))
        url = f"{_JP_BASE}/notice/view/{seq}"

        return ForumPost(
            source_key=self.source_key,
            source_label=self.source_label,
            id=seq,
            url=url,
            title=title,
            body="",
            category=category,
            author_name="Netmarble JP",
            created_at=created_at,
            image_url=image_url,
            source_lang="ja",
            is_pinned=is_pinned,
        )

    async def _fetch_page(self, page: int) -> list[dict[str, Any]]:
        url = f"{_JP_LIST_API}?cate=0&page={page}&mobileStart=0&searchTxt=&subCate="
        try:
            response = await self.client.get(url, headers=_BROWSER_HEADERS, timeout=self.timeout)
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"JP forum page {page} request failed: {exc}",
                transient=True,
            ) from exc

        if response.status_code == 429:
            raise RateLimitError(
                f"JP forum rate limited on page {page} (HTTP 429)",
                retry_after=_parse_retry_after(response),
            )
        if response.status_code >= 500:
            raise ProviderError(
                f"JP forum server error on page {page} (HTTP {response.status_code})",
                transient=True,
            )
        if response.status_code != 200:
            raise ProviderError(
                f"JP forum unexpected HTTP {response.status_code} on page {page}",
                transient=False,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                f"JP forum returned invalid JSON on page {page}: {exc}",
                transient=True,
            ) from exc

        items = data.get("list") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ProviderError(
                f"JP forum returned unexpected schema on page {page}: {data!r}",
                transient=True,
            )
        return [entry for entry in items if isinstance(entry, dict)]

    async def fetch_list(self) -> list[ForumPost]:
        posts: list[ForumPost] = []
        seen_ids: set[str] = set()
        last_error: ProviderError | None = None
        succeeded_pages = 0

        for page in self.pages:
            try:
                entries = await self._fetch_page(page)
                succeeded_pages += 1
            except ProviderError as exc:
                last_error = exc
                logger.warning("JP forum fetch failed for page %d: %s", page, exc)
                if page == self.pages[0] and not isinstance(exc, RateLimitError):
                    continue
                break

            for entry in entries:
                post = self._parse_item(entry)
                if post is None or post.id in seen_ids:
                    continue
                seen_ids.add(post.id)
                posts.append(post)

        if succeeded_pages == 0 and last_error is not None:
            raise last_error
        return posts

    async def enrich_post(self, post: ForumPost) -> ForumPost:
        try:
            response = await self.client.get(
                post.url,
                headers=_BROWSER_HEADERS,
                timeout=self.timeout,
            )
            if response.status_code != 200:
                logger.warning(
                    "JP forum detail fetch returned HTTP %s for seq=%s",
                    response.status_code,
                    post.id,
                )
                return post
            body, fallback_img = extract_jp_article_content(response.text)
        except httpx.HTTPError as exc:
            logger.warning("JP forum detail fetch failed for seq=%s: %s", post.id, exc)
            return post

        return ForumPost(
            source_key=post.source_key,
            source_label=post.source_label,
            id=post.id,
            url=post.url,
            title=post.title,
            body=body,
            category=post.category,
            author_name=post.author_name,
            created_at=post.created_at,
            image_url=post.image_url or fallback_img,
            source_lang=post.source_lang,
            is_pinned=post.is_pinned,
        )
