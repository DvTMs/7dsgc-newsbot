from __future__ import annotations

from datetime import UTC, datetime

from gc_bot.formatter import build_allowed_mentions, build_notification
from gc_bot.models import ForumPost
from gc_bot.text_utils import EN_DEV_NOTES_COLOR, EN_NEWS_COLOR, JP_FORUM_COLOR


def test_build_allowed_mentions_strict_modes() -> None:
    everyone = build_allowed_mentions("@everyone")
    assert everyone.everyone is True
    assert everyone.users is False
    assert everyone.roles is False

    role = build_allowed_mentions("123456789012345678")
    assert role.everyone is False
    assert role.roles and role.roles[0].id == 123456789012345678

    user = build_allowed_mentions("<@987654321>")
    assert user.users and user.users[0].id == 987654321

    none_m = build_allowed_mentions("none")
    assert none_m.everyone is False
    assert none_m.roles is False
    assert none_m.users is False


def test_build_notification_colors_and_jp_translation_fields() -> None:
    ts = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    en_post = ForumPost(
        source_key="en_news",
        source_label="7DS: Grand Cross • EN News",
        id="321694",
        url="https://forum.netmarble.com/7ds_en/view/1/321694",
        title="[Update] 12/22 Notice",
        body="Check @everyone for details.",
        category="Update",
        created_at=ts,
        source_lang="en",
    )
    en_payload = build_notification(en_post, "111222333")
    assert en_payload.content.startswith("<@&111222333> ")
    assert en_payload.embed.color.value == EN_NEWS_COLOR
    assert "@\u200beveryone" in (en_payload.embed.description or "")

    dev_post = ForumPost(
        source_key="en_dev_notes",
        source_label="7DS: Grand Cross • EN Dev Notes",
        id="321675",
        url="https://forum.netmarble.com/7ds_en/view/214/321675",
        title="[EN] [Dev Notes] 12/18",
        category="Dev Notes",
        source_lang="en",
    )
    assert build_notification(dev_post, "none").embed.color.value == EN_DEV_NOTES_COLOR

    jp_post = ForumPost(
        source_key="jp_notice",
        source_label="7DS: Grand Cross • JP Forum",
        id="14921",
        url="https://7taizai.netmarble.jp/notice/view/14921",
        title="New Character [Covenant of the Sun] Mael & Escanor",
        body="A new UR hero arrives.",
        category="Update",
        created_at=ts,
        image_url="https://7taizai.netmarble.jp/file/news/a.jpg",
        source_lang="ja",
        original_title="12/23(水)新キャラ[【太陽の盟約】マエル＆エスカノール]",
        translated=True,
        translator_used="google_chrome_t",
    )
    jp_payload = build_notification(jp_post, "@everyone")
    assert "Translated" in jp_payload.content
    assert jp_payload.embed.color.value == JP_FORUM_COLOR
    field_map = {f.name: f.value for f in jp_payload.embed.fields}
    assert field_map["Region"] == "Japan (JP → EN)"
    assert "マエル＆エスカノール" in field_map["Original Title (JP)"]
    assert "google_chrome_t" in (jp_payload.embed.footer.text or "")
