from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from gc_bot.models import ProviderError, RateLimitError
from gc_bot.providers.netmarble_en import NetmarbleEnProvider
from gc_bot.providers.netmarble_jp import NetmarbleJpProvider, parse_jp_viewtime
from gc_bot.text_utils import is_community_contest, is_english_dev_note


def test_is_english_dev_note_filters_multilingual_posts() -> None:
    assert is_english_dev_note("[EN] [Dev Notes] 12/18") is True
    assert is_english_dev_note("[Dev Notes] 11/25") is True
    assert is_english_dev_note("[FR] [Note des devs] 19/12") is False
    assert is_english_dev_note("[TH] สารจากผู้พัฒนาวันที่ 19/12") is False
    assert is_english_dev_note("[第97弾]開発チームKOO Pからのメッセージ") is False
    assert is_english_dev_note("[KR] 개발자 노트") is False
    assert is_english_dev_note("개발자 노트 12/18") is False


def test_is_community_contest_detection() -> None:
    assert is_community_contest("[Event] Holiday Screenshot Posting Event!") is True
    assert is_community_contest("[Discord] How Will You Spend the Holidays? Voting Event!") is True
    assert is_community_contest("[公式X]ニューイヤーフェス2027記念リポストキャンペーン") is True
    assert is_community_contest("[Update] 12/22 Maintenance & Event Notice") is False
    assert is_community_contest("[Draw] New Hero Draw Notice - Mael & Escanor") is False
    assert is_community_contest("[第99弾]開発チームからのメッセージ") is False


def test_parse_jp_viewtime_converts_jst_to_utc() -> None:
    dt = parse_jp_viewtime("12.22.2026 9:00:00 PM")
    assert dt == datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)
    assert parse_jp_viewtime("2026.12.23") == datetime(2026, 12, 22, 15, 0, 0, tzinfo=UTC)
    assert parse_jp_viewtime("not-a-date") is None


