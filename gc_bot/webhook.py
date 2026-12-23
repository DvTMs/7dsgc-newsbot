from __future__ import annotations

import asyncio
from datetime import UTC
from typing import Any
from urllib.parse import urlsplit

import httpx

from gc_bot.models import ForumPost
from gc_bot.text_utils import (
    MAX_EMBED_DESCRIPTION,
    MAX_EMBED_TITLE,
    MAX_FIELD_VALUE,
    ROLE_MENTION_RE,
    USER_MENTION_RE,
    format_post_content,
    normalize_ping_target,
    resolve_webhook_avatar,
    sanitize_body_mentions,
    source_accent_color,
    truncate_text,
)

_ALLOWED_WEBHOOK_HOSTS = frozenset(
    {
        "discord.com",
        "discordapp.com",
        "ptb.discord.com",
        "canary.discord.com",
    }
)
_RETRYABLE_WEBHOOK_STATUSES = frozenset({500, 502, 503, 504})
_BOARD_URLS = {
    "en_news": "https://forum.netmarble.com/7ds_en/list/1/1",
    "en_dev_notes": "https://forum.netmarble.com/7ds_en/list/214/1",
    "jp_notice": "https://7taizai.netmarble.jp/notice/",
}


class WebhookDeliveryError(Exception):
    """Raised when delivering a message to a Discord webhook fails."""

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


def build_webhook_allowed_mentions(ping_target: str) -> dict[str, list[str]]:
    """Build strict Discord webhook allowed_mentions JSON matching the ping target."""
    normalized = normalize_ping_target(ping_target)
    if normalized in {"@everyone", "@here"}:
        return {"parse": ["everyone"]}
    if ROLE_MENTION_RE.fullmatch(normalized):
        return {"parse": [], "roles": [normalized[3:-1]]}
    if USER_MENTION_RE.fullmatch(normalized):
        return {"parse": [], "users": [normalized[2:-1].lstrip("!")]}
    return {"parse": []}


def build_embed_footer_text(post: ForumPost) -> str:
    """Build a concise footer describing the source forum and translation status."""
    if post.source_key == "jp_notice":
        if post.translated:
            backend = post.translator_used or "auto"
            return f"JP Netmarble Forum • Auto-translated to EN ({backend}) • 7DSGC Stalkbot"
        if post.source_lang != "en":
            return "JP Netmarble Forum • Auto-translation unavailable • 7DSGC Stalkbot"
        return "JP Netmarble Forum • 7DSGC Stalkbot"
    return "EN Netmarble Forum • 7DSGC Stalkbot"


def build_embed_author_name(post: ForumPost) -> str:
    """Build embed author header label."""
    if post.source_key == "jp_notice":
        return (
            "7DS: Grand Cross • JP Forum (Translated)"
            if post.translated
            else "7DS: Grand Cross • JP Forum"
        )
    if post.source_key == "en_dev_notes":
        return "7DS: Grand Cross • EN Dev Notes"
    return "7DS: Grand Cross • EN News"


def build_embed_fields(post: ForumPost) -> list[dict[str, Any]]:
    """Build structured embed fields (Category, Region, optional Original Title (JP))."""
    fields: list[dict[str, Any]] = []
    if post.category:
        fields.append(
            {
                "name": "Category",
                "value": truncate_text(post.category, limit=MAX_FIELD_VALUE),
                "inline": True,
            }
        )
    region = "Japan (JP → EN)" if post.source_key == "jp_notice" else "Global (EN)"
    fields.append({"name": "Region", "value": region, "inline": True})

    if post.translated and post.original_title:
        fields.append(
            {
                "name": "Original Title (JP)",
                "value": truncate_text(
                    sanitize_body_mentions(post.original_title),
                    limit=MAX_FIELD_VALUE,
                ),
                "inline": False,
            }
        )
    return fields


