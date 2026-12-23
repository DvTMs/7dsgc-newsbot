from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

VALID_TRANSLATE_PROVIDERS = frozenset({"auto", "google", "deepl", "none"})
JP_CATEGORY_MAP: dict[str, str] = {
    "1": "News",
    "2": "Event",
    "3": "Update",
    "4": "Maintenance",
    "5": "Dev Notes / Misc",
    "6": "Bug / Known Issues",
    "7": "Shop",
}


def _parse_bool(raw: str | None, *, default: bool, name: str) -> bool:
    if raw is None or not raw.strip():
        return default
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes", "y", "on"}:
        return True
    if lowered in {"0", "false", "no", "n", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean, got {raw!r}")


def _parse_optional_int(raw: str | None, *, name: str) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be a valid integer, got {raw!r}") from exc


def _parse_int(raw: str | None, *, default: int, name: str) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def _optional_str(raw: str | None) -> str | None:
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped if stripped else None


def _parse_csv_tuple(raw: str | None) -> tuple[str, ...]:
    if raw is None or not raw.strip():
        return ()
    items: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            items.append(cleaned)
    return tuple(items)


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment variables."""

    discord_token: str = ""
    discord_channel_id: int | None = None
    discord_guild_id: int | None = None
    enable_en_news: bool = True
    enable_en_dev_notes: bool = True
    enable_jp_forum: bool = True
    jp_categories: tuple[str, ...] = ()
    exclude_community_events: bool = False
    auto_translate: bool = True
    translate_provider: str = "auto"
    deepl_api_key: str | None = None
    poll_interval_seconds: int = 300
    ping_target: str = "none"
    max_posts_per_poll: int = 5
    max_post_age_hours: int = 168
    state_file: Path = Path("data/state.json")
    log_level: str = "INFO"

    def validate(self, *, require_discord_token: bool = True) -> None:
        """Validate required tokens, enabled sources, ranges, and translator options."""
        if require_discord_token and (not self.discord_token or not self.discord_token.strip()):
            raise ValueError("DISCORD_TOKEN is required and cannot be empty")
        if not (self.enable_en_news or self.enable_en_dev_notes or self.enable_jp_forum):
            raise ValueError(
                "At least one forum source must be enabled "
                "(ENABLE_EN_NEWS, ENABLE_EN_DEV_NOTES, or ENABLE_JP_FORUM)"
            )
        invalid_cats = [c for c in self.jp_categories if c not in JP_CATEGORY_MAP]
        if invalid_cats:
            allowed = ", ".join(sorted(JP_CATEGORY_MAP))
            raise ValueError(
                f"JP_CATEGORIES contains unknown code(s) {invalid_cats}; allowed: {allowed}"
            )
        if self.translate_provider not in VALID_TRANSLATE_PROVIDERS:
            allowed = ", ".join(sorted(VALID_TRANSLATE_PROVIDERS))
            raise ValueError(
                f"TRANSLATE_PROVIDER must be one of ({allowed}), got {self.translate_provider!r}"
            )
        if self.translate_provider == "deepl" and not self.deepl_api_key:
            raise ValueError("DEEPL_API_KEY is required when TRANSLATE_PROVIDER=deepl")
        if self.poll_interval_seconds < 30:
            raise ValueError(
                "POLL_INTERVAL_SECONDS must be at least 30 seconds, "
                f"got {self.poll_interval_seconds}"
            )
        if self.max_posts_per_poll < 1:
            raise ValueError(
                f"MAX_POSTS_PER_POLL must be at least 1, got {self.max_posts_per_poll}"
            )
        if self.max_post_age_hours < 0:
            raise ValueError(
                f"MAX_POST_AGE_HOURS must be 0 or positive, got {self.max_post_age_hours}"
            )

    @classmethod
    def _build_from_env(cls, source: Mapping[str, str], *, discord_token: str) -> Settings:
        discord_channel_id = _parse_optional_int(
            source.get("DISCORD_CHANNEL_ID"), name="DISCORD_CHANNEL_ID"
        )
        discord_guild_id = _parse_optional_int(
            source.get("DISCORD_GUILD_ID"), name="DISCORD_GUILD_ID"
        )
        enable_en_news = _parse_bool(
            source.get("ENABLE_EN_NEWS"), default=True, name="ENABLE_EN_NEWS"
        )
        enable_en_dev_notes = _parse_bool(
            source.get("ENABLE_EN_DEV_NOTES"), default=True, name="ENABLE_EN_DEV_NOTES"
        )
        enable_jp_forum = _parse_bool(
            source.get("ENABLE_JP_FORUM"), default=True, name="ENABLE_JP_FORUM"
        )
        jp_categories = _parse_csv_tuple(source.get("JP_CATEGORIES"))
        exclude_community_events = _parse_bool(
            source.get("EXCLUDE_COMMUNITY_EVENTS"),
            default=False,
            name="EXCLUDE_COMMUNITY_EVENTS",
        )
        auto_translate = _parse_bool(
            source.get("AUTO_TRANSLATE"), default=True, name="AUTO_TRANSLATE"
        )
        translate_provider = (_optional_str(source.get("TRANSLATE_PROVIDER")) or "auto").lower()
        deepl_api_key = _optional_str(source.get("DEEPL_API_KEY"))

        poll_interval_seconds = _parse_int(
            source.get("POLL_INTERVAL_SECONDS"), default=300, name="POLL_INTERVAL_SECONDS"
        )
        raw_ping = source.get("PING_TARGET")
        ping_target = "none" if raw_ping is None or not raw_ping.strip() else raw_ping.strip()

        max_posts_per_poll = _parse_int(
            source.get("MAX_POSTS_PER_POLL"), default=5, name="MAX_POSTS_PER_POLL"
        )
        max_post_age_hours = _parse_int(
            source.get("MAX_POST_AGE_HOURS"), default=168, name="MAX_POST_AGE_HOURS"
        )
        raw_state_file = _optional_str(source.get("STATE_FILE")) or "data/state.json"
        log_level = (_optional_str(source.get("LOG_LEVEL")) or "INFO").upper()

        return cls(
            discord_token=discord_token,
            discord_channel_id=discord_channel_id,
            discord_guild_id=discord_guild_id,
            enable_en_news=enable_en_news,
            enable_en_dev_notes=enable_en_dev_notes,
            enable_jp_forum=enable_jp_forum,
            jp_categories=jp_categories,
            exclude_community_events=exclude_community_events,
            auto_translate=auto_translate,
            translate_provider=translate_provider,
            deepl_api_key=deepl_api_key,
            poll_interval_seconds=poll_interval_seconds,
            ping_target=ping_target,
            max_posts_per_poll=max_posts_per_poll,
            max_post_age_hours=max_post_age_hours,
            state_file=Path(raw_state_file),
            log_level=log_level,
        )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Load and validate full Discord bot settings from environment."""
        source = os.environ if env is None else env
        discord_token = (source.get("DISCORD_TOKEN") or "").strip()
        settings = cls._build_from_env(source, discord_token=discord_token)
        settings.validate(require_discord_token=True)
        return settings


def missing_webhook_secrets(env: Mapping[str, str], *, dry_run: bool = False) -> list[str]:
    """Return human-readable names of required webhook-mode secrets missing from env."""
    missing: list[str] = []
    if not dry_run and not _optional_str(env.get("DISCORD_WEBHOOK_URL")):
        missing.append("DISCORD_WEBHOOK_URL")
    provider = (_optional_str(env.get("TRANSLATE_PROVIDER")) or "auto").lower()
    if provider == "deepl" and not _optional_str(env.get("DEEPL_API_KEY")):
        missing.append("DEEPL_API_KEY")
    return missing


@dataclass(frozen=True)
class WebhookConfig:
    """Configuration for one-shot Discord webhook execution (GitHub Actions / cron)."""

    webhook_url: str
    webhook_username: str
    settings: Settings
    webhook_avatar_url: str | None = None

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        require_webhook_url: bool = True,
    ) -> WebhookConfig:
        """Load and validate webhook runner configuration from environment."""
        source = os.environ if env is None else env
        webhook_url = (_optional_str(source.get("DISCORD_WEBHOOK_URL")) or "").strip()
        if require_webhook_url and not webhook_url:
            raise ValueError("DISCORD_WEBHOOK_URL is required and cannot be empty")
        webhook_username = _optional_str(source.get("WEBHOOK_USERNAME")) or "7DSGC Alerts"
        raw_avatar = _optional_str(source.get("WEBHOOK_AVATAR_URL"))
        webhook_avatar_url = (
            None
            if not raw_avatar or raw_avatar.lower() in {"none", "off", "default"}
            else raw_avatar
        )
        settings = Settings._build_from_env(source, discord_token="")
        settings.validate(require_discord_token=False)
        return cls(
            webhook_url=webhook_url,
            webhook_username=webhook_username,
            settings=settings,
            webhook_avatar_url=webhook_avatar_url,
        )