async def test_netmarble_en_provider_merges_lists_unescapes_and_enriches() -> None:
    list_payload = {
        "code": 0,
        "articleList": [
            {
                "id": 321694,
                "menuSeq": 1,
                "title": "[Update] 12/22 Maintenance &amp; Event Notice",
                "regDate": 1797940821000,
                "nickname": "Gold",
                "thumbnailUrl": "",
            }
        ],
        "recommendList": [
            {
                "id": 321694,  # duplicate should be deduped
                "menuSeq": 1,
                "title": "[Update] 12/22 Maintenance &amp; Event Notice",
                "regDate": 1797940821000,
                "nickname": "Gold",
                "thumbnailUrl": "",
            },
            {
                "id": 321525,
                "menuSeq": 1,
                "title": "[Known Issue] December&nbsp;&lt;Updated&gt;",
                "regDate": 1796169600000,
                "nickname": "Gold",
                "thumbnailUrl": "https://hedwig-cf.netmarble.com/thumb.jpg",
            },
        ],
    }
    detail_payload = {
        "code": 0,
        "article": {
            "id": 321694,
            "title": "[Update] 12/22 Maintenance &amp; Event Notice",
            "regDate": 1797940821000,
            "nickname": "Gold",
            "thumbnailUrl": "",
            "content": (
                "<p>Greetings, Knights!</p>"
                "<p>This is [The Seven Deadly Sins: GRAND CROSS] CM Gold!</p>"
                "<p>New hero &amp; events arrive after maintenance.</p>"
                '<img src="/images/banner.png" />'
            ),
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if "/article/list" in request.url.path:
            return httpx.Response(200, json=list_payload)
        if "/article/321694" in request.url.path:
            return httpx.Response(200, json=detail_payload)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = NetmarbleEnProvider(
            client=client,
            menu_seq=1,
            source_key="en_news",
            source_label="7DS: Grand Cross • EN News",
        )
        posts = await provider.fetch_list()
        assert [p.id for p in posts] == ["321694", "321525"]
        assert posts[0].title == "[Update] 12/22 Maintenance & Event Notice"
        assert posts[0].category == "Update"
        assert posts[1].title == "[Known Issue] December <Updated>"
        assert posts[1].is_pinned is True

        enriched = await provider.enrich_post(posts[0])
        assert enriched.body == "New hero & events arrive after maintenance."
        assert enriched.image_url == "https://forum.netmarble.com/images/banner.png"


async def test_netmarble_en_dev_notes_filters_non_english() -> None:
    payload = {
        "code": 0,
        "articleList": [
            {"id": 1, "menuSeq": 214, "title": "[TH] สารจากผู้พัฒนาวันที่ 19/12", "regDate": 1000},
            {"id": 2, "menuSeq": 214, "title": "[FR] [Note des devs] 19/12", "regDate": 2000},
            {"id": 3, "menuSeq": 214, "title": "[EN] [Dev Notes] 12/18", "regDate": 3000},
            {"id": 4, "menuSeq": 214, "title": "[第97弾]開発チームメッセージ", "regDate": 4000},
        ],
        "recommendList": [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = NetmarbleEnProvider(
            client=client,
            menu_seq=214,
            source_key="en_dev_notes",
            source_label="7DS: Grand Cross • EN Dev Notes",
            english_only_filter=True,
        )
        posts = await provider.fetch_list()
        assert [p.id for p in posts] == ["3"]


async def test_netmarble_jp_provider_fetches_both_pages_filters_and_enriches() -> None:
    page1 = {
        "list": [
            {
                "seq": "14921",
                "title": "12/23(水)新キャラ案内",
                "viewtime": "12.22.2026 9:00:00 PM",
                "category": "3",
                "topyn": "Y",
                "imgurl": "/file/news/a.jpg",
            },
            {
                "seq": "14928",
                "title": "[公式X]リポストキャンペーン",
                "viewtime": "12.23.2026 11:42:00 AM",
                "category": "2",
                "topyn": "N",
                "imgurl": "",
            },
        ]
    }
    page2 = {
        "list": [
            {
                "seq": "14921",  # duplicate across pages
                "title": "12/23(水)新キャラ案内",
                "viewtime": "12.22.2026 9:00:00 PM",
                "category": "3",
                "topyn": "Y",
                "imgurl": "/file/news/a.jpg",
            },
            {
                "seq": "14922",
                "title": "[第99弾]開発チームからのメッセージ",
                "viewtime": "12.19.2026 12:00:00 PM",
                "category": "5",
                "topyn": "N",
                "imgurl": "",
            },
        ]
    }
    detail_html = """
    <html><body>
      <div class="cont">
        <p>いつも『七つの大罪～光と闇の交戦～』をプレイしていただき、ありがとうございます。</p>
        <p>『七つの大罪～光と闇の交戦～』(以下、『グラクロ』)運営チームです。</p>
        <p>新URキャラ【太陽の盟約】マエル＆エスカノールが登場します！</p>
        <img src="/file/imgs/hero.png" />
      </div>
      <div class="btn">back</div>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if "page=1" in str(request.url):
            return httpx.Response(200, text=json.dumps(page1))
        if "page=2" in str(request.url):
            return httpx.Response(200, text=json.dumps(page2))
        if "/notice/view/14922" in str(request.url):
            return httpx.Response(200, text=detail_html)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = NetmarbleJpProvider(client=client, categories=("3", "5"))
        posts = await provider.fetch_list()
        assert [p.id for p in posts] == ["14921", "14922"]
        assert posts[0].image_url == "https://7taizai.netmarble.jp/file/news/a.jpg"
        assert posts[0].category == "Update"
        assert posts[0].created_at == datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)
        assert posts[1].category == "Dev Notes / Misc"

        enriched = await provider.enrich_post(posts[1])
        assert enriched.body == "新URキャラ【太陽の盟約】マエル＆エスカノールが登場します！"
        assert enriched.image_url == "https://7taizai.netmarble.jp/file/imgs/hero.png"


async def test_provider_raises_rate_limit_and_error() -> None:
    def handler_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "12"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_429)) as client:
        en = NetmarbleEnProvider(
            client=client,
            menu_seq=1,
            source_key="en_news",
            source_label="EN",
        )
        with pytest.raises(RateLimitError) as exc:
            await en.fetch_list()
        assert exc.value.retry_after == 12.0

    def handler_500(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_500)) as client:
        jp = NetmarbleJpProvider(client=client)
        with pytest.raises(ProviderError):
            await jp.fetch_list()
