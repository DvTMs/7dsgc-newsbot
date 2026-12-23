from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlencode

import httpx

from gc_bot.models import ForumPost, TranslationError

logger = logging.getLogger(__name__)

_CHROME_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}
_CHUNK_SIZE = 1800
_MAX_BODY_CHARS_TO_TRANSLATE = 1600


def split_text_chunks(text: str, *, max_chars: int = _CHUNK_SIZE) -> list[str]:
    """Split text cleanly along newlines or JP/EN sentence boundaries."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    chunks: list[str] = []
    remaining = cleaned
    while len(remaining) > max_chars:
        window = remaining[:max_chars]
        split_at = -1
        for sep in ("\n\n", "\n", "。", ". ", "！", "？", " "):
            pos = window.rfind(sep)
            if pos >= max_chars // 3:
                split_at = pos + len(sep)
                break
        if split_at <= 0:
            split_at = max_chars
        part = remaining[:split_at].strip()
        if part:
            chunks.append(part)
        remaining = remaining[split_at:].strip()

    if remaining:
        chunks.append(remaining)
    return chunks


def _extract_single_segments(data: Any) -> str:
    if not isinstance(data, list) or not data or not isinstance(data[0], list):
        raise TranslationError(f"Unexpected translate_a/single response: {type(data).__name__}")
    parts: list[str] = []
    for seg in data[0]:
        if isinstance(seg, list) and seg and isinstance(seg[0], str):
            parts.append(seg[0])
    result = "".join(parts).strip()
    if not result:
        raise TranslationError("Translation endpoint returned empty output")
    return result


class Translator:
    """Auto-translator with optional DeepL and 4-tier free keyless failover."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        provider: str = "auto",
        deepl_api_key: str | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.client = client
        self.provider = (provider or "auto").strip().lower()
        self.deepl_api_key = deepl_api_key.strip() if deepl_api_key else None
        self.timeout = timeout

    def _backend_order(self) -> list[str]:
        if self.provider == "none":
            return []
        if self.provider == "deepl":
            return ["deepl"] if self.deepl_api_key else []
        if self.provider == "google":
            return ["google_chrome_t", "google_at_single", "google_chrome_single", "mymemory"]
        # "auto": prefer DeepL when API key is configured, otherwise keyless chain
        order = ["google_chrome_t", "google_at_single", "google_chrome_single", "mymemory"]
        if self.deepl_api_key:
            order.insert(0, "deepl")
        return order

    async def _translate_deepl(
        self, texts: list[str], source_lang: str, target_lang: str
    ) -> list[str]:
        if not self.deepl_api_key:
            raise TranslationError("DEEPL_API_KEY not configured", transient=False)
        base_url = (
            "https://api-free.deepl.com/v2/translate"
            if self.deepl_api_key.endswith(":fx")
            else "https://api.deepl.com/v2/translate"
        )
        headers = {"Authorization": f"DeepL-Auth-Key {self.deepl_api_key}"}
        payload = {
            "text": texts,
            "source_lang": source_lang.upper(),
            "target_lang": target_lang.upper(),
        }
        try:
            response = await self.client.post(
                base_url, json=payload, headers=headers, timeout=self.timeout
            )
        except httpx.HTTPError as exc:
            raise TranslationError(f"DeepL request failed: {exc}") from exc
        if response.status_code != 200:
            raise TranslationError(
                f"DeepL HTTP {response.status_code}: {response.text[:200]}",
                transient=response.status_code in {429, 500, 502, 503, 504},
            )
        try:
            data = response.json()
            translations = data["translations"]
            out = [str(item["text"]).strip() for item in translations]
        except (ValueError, KeyError, TypeError) as exc:
            raise TranslationError(f"Invalid DeepL response: {exc}") from exc
        if len(out) != len(texts):
            raise TranslationError(f"DeepL returned {len(out)} items for {len(texts)} inputs")
        return out

    async def _translate_google_chrome_t(
        self, texts: list[str], source_lang: str, target_lang: str
    ) -> list[str]:
        url = (
            f"https://clients5.google.com/translate_a/t"
            f"?client=dict-chrome-ex&sl={source_lang}&tl={target_lang}"
        )
        body_bytes = urlencode([("q", text) for text in texts]).encode("utf-8")
        try:
            response = await self.client.post(
                url,
                content=body_bytes,
                headers={
                    **_CHROME_HEADERS,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            raise TranslationError(f"google_chrome_t failed: {exc}") from exc
        if response.status_code != 200:
            raise TranslationError(f"google_chrome_t HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise TranslationError(f"google_chrome_t invalid JSON: {exc}") from exc

        if isinstance(data, list) and all(isinstance(item, str) for item in data):
            out = [item.strip() for item in data]
        elif (
            isinstance(data, list)
            and data
            and isinstance(data[0], list)
            and len(texts) == 1
        ):
            out = ["".join(str(x[0]) for x in data if isinstance(x, list) and x).strip()]
        elif isinstance(data, str) and len(texts) == 1:
            out = [data.strip()]
        else:
            raise TranslationError(f"google_chrome_t unexpected payload: {str(data)[:160]}")

        if len(out) != len(texts) or any(not item for item in out):
            raise TranslationError("google_chrome_t returned mismatched or empty translations")
        return out

    async def _translate_google_at_single(
        self, texts: list[str], source_lang: str, target_lang: str
    ) -> list[str]:
        url = (
            f"https://translate.googleapis.com/translate_a/single"
            f"?client=at&sl={source_lang}&tl={target_lang}&dt=t"
        )
        results: list[str] = []
        for text in texts:
            try:
                response = await self.client.post(
                    url,
                    data={"q": text},
                    headers={
                        **_CHROME_HEADERS,
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                    timeout=self.timeout,
                )
            except httpx.HTTPError as exc:
                raise TranslationError(f"google_at_single failed: {exc}") from exc
            if response.status_code != 200:
                raise TranslationError(f"google_at_single HTTP {response.status_code}")
            try:
                data = response.json()
            except ValueError as exc:
                raise TranslationError(f"google_at_single invalid JSON: {exc}") from exc
            results.append(_extract_single_segments(data))
        return results

    async def _translate_google_chrome_single(
        self, texts: list[str], source_lang: str, target_lang: str
    ) -> list[str]:
        url = "https://clients5.google.com/translate_a/single"
        results: list[str] = []
        for text in texts:
            try:
                response = await self.client.get(
                    url,
                    params={
                        "client": "dict-chrome-ex",
                        "sl": source_lang,
                        "tl": target_lang,
                        "dt": "t",
                        "q": text,
                    },
                    headers=_CHROME_HEADERS,
                    timeout=self.timeout,
                )
            except httpx.HTTPError as exc:
                raise TranslationError(f"google_chrome_single failed: {exc}") from exc
            if response.status_code != 200:
                raise TranslationError(f"google_chrome_single HTTP {response.status_code}")
            try:
                data = response.json()
            except ValueError as exc:
                raise TranslationError(f"google_chrome_single invalid JSON: {exc}") from exc
            results.append(_extract_single_segments(data))
        return results

    async def _translate_mymemory(
        self, texts: list[str], source_lang: str, target_lang: str
    ) -> list[str]:
        url = "https://api.mymemory.translated.net/get"
        results: list[str] = []
        for text in texts:
            # MyMemory rejects requests over ~500 bytes per query
            short_parts = split_text_chunks(text, max_chars=400)
            translated_parts: list[str] = []
            for part in short_parts:
                try:
                    response = await self.client.get(
                        url,
                        params={"q": part, "langpair": f"{source_lang}|{target_lang}"},
                        headers=_CHROME_HEADERS,
                        timeout=self.timeout,
                    )
                except httpx.HTTPError as exc:
                    raise TranslationError(f"mymemory failed: {exc}") from exc
                if response.status_code != 200:
                    raise TranslationError(f"mymemory HTTP {response.status_code}")
                try:
                    data = response.json()
                    translated = str(data["responseData"]["translatedText"]).strip()
                except (ValueError, KeyError, TypeError) as exc:
                    raise TranslationError(f"mymemory invalid JSON: {exc}") from exc
                if not translated:
                    raise TranslationError("mymemory returned empty text")
                translated_parts.append(translated)
            results.append("\n".join(translated_parts))
        return results

    async def _call_backend(
        self,
        backend: str,
        texts: list[str],
        source_lang: str,
        target_lang: str,
    ) -> list[str]:
        if backend == "deepl":
            return await self._translate_deepl(texts, source_lang, target_lang)
        if backend == "google_chrome_t":
            return await self._translate_google_chrome_t(texts, source_lang, target_lang)
        if backend == "google_at_single":
            return await self._translate_google_at_single(texts, source_lang, target_lang)
        if backend == "google_chrome_single":
            return await self._translate_google_chrome_single(texts, source_lang, target_lang)
        if backend == "mymemory":
            return await self._translate_mymemory(texts, source_lang, target_lang)
        raise TranslationError(f"Unknown translation backend: {backend}", transient=False)

    async def translate_batch(
        self,
        texts: list[str],
        *,
        source_lang: str = "ja",
        target_lang: str = "en",
    ) -> tuple[list[str], str]:
        """Translate a list of strings using the configured backend failover chain."""
        if not texts:
            return [], "none"
        backends = self._backend_order()
        if not backends:
            raise TranslationError("No translation backend enabled")

        errors: list[str] = []
        for backend in backends:
            try:
                translated = await self._call_backend(backend, texts, source_lang, target_lang)
                return translated, backend
            except TranslationError as exc:
                logger.warning("Translation backend %s failed: %s", backend, exc)
                errors.append(f"{backend}: {exc}")
        raise TranslationError("All translation backends failed (" + "; ".join(errors) + ")")

    async def translate_text(
        self,
        text: str,
        *,
        source_lang: str = "ja",
        target_lang: str = "en",
    ) -> tuple[str, str]:
        """Translate a potentially long text string, splitting into safe chunks."""
        chunks = split_text_chunks(text, max_chars=_CHUNK_SIZE)
        if not chunks:
            return "", "none"
        translated_chunks, backend = await self.translate_batch(
            chunks, source_lang=source_lang, target_lang=target_lang
        )
        return "\n".join(translated_chunks).strip(), backend

    async def translate_post(self, post: ForumPost, *, target_lang: str = "en") -> ForumPost:
        """Translate a non-English ForumPost's title and body excerpt into English.

        Never drops alerts: if all translation backends fail, returns the original
        post unchanged with translated=False.
        """
        if post.source_lang == target_lang or self.provider == "none":
            return post

        body_excerpt = post.body[:_MAX_BODY_CHARS_TO_TRANSLATE].strip() if post.body else ""
        title_clean = post.title.strip()
        if not title_clean and not body_excerpt:
            return post

        inputs = [title_clean]
        has_body = bool(body_excerpt)
        if has_body:
            inputs.append(body_excerpt)

        try:
            outputs, backend = await self.translate_batch(
                inputs,
                source_lang=post.source_lang,
                target_lang=target_lang,
            )
        except TranslationError as exc:
            logger.warning(
                "Auto-translation unavailable for %s/%s (%s); delivering original text.",
                post.source_key,
                post.id,
                exc,
            )
            return post

        translated_title = outputs[0] or post.title
        translated_body = outputs[1] if has_body and len(outputs) > 1 else ""

        return ForumPost(
            source_key=post.source_key,
            source_label=post.source_label,
            id=post.id,
            url=post.url,
            title=translated_title,
            body=translated_body,
            category=post.category,
            author_name=post.author_name,
            created_at=post.created_at,
            image_url=post.image_url,
            source_lang=post.source_lang,
            is_pinned=post.is_pinned,
            original_title=post.title,
            original_body=post.body,
            translated=True,
            translator_used=backend,
        )
