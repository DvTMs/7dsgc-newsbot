from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from collections.abc import Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
from dotenv import load_dotenv

from gc_bot.config import WebhookConfig, missing_webhook_secrets
from gc_bot.models import ForumPost, ProviderAuthError, ProviderError, RateLimitError
from gc_bot.providers import ForumProvider, create_providers
from gc_bot.state import StateStore
from gc_bot.text_utils import normalize_ping_target
from gc_bot.translator import Translator
from gc_bot.watcher import ForumWatcher, post_sort_key
from gc_bot.webhook import (
    WebhookDeliveryError,
    build_webhook_payload,
    send_webhook_notification,
)

logger = logging.getLogger("gc_bot.webhook_runner")


def configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    if level > logging.DEBUG:
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)


def _emit_github_annotation(level: str, message: str, env: Mapping[str, str]) -> None:
    if env.get("GITHUB_ACTIONS") == "true":
        safe = message.replace("\r", " ").replace("\n", " ")
        print(f"::{level}::{safe}", flush=True)


@asynccontextmanager
async def _http_client_ctx(client: httpx.AsyncClient | None):
    if client is not None:
        yield client
    else:
        async with httpx.AsyncClient(follow_redirects=True) as created:
            yield created


async def _collect_latest_posts(
    providers: list[ForumProvider],
    translator: Translator | None,
    *,
    auto_translate: bool,
) -> list[ForumPost]:
    """Fetch the single newest post per region (EN and/or JP), enriched and translated."""
    grouped: dict[str, list[ForumPost]] = {}
    for provider in providers:
        try:
            posts = await provider.fetch_list()
        except ProviderError as exc:
            logger.warning("Latest fetch failed for %s: %s", provider.source_key, exc)
            continue
        if not posts:
            continue
        region = "jp" if provider.source_key == "jp_notice" else "en"
        grouped.setdefault(region, []).extend(posts)

    provider_by_key = {p.source_key: p for p in providers}
    results: list[ForumPost] = []
    for region in ("en", "jp"):
        candidates = grouped.get(region)
        if not candidates:
            continue
        newest = max(candidates, key=post_sort_key)
        provider = provider_by_key.get(newest.source_key)
        enriched = await provider.enrich_post(newest) if provider is not None else newest
        if auto_translate and translator is not None and enriched.source_lang != "en":
            enriched = await translator.translate_post(enriched)
        results.append(enriched)
    return results


async def _deliver_or_print(
    http_client: httpx.AsyncClient,
    webhook_url: str,
    payload: dict,
    *,
    dry_run: bool,
) -> None:
    if dry_run:
        print(json.dumps(payload, indent=2, ensure_ascii=False), flush=True)
        return
    await send_webhook_notification(http_client, webhook_url, payload)


