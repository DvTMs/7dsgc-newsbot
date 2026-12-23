from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

import webhook_runner
from gc_bot.models import ForumPost
from gc_bot.webhook import (
    WebhookDeliveryError,
    build_webhook_allowed_mentions,
    build_webhook_payload,
    send_webhook_notification,
)


def test_webhook_allowed_mentions() -> None:
    assert build_webhook_allowed_mentions("@everyone") == {"parse": ["everyone"]}
    assert build_webhook_allowed_mentions("@here") == {"parse": ["everyone"]}
    assert build_webhook_allowed_mentions("12345") == {"parse": [], "roles": ["12345"]}
    assert build_webhook_allowed_mentions("<@&12345>") == {"parse": [], "roles": ["12345"]}
    assert build_webhook_allowed_mentions("<@!999>") == {"parse": [], "users": ["999"]}
    assert build_webhook_allowed_mentions("none") == {"parse": []}


def test_webhook_payload_jp_fallback_when_untranslated() -> None:
    post = ForumPost(
        source_key="jp_notice",
        source_label="7DS: Grand Cross • JP Forum",
        id="14930",
        url="https://7taizai.netmarble.jp/notice/view/14930",
        title="更新データ適用のお知らせ",
        body="再ログインしてください。",
        category="Maintenance",
        created_at=datetime(2026, 12, 23, 4, 45, tzinfo=UTC),
        source_lang="ja",
        translated=False,
    )
    payload = build_webhook_payload(post, "12345", webhook_username="7DSGC Alerts")
    assert payload["username"] == "7DSGC Alerts"
    assert payload["allowed_mentions"] == {"parse": [], "roles": ["12345"]}
    embed = payload["embeds"][0]
    assert "Auto-translation unavailable" in embed["footer"]["text"]
    assert embed["timestamp"] == "2026-12-23T04:45:00+00:00"


async def test_send_webhook_retries_429_and_503() -> None:
    attempts = 0
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, json={"retry_after": 1.0})
        if attempts == 2:
            return httpx.Response(503)
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await send_webhook_notification(
            client,
            "https://discord.com/api/webhooks/1/secret",
            {"content": "hello"},
            sleep=fake_sleep,
        )
    assert attempts == 3
    assert len(sleeps) == 2


async def test_send_webhook_rejects_invalid_url() -> None:
    async with httpx.AsyncClient() as client:
        with pytest.raises(WebhookDeliveryError, match="discord.com"):
            await send_webhook_notification(
                client,
                "https://evil.example.com/api/webhooks/1/token",
                {"content": "x"},
            )


async def test_webhook_runner_dry_run_test_alert(capsys: pytest.CaptureFixture[str]) -> None:
    code = await webhook_runner.run_once(
        test_mode=True,
        ping_enabled=False,
        dry_run=True,
        env={},
    )
    assert code == 0
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed["allowed_mentions"] == {"parse": []}
    assert parsed["embeds"][0]["title"] == "[Test] 7DSGC Stalkbot is connected!"
