from __future__ import annotations

import pytest

from gc_bot.config import Settings, WebhookConfig, missing_webhook_secrets


def test_settings_defaults_from_env() -> None:
    settings = Settings.from_env({"DISCORD_TOKEN": "tok"})
    assert settings.enable_en_news is True
    assert settings.enable_en_dev_notes is True
    assert settings.enable_jp_forum is True
    assert settings.auto_translate is True
    assert settings.translate_provider == "auto"
    assert settings.jp_categories == ()
    assert settings.exclude_community_events is False
    assert settings.max_posts_per_poll == 5
    assert settings.max_post_age_hours == 168


def test_settings_requires_at_least_one_source() -> None:
    with pytest.raises(ValueError, match="At least one forum source"):
        Settings.from_env(
            {
                "DISCORD_TOKEN": "tok",
                "ENABLE_EN_NEWS": "false",
                "ENABLE_EN_DEV_NOTES": "false",
                "ENABLE_JP_FORUM": "false",
            }
        )


def test_settings_validates_jp_categories_and_deepl_key() -> None:
    with pytest.raises(ValueError, match="JP_CATEGORIES"):
        Settings.from_env({"DISCORD_TOKEN": "tok", "JP_CATEGORIES": "1,99"})

    with pytest.raises(ValueError, match="DEEPL_API_KEY"):
        Settings.from_env({"DISCORD_TOKEN": "tok", "TRANSLATE_PROVIDER": "deepl"})

    ok = Settings.from_env(
        {
            "DISCORD_TOKEN": "tok",
            "JP_CATEGORIES": "1, 3, 5, 3",
            "TRANSLATE_PROVIDER": "deepl",
            "DEEPL_API_KEY": "secret:fx",
        }
    )
    assert ok.jp_categories == ("1", "3", "5")
    assert ok.deepl_api_key == "secret:fx"


def test_settings_validates_numeric_bounds() -> None:
    with pytest.raises(ValueError, match="POLL_INTERVAL_SECONDS"):
        Settings.from_env({"DISCORD_TOKEN": "tok", "POLL_INTERVAL_SECONDS": "10"})
    with pytest.raises(ValueError, match="MAX_POSTS_PER_POLL"):
        Settings.from_env({"DISCORD_TOKEN": "tok", "MAX_POSTS_PER_POLL": "0"})
    with pytest.raises(ValueError, match="MAX_POST_AGE_HOURS"):
        Settings.from_env({"DISCORD_TOKEN": "tok", "MAX_POST_AGE_HOURS": "-1"})


def test_webhook_config_and_missing_secrets() -> None:
    assert missing_webhook_secrets({}) == ["DISCORD_WEBHOOK_URL"]
    assert missing_webhook_secrets({}, dry_run=True) == []
    assert missing_webhook_secrets({"TRANSLATE_PROVIDER": "deepl"}, dry_run=True) == [
        "DEEPL_API_KEY"
    ]

    cfg = WebhookConfig.from_env(
        {
            "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/1/abc",
            "WEBHOOK_USERNAME": "Custom Alerts",
            "WEBHOOK_AVATAR_URL": "none",
            "PING_TARGET": "1234567890",
        }
    )
    assert cfg.webhook_username == "Custom Alerts"
    assert cfg.webhook_avatar_url is None
    assert cfg.settings.ping_target == "1234567890"

    dry_cfg = WebhookConfig.from_env({}, require_webhook_url=False)
    assert dry_cfg.webhook_url == ""
