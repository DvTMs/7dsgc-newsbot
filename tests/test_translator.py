from __future__ import annotations

import json

import httpx

from gc_bot.models import ForumPost
from gc_bot.translator import Translator, split_text_chunks


def _sample_jp_post() -> ForumPost:
    return ForumPost(
        source_key="jp_notice",
        source_label="7DS: Grand Cross • JP Forum",
        id="14921",
        url="https://7taizai.netmarble.jp/notice/view/14921",
        title="12/23(水)新キャラ案内",
        body="新URキャラが登場します。",
        category="Update",
        source_lang="ja",
    )


def test_split_text_chunks_respects_boundaries() -> None:
    text = "段落1です。\n\n段落2です。\n\n段落3です。"
    chunks = split_text_chunks(text, max_chars=12)
    assert len(chunks) >= 2
    assert all(len(c) <= 12 for c in chunks)
    assert "段落1" in chunks[0]
    assert "段落3" in chunks[-1]


async def test_translator_deepl_free_vs_pro_routing() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"translations": [{"text": f"EN:{t}"} for t in body["text"]]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        free = Translator(client=client, provider="deepl", deepl_api_key="abc:fx")
        post = await free.translate_post(_sample_jp_post())
        assert post.translated is True
        assert post.translator_used == "deepl"
        assert post.title == "EN:12/23(水)新キャラ案内"
        assert post.body == "EN:新URキャラが登場します。"
        assert post.original_title == "12/23(水)新キャラ案内"
        assert seen_urls[-1] == "https://api-free.deepl.com/v2/translate"

        pro = Translator(client=client, provider="deepl", deepl_api_key="pro-key-123")
        await pro.translate_post(_sample_jp_post())
        assert seen_urls[-1] == "https://api.deepl.com/v2/translate"


async def test_translator_keyless_failover_google_chrome_to_at() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "clients5.google.com/translate_a/t" in url:
            return httpx.Response(429)
        if "translate.googleapis.com/translate_a/single" in url:
            return httpx.Response(200, json=[[["Translated segment", "raw"]]])
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        tr = Translator(client=client, provider="auto")
        post = await tr.translate_post(_sample_jp_post())
        assert post.translated is True
        assert post.translator_used == "google_at_single"
        assert post.title == "Translated segment"
        assert post.body == "Translated segment"
        assert any("clients5.google.com/translate_a/t" in c for c in calls)


async def test_translator_graceful_fallback_when_all_backends_fail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        tr = Translator(client=client, provider="auto")
        original = _sample_jp_post()
        result = await tr.translate_post(original)
        assert result.translated is False
        assert result.title == original.title
        assert result.body == original.body


async def test_translator_skips_english_posts() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    en_post = ForumPost(
        source_key="en_news",
        source_label="EN",
        id="100",
        url="https://forum.netmarble.com/7ds_en/view/1/100",
        title="Already English",
        body="Body text",
        source_lang="en",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        tr = Translator(client=client, provider="auto")
        out = await tr.translate_post(en_post)
        assert out == en_post
        assert called is False
