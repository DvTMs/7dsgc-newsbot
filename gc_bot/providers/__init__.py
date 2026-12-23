from __future__ import annotations

from abc import ABC, abstractmethod

import httpx

from gc_bot.config import Settings
from gc_bot.models import ForumPost


class ForumProvider(ABC):
    """Abstract provider for an official 7DS: Grand Cross forum board."""

    source_key: str
    source_label: str
    board_url: str

    @abstractmethod
    async def fetch_list(self) -> list[ForumPost]:
        """Fetch recent posts from this forum board (list metadata only)."""

    @abstractmethod
    async def enrich_post(self, post: ForumPost) -> ForumPost:
        """Fetch full article content and fallback image for a post to be delivered."""


def create_providers(
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    source_filter: str = "all",
    enable_en_news: bool | None = None,
    enable_en_dev_notes: bool | None = None,
    enable_jp_forum: bool | None = None,
) -> list[ForumProvider]:
    """Instantiate enabled forum providers according to settings and optional source filter."""
    from gc_bot.providers.netmarble_en import NetmarbleEnProvider
    from gc_bot.providers.netmarble_jp import NetmarbleJpProvider

    normalized_filter = source_filter.strip().lower()
    want_en = normalized_filter in {"all", "en"}
    want_jp = normalized_filter in {"all", "jp"}

    en_news_on = settings.enable_en_news if enable_en_news is None else enable_en_news
    en_dev_on = settings.enable_en_dev_notes if enable_en_dev_notes is None else enable_en_dev_notes
    jp_on = settings.enable_jp_forum if enable_jp_forum is None else enable_jp_forum

    providers: list[ForumProvider] = []
    if want_en and en_news_on:
        providers.append(
            NetmarbleEnProvider(
                client=client,
                menu_seq=1,
                source_key="en_news",
                source_label="7DS: Grand Cross • EN News",
                english_only_filter=False,
            )
        )
    if want_en and en_dev_on:
        providers.append(
            NetmarbleEnProvider(
                client=client,
                menu_seq=214,
                source_key="en_dev_notes",
                source_label="7DS: Grand Cross • EN Dev Notes",
                english_only_filter=True,
            )
        )
    if want_jp and jp_on:
        providers.append(
            NetmarbleJpProvider(
                client=client,
                categories=settings.jp_categories,
                pages=(1, 2),
            )
        )
    return providers
