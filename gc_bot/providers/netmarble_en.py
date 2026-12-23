from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import httpx

from gc_bot.models import ForumPost, ProviderError, RateLimitError
from gc_bot.providers import ForumProvider
from gc_bot.text_utils import (
    clean_html_to_text,
    extract_bracket_category,
    extract_first_image_url,
    is_english_dev_note,
    strip_boilerplate_greeting,
    unescape_title,
)

logger = logging.getLogger(__name__)

_API_BASE = "https://forum.netmarble.com/api/game/nanagb/official/forum/7ds_en"
_PUBLIC_BASE = "https://forum.netmarble.com/7ds_en"
_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}


def _parse_epoch_ms(raw: Any) -> datetime | None:
    if raw is None:
        return None
    try:
        ms = float(raw)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=UTC)


def _parse_retry_after(response: httpx.Response) -> float:
    raw = response.headers.get("Retry-After")
    if not raw:
        return 60.0
    try:
        return max(1.0, float(raw.strip()))
    except ValueError:
        return 60.0


class NetmarbleEnProvider(ForumProvider):
    """Official Netmarble EN forum JSON API provider (News & Dev Notes)."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        menu_seq: int,
        source_key: str,
        source_label: str,
        english_only_filter: bool = False,
        rows: int = 15,
        timeout: float = 15.0,
    ) -> None:
        self.client = client
        self.menu_seq = menu_seq
        self.source_key = source_key
        self.source_label = source_label
        self.board_url = f"{_PUBLIC_BASE}/list/{menu_seq}/1"
        self.english_only_filter = english_only_filter
        self.rows = rows
        self.timeout = timeout

    def _parse_item(self, item: dict[str, Any], *, is_pinned: bool) -> ForumPost | None:
        raw_id = item.get("id")
        if raw_id is None:
            return None
        post_id = str(raw_id).strip()
        if not post_id:
            return None

        title = unescape_title(item.get("title"))
        if not title:
            return None
        if self.english_only_filter and not is_english_dev_note(title):
            return None

        menu_seq = int(item.get("menuSeq") or self.menu_seq)
        thumb_raw = str(item.get("thumbnailUrl") or "").strip()
        image_url = thumb_raw if thumb_raw.startswith(("http://", "https://")) else None
        category = extract_bracket_category(title)
        if not category and self.source_key == "en_dev_notes":
            category = "Dev Notes"

        author = str(item.get("nickname") or "").strip() or None
        created_at = _parse_epoch_ms(item.get("regDate"))
        url = f"{_PUBLIC_BASE}/view/{menu_seq}/{post_id}"

        return ForumPost(
            source_key=self.source_key,
            source_label=self.source_label,
            id=post_id,
            url=url,
            title=title,
            body="",
            category=category,
            author_name=author,
            created_at=created_at,
            image_url=image_url,
            source_lang="en",
            is_pinned=is_pinned,
        )

    async def fetch_list(self) -> list[ForumPost]:
        url = (
            f"{_API_BASE}/article/list"
            f"?rows={self.rows}&start=0&menuSeq={self.menu_seq}&languageCd=en_US"
        )
        try:
            response = await self.client.get(url, headers=_BROWSER_HEADERS, timeout=self.timeout)
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"EN forum ({self.source_key}) request failed: {exc}",
                transient=True,
            ) from exc

        if response.status_code == 429:
            raise RateLimitError(
                f"EN forum ({self.source_key}) rate limited (HTTP 429)",
                retry_after=_parse_retry_after(response),
            )
        if response.status_code >= 500:
            raise ProviderError(
                f"EN forum ({self.source_key}) server error (HTTP {response.status_code})",
                transient=True,
            )
        if response.status_code != 200:
            raise ProviderError(
                f"EN forum ({self.source_key}) unexpected HTTP {response.status_code}",
                transient=False,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                f"EN forum ({self.source_key}) returned invalid JSON: {exc}",
                transient=True,
            ) from exc

        if not isinstance(data, dict) or data.get("code") not in (0, None):
            raise ProviderError(
                f"EN forum ({self.source_key}) returned error payload: {data!r}",
                transient=True,
            )

        posts: list[ForumPost] = []
        seen_ids: set[str] = set()
        for field_name, pinned in (("articleList", False), ("recommendList", True)):
            entries = data.get(field_name)
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                post = self._parse_item(entry, is_pinned=pinned)
                if post is None or post.id in seen_ids:
                    continue
                seen_ids.add(post.id)
                posts.append(post)
        return posts

    async def enrich_post(self, post: ForumPost) -> ForumPost:
        url = f"{_API_BASE}/article/{post.id}?menuSeq={self.menu_seq}&viewFlag=false"
        try:
            response = await self.client.get(url, headers=_BROWSER_HEADERS, timeout=self.timeout)
            if response.status_code != 200:
                logger.warning(
                    "EN forum detail fetch returned HTTP %s for %s",
                    response.status_code,
                    post.id,
                )
                return post
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("EN forum detail fetch failed for %s: %s", post.id, exc)
            return post

        article = data.get("article") if isinstance(data, dict) else None
        if not isinstance(article, dict):
            return post

        raw_html = str(article.get("content") or "")
        cleaned = strip_boilerplate_greeting(clean_html_to_text(raw_html), lang="en")
        title = unescape_title(article.get("title")) or post.title
        thumb_raw = str(article.get("thumbnailUrl") or "").strip()
        image_url = post.image_url or (
            thumb_raw if thumb_raw.startswith(("http://", "https://")) else None
        )
        if not image_url:
            image_url = extract_first_image_url(raw_html, base_url=_PUBLIC_BASE)

        created_at = post.created_at or _parse_epoch_ms(article.get("regDate"))
        author = str(article.get("nickname") or "").strip() or post.author_name

        return ForumPost(
            source_key=post.source_key,
            source_label=post.source_label,
            id=post.id,
            url=post.url,
            title=title,
            body=cleaned,
            category=post.category,
            author_name=author,
            created_at=created_at,
            image_url=image_url,
            source_lang=post.source_lang,
            is_pinned=post.is_pinned,
        )
