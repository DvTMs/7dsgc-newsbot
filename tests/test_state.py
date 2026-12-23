from __future__ import annotations

from pathlib import Path

from gc_bot.state import StateStore


def test_state_per_source_isolation_and_out_of_order_ids(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    store = StateStore(path)

    # Record a higher ID first, then confirm a lower draft ID is STILL treated as unseen!
    store.record_seen("en_news", ["321698"])
    store.mark_source_initialized("en_news", poll_unix=1000)
    store.save()

    reloaded = StateStore(path)
    assert reloaded.is_source_initialized("en_news") is True
    assert reloaded.is_source_initialized("jp_notice") is False
    assert reloaded.is_seen("en_news", "321698") is True
    assert reloaded.is_seen("en_news", "321694") is False  # lower ID must NOT be skipped
    assert reloaded.is_seen("jp_notice", "321698") is False  # isolated per source


def test_state_bounds_seen_ids_and_recovers_corrupt_json(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    store = StateStore(path, max_seen_ids=3)
    store.record_seen("jp_notice", ["1", "2", "3", "4"])
    store.save()

    reloaded = StateStore(path, max_seen_ids=3)
    assert reloaded.get_source_state("jp_notice").seen_ids == ["2", "3", "4"]
    assert reloaded.is_seen("jp_notice", "4") is True
    assert reloaded.is_seen("jp_notice", "1") is False

    # Corrupt file recovery
    path.write_text("{not valid json", encoding="utf-8")
    recovered = StateStore(path)
    assert recovered.is_source_initialized("jp_notice") is False
    assert recovered.data.sources == {}

    # Non-object JSON recovery
    path.write_text("[1, 2, 3]", encoding="utf-8")
    recovered2 = StateStore(path)
    assert recovered2.data.sources == {}


def test_state_effective_overrides(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.json")
    assert store.effective_auto_translate(True) is True
    store.data.auto_translate = False
    store.data.enable_jp_forum = False
    store.ping_target = "<@&999>"
    store.channel_id = 42
    store.save()

    reloaded = StateStore(tmp_path / "state.json")
    assert reloaded.effective_auto_translate(True) is False
    assert reloaded.effective_enable_jp_forum(True) is False
    assert reloaded.effective_ping_target("none") == "<@&999>"
    assert reloaded.effective_channel_id(None) == 42
