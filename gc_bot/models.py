from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ForumPost:
    """Normalized post from an official Netmarble EN or JP forum."""

    source_key: str
    source_label: str
    id: str
    url: str
    title: str
    body: str = ""
    category: str | None = None
    author_name: str | None = None
    created_at: datetime | None = None
    image_url: str | None = None
    source_lang: str = "en"
    is_pinned: bool = False
    original_title: str | None = None
    original_body: str | None = None
    translated: bool = False
    translator_used: str | None = None


class ProviderError(Exception):
    """Base error raised by forum providers."""

    def __init__(self, message: str, *, transient: bool = True) -> None:
        super().__init__(message)
        self.transient = transient


class ProviderAuthError(ProviderError):
    """Raised on non-transient authorization or configuration failures."""

    def __init__(self, message: str) -> None:
        super().__init__(message, transient=False)


class RateLimitError(ProviderError):
    """Raised when an upstream endpoint responds with HTTP 429."""

    def __init__(self, message: str, *, retry_after: float = 60.0) -> None:
        super().__init__(message, transient=True)
        self.retry_after = max(1.0, float(retry_after))


class TranslationError(Exception):
    """Raised when translating post text fails for a given backend."""

    def __init__(self, message: str, *, transient: bool = True) -> None:
        super().__init__(message)
        self.transient = transient
