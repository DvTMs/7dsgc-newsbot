from __future__ import annotations

from dataclasses import dataclass

import discord

from gc_bot.models import ForumPost
from gc_bot.text_utils import (
    MAX_EMBED_DESCRIPTION,
    MAX_EMBED_TITLE,
    ROLE_MENTION_RE,
    USER_MENTION_RE,
    format_post_content,
    normalize_ping_target,
    sanitize_body_mentions,
    source_accent_color,
    truncate_text,
)
from gc_bot.webhook import (
    _BOARD_URLS,
    build_embed_author_name,
    build_embed_fields,
    build_embed_footer_text,
)

__all__ = [
    "NotificationPayload",
    "build_allowed_mentions",
    "build_notification",
    "normalize_ping_target",
]


@dataclass(frozen=True)
class NotificationPayload:
    """Discord bot message payload produced for a single ForumPost."""

    content: str
    embed: discord.Embed
    allowed_mentions: discord.AllowedMentions


def build_allowed_mentions(ping_target: str) -> discord.AllowedMentions:
    """Build strict Discord AllowedMentions matching the configured ping target."""
    normalized = normalize_ping_target(ping_target)
    if normalized in {"@everyone", "@here"}:
        return discord.AllowedMentions(everyone=True, users=False, roles=False)
    if ROLE_MENTION_RE.fullmatch(normalized):
        role_id = int(normalized[3:-1])
        return discord.AllowedMentions(
            everyone=False, users=False, roles=[discord.Object(id=role_id)]
        )
    if USER_MENTION_RE.fullmatch(normalized):
        user_id = int(normalized[2:-1].lstrip("!"))
        return discord.AllowedMentions(
            everyone=False, users=[discord.Object(id=user_id)], roles=False
        )
    return discord.AllowedMentions.none()


def build_notification(post: ForumPost, ping_target: str) -> NotificationPayload:
    """Format a ForumPost into a discord.py message with strict AllowedMentions and embed."""
    normalized_ping = normalize_ping_target(ping_target)
    allowed_mentions = build_allowed_mentions(normalized_ping)
    content = format_post_content(post, normalized_ping)

    description = (
        truncate_text(sanitize_body_mentions(post.body).strip(), limit=MAX_EMBED_DESCRIPTION)
        if post.body
        else None
    )
    embed = discord.Embed(
        title=truncate_text(sanitize_body_mentions(post.title), limit=MAX_EMBED_TITLE),
        url=post.url,
        description=description,
        color=source_accent_color(post.source_key),
        timestamp=post.created_at,
    )
    embed.set_author(
        name=build_embed_author_name(post),
        url=_BOARD_URLS.get(post.source_key, post.url),
    )
    for field in build_embed_fields(post):
        embed.add_field(
            name=field["name"],
            value=field["value"],
            inline=bool(field.get("inline", False)),
        )
    if post.image_url:
        embed.set_image(url=post.image_url)
    embed.set_footer(text=build_embed_footer_text(post))

    return NotificationPayload(
        content=content,
        embed=embed,
        allowed_mentions=allowed_mentions,
    )
