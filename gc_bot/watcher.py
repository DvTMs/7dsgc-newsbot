from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from gc_bot.config import Settings
from gc_bot.models import ForumPost, ProviderError, RateLimitError
from gc_bot.providers import ForumProvider
from gc_bot.state import StateStore
from gc_bot.text_utils import is_community_contest
from gc_bot.translator import Translator

logger = logging.getLogger(__name__)


@dataclass
class PollResult:
    """Outcome of a single multi-source forum poll cycle."""

    posts_to_send: list[ForumPost]
    skipped_posts: list[ForumPost]
    poll_start: int
    seeded_sources: list[str] = field(default_factory=list)
    seeded_counts: dict[str, int] = field(default_factory=dict)
    source_errors: dict[str, str] = field(default_factory=dict)
    backoff_seconds: float | None = None


def post_sort_key(post: ForumPost) -> tuple[float, int, str]:
    """Sort posts chronologically (oldest first), breaking ties by numeric ID."""
    ts = post.created_at.timestamp() if post.created_at is not None else 0.0
    num = int(post.id) if post.id.isdigit() else 0
    return (ts, num, post.id)


class ForumWatcher:
    """Coordinates multi-source polling, seeding, deduplication, enrichment, and translation."""

    def __init__(
        self,
        settings: Settings,
        state: StateStore,
        providers: list[ForumProvider],
        translator: Translator | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.settings = settings
        self.state = state
        self.providers = list(providers)
        self.translator = translator
        self._clock = clock or time.time
        self.consecutive_errors = 0
        self.backoff_until = 0.0

    def _is_too_old(self, post: ForumPost, now: float) -> bool:
        max_hours = self.settings.max_post_age_hours
        if max_hours <= 0 or post.created_at is None:
            return False
        age_seconds = now - post.created_at.timestamp()
        return age_seconds > max_hours * 3600

    async def poll(self, *, force: bool = False) -> PollResult:
        """Poll all enabled forum providers independently for unseen posts."""
        now = self._clock()
        poll_start = int(now)

        if not force and now < self.backoff_until:
            remaining = max(0.0, self.backoff_until - now)
            return PollResult(
                posts_to_send=[],
                skipped_posts=[],
                poll_start=poll_start,
                backoff_seconds=remaining,
            )

        if not self.providers:
            raise ProviderError("No forum providers enabled", transient=False)

        provider_by_key = {p.source_key: p for p in self.providers}
        seeded_sources: list[str] = []
        seeded_counts: dict[str, int] = {}
        source_errors: dict[str, str] = {}
        candidates: list[ForumPost] = []
        auto_ignored: list[ForumPost] = []
        last_error: ProviderError | None = None
        succeeded_count = 0

        for provider in self.providers:
            key = provider.source_key
            try:
                posts = await provider.fetch_list()
                succeeded_count += 1
            except ProviderError as exc:
                last_error = exc
                source_errors[key] = str(exc)
                logger.warning("Source %s poll failed: %s", key, exc)
                continue

            if not self.state.is_source_initialized(key):
                self.state.record_seen(key, [p.id for p in posts])
                self.state.mark_source_initialized(key, poll_unix=poll_start)
                seeded_sources.append(key)
                seeded_counts[key] = len(posts)
                continue

            self.state.set_source_poll_unix(key, poll_start)
            seen_in_batch: set[str] = set()
            for post in posts:
                if post.id in seen_in_batch:
                    continue
                seen_in_batch.add(post.id)
                if self.state.is_seen(key, post.id):
                    continue
                if self._is_too_old(post, now):
                    auto_ignored.append(post)
                    continue
                if self.settings.exclude_community_events and is_community_contest(post.title):
                    auto_ignored.append(post)
                    continue
                candidates.append(post)

        if succeeded_count == 0 and last_error is not None:
            wait_seconds = (
                max(last_error.retry_after, 60.0)
                if isinstance(last_error, RateLimitError)
                else min(900.0, 30.0 * (2 ** min(self.consecutive_errors, 5)))
            )
            self.consecutive_errors += 1
            self.backoff_until = now + wait_seconds
            self.state.last_error = str(last_error)
            self.state.save()
            raise last_error

        # Persist auto-ignored (ancient pinned or filtered contest) IDs so we don't re-check them
        for post in auto_ignored:
            self.state.record_seen(post.source_key, [post.id])

        candidates.sort(key=post_sort_key)
        max_posts = self.settings.max_posts_per_poll
        if len(candidates) > max_posts:
            skipped_posts = candidates[:-max_posts]
            selected = candidates[-max_posts:]
        else:
            skipped_posts = []
            selected = candidates

        auto_translate = self.state.effective_auto_translate(self.settings.auto_translate)
        posts_to_send: list[ForumPost] = []
        for post in selected:
            provider = provider_by_key.get(post.source_key)
            enriched = await provider.enrich_post(post) if provider is not None else post
            if (
                auto_translate
                and self.translator is not None
                and enriched.source_lang != "en"
            ):
                enriched = await self.translator.translate_post(enriched)
            posts_to_send.append(enriched)

        self.consecutive_errors = 0
        self.backoff_until = 0.0

        if source_errors:
            self.state.last_error = "; ".join(f"{k}: {v}" for k, v in source_errors.items())
        elif not posts_to_send and not skipped_posts:
            self.state.last_error = None

        self.state.save()

        return PollResult(
            posts_to_send=posts_to_send,
            skipped_posts=skipped_posts,
            poll_start=poll_start,
            seeded_sources=seeded_sources,
            seeded_counts=seeded_counts,
            source_errors=source_errors,
        )

    def mark_delivered(self, post: ForumPost) -> None:
        """Persist a delivered post immediately so crashes cannot cause duplicate alerts."""
        self.state.record_seen(post.source_key, [post.id])
        self.state.save()

    def finish_poll(self, result: PollResult) -> None:
        """Record skipped backlog IDs and finalize poll error state."""
        for post in result.skipped_posts:
            self.state.record_seen(post.source_key, [post.id])
        if not result.source_errors:
            self.state.last_error = None
        self.state.save()