async def run_once(
    *,
    test_mode: bool = False,
    latest_mode: bool = False,
    source_filter: str = "all",
    ping_enabled: bool = True,
    dry_run: bool = False,
    env: Mapping[str, str] | None = None,
    client: httpx.AsyncClient | None = None,
) -> int:
    source = os.environ if env is None else env

    missing = missing_webhook_secrets(source, dry_run=dry_run)
    if missing:
        msg = (
            "Missing required secret(s): "
            f"{', '.join(missing)}. Add them under GitHub Repo -> Settings -> "
            "Secrets and variables -> Actions."
        )
        if source.get("GITHUB_EVENT_NAME") == "schedule":
            _emit_github_annotation("warning", msg, source)
            logger.warning("%s", msg)
            return 0
        _emit_github_annotation("error", msg, source)
        logger.error("%s", msg)
        return 1

    try:
        config = WebhookConfig.from_env(source, require_webhook_url=not dry_run)
    except ValueError as exc:
        _emit_github_annotation("error", str(exc), source)
        logger.error("Configuration error: %s", exc)
        return 1

    settings = config.settings
    effective_ping = settings.ping_target if ping_enabled else ""

    if test_mode:
        sample_post = ForumPost(
            source_key="en_news",
            source_label="7DS: Grand Cross • EN News",
            id="test-0",
            url="https://forum.netmarble.com/7ds_en/list/1/1",
            title="[Test] 7DSGC Stalkbot is connected!",
            body=(
                "Test alert from 7DSGC Stalkbot! Notifications for official EN & JP "
                "Netmarble forums (with automatic JP -> EN translation) are ready."
            ),
            category="Test",
            created_at=datetime.now(UTC),
            source_lang="en",
        )
        payload = build_webhook_payload(
            sample_post,
            effective_ping,
            webhook_username=config.webhook_username,
            webhook_avatar_url=config.webhook_avatar_url,
        )
        try:
            async with _http_client_ctx(client) as http_client:
                await _deliver_or_print(
                    http_client, config.webhook_url, payload, dry_run=dry_run
                )
        except WebhookDeliveryError as exc:
            _emit_github_annotation("error", str(exc), source)
            logger.error("%s", exc)
            return 1
        ping_label = normalize_ping_target(effective_ping) or "none"
        logger.info("Sent test webhook alert (ping=%r, dry_run=%s).", ping_label, dry_run)
        return 0

    state = StateStore(settings.state_file)
    try:
        async with _http_client_ctx(client) as http_client:
            providers = create_providers(settings, http_client, source_filter=source_filter)
            if not providers:
                msg = f"No enabled forum sources match --source={source_filter!r}."
                _emit_github_annotation("error", msg, source)
                logger.error("%s", msg)
                return 1

            translator = Translator(
                client=http_client,
                provider=settings.translate_provider,
                deepl_api_key=settings.deepl_api_key,
            )

            if latest_mode:
                latest_posts = await _collect_latest_posts(
                    providers,
                    translator,
                    auto_translate=settings.auto_translate,
                )
                if not latest_posts:
                    msg = f"No posts returned for --source={source_filter!r}."
                    _emit_github_annotation("warning", msg, source)
                    logger.warning("%s", msg)
                    return 1

                ping_label = normalize_ping_target(effective_ping) or "none"
                for idx, post in enumerate(latest_posts):
                    payload = build_webhook_payload(
                        post,
                        effective_ping,
                        webhook_username=config.webhook_username,
                        webhook_avatar_url=config.webhook_avatar_url,
                    )
                    await _deliver_or_print(
                        http_client, config.webhook_url, payload, dry_run=dry_run
                    )
                    logger.info(
                        "Sent latest %s post %s (translated=%s, ping=%r, dry_run=%s).",
                        post.source_key,
                        post.id,
                        post.translated,
                        ping_label,
                        dry_run,
                    )
                    if not dry_run and idx < len(latest_posts) - 1:
                        await asyncio.sleep(1.5)
                return 0

            watcher = ForumWatcher(settings, state, providers, translator=translator)
            result = await watcher.poll(force=True)

            if result.seeded_sources:
                summary = ", ".join(
                    f"{k}={result.seeded_counts.get(k, 0)}" for k in result.seeded_sources
                )
                logger.info("Seeded baseline for source(s): %s.", summary)

            if result.source_errors:
                for key, err in result.source_errors.items():
                    _emit_github_annotation("warning", f"{key}: {err}", source)

            ping_label = normalize_ping_target(settings.ping_target) or "none"
            for idx, post in enumerate(result.posts_to_send):
                payload = build_webhook_payload(
                    post,
                    settings.ping_target,
                    webhook_username=config.webhook_username,
                    webhook_avatar_url=config.webhook_avatar_url,
                )
                await _deliver_or_print(
                    http_client, config.webhook_url, payload, dry_run=dry_run
                )
                watcher.mark_delivered(post)
                logger.info(
                    "Sent alert for %s/%s (translated=%s, ping=%r, dry_run=%s).",
                    post.source_key,
                    post.id,
                    post.translated,
                    ping_label,
                    dry_run,
                )
                if not dry_run and idx < len(result.posts_to_send) - 1:
                    await asyncio.sleep(1.5)

            watcher.finish_poll(result)
            if result.skipped_posts:
                logger.warning(
                    "Skipped %d backlog post(s) due to MAX_POSTS_PER_POLL=%d",
                    len(result.skipped_posts),
                    settings.max_posts_per_poll,
                )
            if not result.posts_to_send and not result.seeded_sources:
                logger.info("No new forum posts across %d source(s).", len(providers))
            return 0

    except ProviderAuthError as exc:
        _emit_github_annotation("error", str(exc), source)
        logger.error("%s", exc)
        return 1
    except (RateLimitError, ProviderError, WebhookDeliveryError) as exc:
        is_routine_gha_poll = (
            not test_mode and not latest_mode and source.get("GITHUB_ACTIONS") == "true"
        )
        if is_routine_gha_poll and exc.transient:
            msg = f"{exc} (transient upstream error; will retry on next poll)"
            _emit_github_annotation("warning", msg, source)
            logger.warning("%s", msg)
            return 0
        _emit_github_annotation("error", str(exc), source)
        logger.error("%s", exc)
        return 1


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run a single EN/JP Netmarble forum -> Discord webhook poll cycle "
            "(for GitHub Actions or cron)."
        )
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Send a sample alert without modifying state.json.",
    )
    parser.add_argument(
        "--latest",
        action="store_true",
        help="Fetch the latest EN and/or JP forum post right now without resetting state.",
    )
    parser.add_argument(
        "--source",
        choices=("all", "en", "jp"),
        default="all",
        help="Restrict check/--latest to 'all', 'en', or 'jp' forums.",
    )
    parser.add_argument(
        "--no-ping",
        action="store_true",
        help="Suppress PING_TARGET when running --test or --latest.",
    )
    parser.add_argument(
        "--test-ping",
        action="store_true",
        help="Backwards-compatible alias forcing --test with PING_TARGET enabled.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print Discord webhook JSON payloads to stdout instead of posting.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = _parse_args(argv)
    configure_logging(os.environ.get("LOG_LEVEL", "INFO"))

    test_mode = bool(args.test or args.test_ping)
    latest_mode = bool(args.latest and not test_mode)
    ping_enabled = True if args.test_ping and not args.no_ping else not args.no_ping

    return asyncio.run(
        run_once(
            test_mode=test_mode,
            latest_mode=latest_mode,
            source_filter=args.source,
            ping_enabled=ping_enabled,
            dry_run=bool(args.dry_run),
        )
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
