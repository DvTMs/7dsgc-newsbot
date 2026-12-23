from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from gc_bot.config import Settings
from gc_bot.models import ForumPost, ProviderError
from gc_bot.providers import ForumProvider
from gc_bot.state import StateStore
from gc_bot.translator import Translator
from gc_bot.watcher import ForumWatcher


class FakeProvider(ForumProvider):
    def __init__(
        self,
        source_key: str,
        posts: list[ForumPost],
        *,
        fail: Exception | None = None,
    ) -> None:
        self.source_key = source_key
        self.source_label = f"Label {source_key}"
        self.board_url = f"https://example.com/{source_key}"
        self._posts = posts
        self._fail = fail
        self.enriched_ids: list[str] = []

    async def fetch_list(self) -> list[ForumPost]:
        if self._fail is not None:
            raise self._fail
        return list(self._posts)

    async def enrich_post(self, post: ForumPost) -> ForumPost:
        self.enriched_ids.append(post.id)
        return ForumPost(
            **{
                **post.__dict__,
                "body": f"Enriched body for {post.id}",
            }
        )


def _post(
    source_key: str,
    post_id: str,
    title: str,
    created_at: datetime,
    *,
    lang: str = "en",
) -> ForumPost:
    return ForumPost(
        source_key=source_key,
        source_label=source_key,
        id=post_id,
        url=f"https://example.com/{source_key}/{post_id}",
        title=title,
        created_at=created_at,
        source_lang=lang,
    )


async def test_watcher_seeds_independently_and_detects_out_of_order_ids(tmp_path: Path) -> None:
    now = datetime(2026, 12, 23, 6, 0, tzinfo=UTC)
    settings = Settings(discord_token="t", max_posts_per_poll=5, max_post_age_hours=168)
    state = StateStore(tmp_path / "state.json")

    en = FakeProvider("en_news", [_post("en_news", "321698", "[Notice] Maintenance", now)])
    watcher = ForumWatcher(settings, state, [en], clock=lambda: now.timestamp())

    first = await watcher.poll()
    assert first.seeded_sources == ["en_news"]
    assert first.posts_to_send == []

    # Add an EN post with a LOWER draft ID (321694 < 321698) AND a brand-new JP source!
    en._posts.append(_post("en_news", "321694", "[Update] New Patch", now + timedelta(minutes=5)))
    jp = FakeProvider(
        "jp_notice",
        [_post("jp_notice", "14921", "JP old notice", now, lang="ja")],
    )
    watcher2 = ForumWatcher(
        settings, state, [en, jp], clock=lambda: (now + timedelta(minutes=10)).timestamp()
    )
    second = await watcher2.poll()
    assert second.seeded_sources == ["jp_notice"]  # JP seeded silently without spam
    assert [p.id for p in second.posts_to_send] == ["321694"]
    assert en.enriched_ids == ["321694"]


async def test_watcher_ignores_ancient_pinned_and_community_contests(tmp_path: Path) -> None:
    now = datetime(2026, 12, 23, 6, 0, tzinfo=UTC)
    settings = Settings(
        discord_token="t",
        exclude_community_events=True,
        max_post_age_hours=48,
    )
    state = StateStore(tmp_path / "state.json")
    state.mark_source_initialized("en_news", poll_unix=int(now.timestamp()))

    en = FakeProvider(
        "en_news",
        [
            _post("en_news", "1", "[Notice] Ancient Pin", now - timedelta(days=30)),
            _post("en_news", "2", "[Event] Screenshot Posting Event!", now - timedelta(hours=1)),
            _post("en_news", "3", "[Update] Patch Notes", now - timedelta(minutes=5)),
        ],
    )
    watcher = ForumWatcher(settings, state, [en], clock=lambda: now.timestamp())
    result = await watcher.poll()
    assert [p.id for p in result.posts_to_send] == ["3"]
    # Ignored IDs are marked seen so they won't be re-evaluated
    assert state.is_seen("en_news", "1") is True
    assert state.is_seen("en_news", "2") is True


async def test_watcher_partial_failure_resilience_and_all_fail_raises(tmp_path: Path) -> None:
    now = datetime(2026, 12, 23, 6, 0, tzinfo=UTC)
    settings = Settings(discord_token="t")
    state = StateStore(tmp_path / "state.json")
    state.mark_source_initialized("en_news")
    state.mark_source_initialized("jp_notice")

    en_ok = FakeProvider("en_news", [_post("en_news", "10", "[Update] Live", now)])
    jp_fail = FakeProvider("jp_notice", [], fail=ProviderError("JP down", transient=True))

    watcher = ForumWatcher(settings, state, [en_ok, jp_fail], clock=lambda: now.timestamp())
    res = await watcher.poll()
    assert [p.id for p in res.posts_to_send] == ["10"]
    assert "jp_notice" in res.source_errors

    en_fail = FakeProvider("en_news", [], fail=ProviderError("EN down", transient=True))
    watcher_all_fail = ForumWatcher(
        settings, state, [en_fail, jp_fail], clock=lambda: now.timestamp()
    )
    with pytest.raises(ProviderError):
        await watcher_all_fail.poll()


async def test_watcher_caps_backlog_and_translates_jp(tmp_path: Path) -> None:
    now = datetime(2026, 12, 23, 6, 0, tzinfo=UTC)
    settings = Settings(discord_token="t", max_posts_per_poll=2, auto_translate=True)
    state = StateStore(tmp_path / "state.json")
    state.mark_source_initialized("jp_notice")

    jp = FakeProvider(
        "jp_notice",
        [
            _post("jp_notice", "1", "古い", now - timedelta(hours=3), lang="ja"),
            _post("jp_notice", "2", "中くらい", now - timedelta(hours=2), lang="ja"),
            _post("jp_notice", "3", "最新", now - timedelta(hours=1), lang="ja"),
        ],
    )

    def tr_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=["Translated Title", "Translated Body"])

    async with httpx.AsyncClient(transport=httpx.MockTransport(tr_handler)) as client:
        translator = Translator(client=client, provider="auto")
        watcher = ForumWatcher(
            settings, state, [jp], translator=translator, clock=lambda: now.timestamp()
        )
        res = await watcher.poll()
        assert [p.id for p in res.skipped_posts] == ["1"]
        assert [p.id for p in res.posts_to_send] == ["2", "3"]
        assert all(p.translated for p in res.posts_to_send)
        assert res.posts_to_send[1].title == "Translated Title"
        assert res.posts_to_send[1].original_title == "最新"

        watcher.mark_delivered(res.posts_to_send[0])
        watcher.finish_poll(res)
        assert state.is_seen("jp_notice", "1") is True
        assert state.is_seen("jp_notice", "2") is True
        assert state.is_seen("jp_notice", "3") is False  # only delivered post marked seen
