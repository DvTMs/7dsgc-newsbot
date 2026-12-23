from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class SourceState:
    """Per-source deduplication and initialization state."""

    initialized: bool = False
    seen_ids: list[str] = field(default_factory=list)
    last_seen_id: str | None = None
    last_poll_unix: int | None = None


@dataclass
class StateData:
    """Persisted bot and watcher state."""

    sources: dict[str, SourceState] = field(default_factory=dict)
    channel_id: int | None = None
    paused: bool = False
    ping_target: str | None = None
    enable_en_news: bool | None = None
    enable_en_dev_notes: bool | None = None
    enable_jp_forum: bool | None = None
    auto_translate: bool | None = None
    last_error: str | None = None


class StateStore:
    """Atomic JSON state store with strict per-source ID-set deduplication."""

    def __init__(self, path: Path | str, *, max_seen_ids: int = 500) -> None:
        self.path = Path(path)
        self.max_seen_ids = max(1, max_seen_ids)
        self.data = StateData()
        self.load()

    def _source(self, source_key: str) -> SourceState:
        state = self.data.sources.get(source_key)
        if state is None:
            state = SourceState()
            self.data.sources[source_key] = state
        return state

    @property
    def paused(self) -> bool:
        return self.data.paused

    @paused.setter
    def paused(self, value: bool) -> None:
        self.data.paused = value

    @property
    def channel_id(self) -> int | None:
        return self.data.channel_id

    @channel_id.setter
    def channel_id(self, value: int | None) -> None:
        self.data.channel_id = value

    @property
    def ping_target(self) -> str | None:
        return self.data.ping_target

    @ping_target.setter
    def ping_target(self, value: str | None) -> None:
        self.data.ping_target = value

    @property
    def last_error(self) -> str | None:
        return self.data.last_error

    @last_error.setter
    def last_error(self, value: str | None) -> None:
        self.data.last_error = value

    def load(self) -> None:
        """Load state from disk, recovering gracefully if missing or corrupt."""
        if not self.path.exists():
            self.data = StateData()
            return

        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to load state file %s (%s); starting fresh", self.path, exc)
            self.data = StateData()
            return

        if not isinstance(raw, dict):
            logger.warning(
                "State file %s does not contain a JSON object; starting fresh",
                self.path,
            )
            self.data = StateData()
            return

        sources: dict[str, SourceState] = {}
        raw_sources = raw.get("sources")
        if isinstance(raw_sources, dict):
            for key, entry in raw_sources.items():
                if not isinstance(entry, dict):
                    continue
                seen_raw = entry.get("seen_ids")
                seen_ids = (
                    [str(item) for item in seen_raw if item is not None]
                    if isinstance(seen_raw, list)
                    else []
                )
                if len(seen_ids) > self.max_seen_ids:
                    seen_ids = seen_ids[-self.max_seen_ids :]
                sources[str(key)] = SourceState(
                    initialized=bool(entry.get("initialized", False)),
                    seen_ids=seen_ids,
                    last_seen_id=_as_optional_str(entry.get("last_seen_id")),
                    last_poll_unix=_as_optional_int(entry.get("last_poll_unix")),
                )

        self.data = StateData(
            sources=sources,
            channel_id=_as_optional_int(raw.get("channel_id")),
            paused=bool(raw.get("paused", False)),
            ping_target=_as_optional_str(raw.get("ping_target")),
            enable_en_news=_as_optional_bool(raw.get("enable_en_news")),
            enable_en_dev_notes=_as_optional_bool(raw.get("enable_en_dev_notes")),
            enable_jp_forum=_as_optional_bool(raw.get("enable_jp_forum")),
            auto_translate=_as_optional_bool(raw.get("auto_translate")),
            last_error=_as_optional_str(raw.get("last_error")),
        )

    def save(self) -> None:
        """Atomically persist state to disk via temp file + fsync + replace."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        serialized_sources: dict[str, dict[str, Any]] = {}
        for key, src in self.data.sources.items():
            serialized_sources[key] = {
                "initialized": src.initialized,
                "seen_ids": src.seen_ids[-self.max_seen_ids :],
                "last_seen_id": src.last_seen_id,
                "last_poll_unix": src.last_poll_unix,
            }

        payload: dict[str, Any] = {
            "sources": serialized_sources,
            "channel_id": self.data.channel_id,
            "paused": self.data.paused,
            "ping_target": self.data.ping_target,
            "enable_en_news": self.data.enable_en_news,
            "enable_en_dev_notes": self.data.enable_en_dev_notes,
            "enable_jp_forum": self.data.enable_jp_forum,
            "auto_translate": self.data.auto_translate,
            "last_error": self.data.last_error,
        }

        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = tmp.name
                json.dump(payload, tmp, indent=2)
                tmp.write("\n")
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, self.path)
        except Exception:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise

    def is_source_initialized(self, source_key: str) -> bool:
        src = self.data.sources.get(source_key)
        return src.initialized if src is not None else False

    def mark_source_initialized(self, source_key: str, *, poll_unix: int | None = None) -> None:
        src = self._source(source_key)
        src.initialized = True
        if poll_unix is not None:
            src.last_poll_unix = poll_unix

    def get_source_state(self, source_key: str) -> SourceState:
        return self._source(source_key)

    def set_source_poll_unix(self, source_key: str, poll_unix: int) -> None:
        self._source(source_key).last_poll_unix = poll_unix

    def is_seen(self, source_key: str, post_id: str) -> bool:
        """Return True strictly if post_id is already present in source_key's seen_ids.

        NOTE: Intentionally does NOT compare numeric IDs against last_seen_id because
        Netmarble EN and JP forums publish older draft IDs out of order.
        """
        pid = str(post_id).strip()
        if not pid:
            return True
        src = self.data.sources.get(source_key)
        return pid in src.seen_ids if src is not None else False

    def record_seen(self, source_key: str, post_ids: Iterable[str]) -> None:
        """Append unseen post IDs to source_key's bounded seen_ids list."""
        src = self._source(source_key)
        existing = set(src.seen_ids)
        last_added: str | None = None
        for raw_id in post_ids:
            pid = str(raw_id).strip()
            if not pid or pid in existing:
                continue
            existing.add(pid)
            src.seen_ids.append(pid)
            last_added = pid
        if len(src.seen_ids) > self.max_seen_ids:
            src.seen_ids = src.seen_ids[-self.max_seen_ids :]
        if last_added is not None:
            src.last_seen_id = last_added

    def effective_channel_id(self, default: int | None) -> int | None:
        return self.data.channel_id if self.data.channel_id is not None else default

    def effective_ping_target(self, default: str) -> str:
        return self.data.ping_target if self.data.ping_target is not None else default

    def effective_enable_en_news(self, default: bool) -> bool:
        return self.data.enable_en_news if self.data.enable_en_news is not None else default

    def effective_enable_en_dev_notes(self, default: bool) -> bool:
        return (
            self.data.enable_en_dev_notes
            if self.data.enable_en_dev_notes is not None
            else default
        )

    def effective_enable_jp_forum(self, default: bool) -> bool:
        return self.data.enable_jp_forum if self.data.enable_jp_forum is not None else default

    def effective_auto_translate(self, default: bool) -> bool:
        return self.data.auto_translate if self.data.auto_translate is not None else default


def _as_optional_str(val: Any) -> str | None:
    if val is None:
        return None
    return str(val)


def _as_optional_int(val: Any) -> int | None:
    if val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _as_optional_bool(val: Any) -> bool | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    return None