def build_webhook_payload(
    post: ForumPost,
    ping_target: str,
    *,
    webhook_username: str | None = "7DSGC Alerts",
    webhook_avatar_url: str | None = None,
) -> dict[str, Any]:
    """Format a ForumPost as a Discord webhook JSON payload."""
    normalized_ping = normalize_ping_target(ping_target)
    allowed_mentions = build_webhook_allowed_mentions(normalized_ping)

    payload: dict[str, Any] = {
        "content": format_post_content(post, normalized_ping),
        "allowed_mentions": allowed_mentions,
    }
    if webhook_username and webhook_username.strip():
        payload["username"] = webhook_username.strip()

    resolved_avatar = resolve_webhook_avatar(webhook_avatar_url)
    if resolved_avatar:
        payload["avatar_url"] = resolved_avatar

    embed: dict[str, Any] = {
        "title": truncate_text(sanitize_body_mentions(post.title), limit=MAX_EMBED_TITLE),
        "url": post.url,
        "color": source_accent_color(post.source_key),
        "author": {
            "name": build_embed_author_name(post),
            "url": _BOARD_URLS.get(post.source_key, post.url),
        },
        "fields": build_embed_fields(post),
        "footer": {"text": build_embed_footer_text(post)},
    }

    if post.body:
        embed["description"] = truncate_text(
            sanitize_body_mentions(post.body).strip(),
            limit=MAX_EMBED_DESCRIPTION,
        )
    if post.image_url:
        embed["image"] = {"url": post.image_url}
    if post.created_at is not None:
        embed["timestamp"] = post.created_at.astimezone(UTC).isoformat()

    payload["embeds"] = [embed]
    return payload


def validate_webhook_url(webhook_url: str) -> str:
    """Validate that webhook_url targets an official Discord webhook HTTPS endpoint."""
    cleaned = webhook_url.strip()
    parts = urlsplit(cleaned)
    if parts.scheme != "https" or parts.hostname not in _ALLOWED_WEBHOOK_HOSTS:
        raise WebhookDeliveryError(
            "DISCORD_WEBHOOK_URL must be an https://discord.com/api/webhooks/... URL",
            transient=False,
        )
    if not parts.path.startswith("/api/webhooks/"):
        raise WebhookDeliveryError(
            "DISCORD_WEBHOOK_URL path must start with /api/webhooks/",
            transient=False,
        )
    return cleaned


async def send_webhook_notification(
    client: httpx.AsyncClient,
    webhook_url: str,
    payload: dict[str, Any],
    *,
    max_attempts: int = 4,
    sleep: Any = asyncio.sleep,
) -> None:
    """Send payload to Discord webhook with HTTP 429 and 5xx backoff retries."""
    url = validate_webhook_url(webhook_url)
    last_error: str | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            response = await client.post(url, json=payload, timeout=15.0)
        except httpx.HTTPError as exc:
            last_error = f"Discord webhook network error: {exc}"
            if attempt < max_attempts:
                await sleep(min(10.0, float(2 ** (attempt - 1))))
                continue
            raise WebhookDeliveryError(last_error, transient=True) from exc

        if response.status_code in {200, 204}:
            return

        if response.status_code == 429:
            retry_after = 2.0
            try:
                body = response.json()
                retry_after = float(body.get("retry_after", retry_after))
            except (ValueError, TypeError, AttributeError):
                raw_header = response.headers.get("Retry-After")
                if raw_header:
                    try:
                        retry_after = float(raw_header)
                    except ValueError:
                        pass
            last_error = f"Discord webhook rate limited (HTTP 429, retry_after={retry_after}s)"
            if attempt < max_attempts:
                await sleep(min(30.0, max(0.5, retry_after)))
                continue
            raise WebhookDeliveryError(last_error, transient=True)

        if response.status_code in _RETRYABLE_WEBHOOK_STATUSES:
            last_error = f"Discord webhook server error (HTTP {response.status_code})"
            if attempt < max_attempts:
                await sleep(min(10.0, float(2 ** (attempt - 1))))
                continue
            raise WebhookDeliveryError(last_error, transient=True)

        raise WebhookDeliveryError(
            f"Discord webhook rejected payload (HTTP {response.status_code}): "
            f"{response.text[:300]}",
            transient=False,
        )

    raise WebhookDeliveryError(last_error or "Discord webhook delivery failed", transient=True)
