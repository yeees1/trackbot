import asyncio
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import bot

from bot import PlaylistService, find_urls, format_replies, parse_music_url


def test_music_urls():
    assert parse_music_url("https://music.yandex.ru/album/12/track/34?from=share") == ("track", "34", "12")
    assert parse_music_url("https://music.yandex.ru/album/12") == ("album", "12", None)
    assert parse_music_url("https://music.yandex.ru/track/34") == ("track", "34", None)
    assert parse_music_url("https://music.yandex.ru.evil.test/album/12") is None
    assert parse_music_url("https://music.yandex.ru/album/abc") is None


def test_multiple_links_in_one_message():
    text = "Первый: https://music.yandex.ru/track/1\nВторой: https://music.yandex.ru/album/2."
    assert find_urls(text) == [
        "https://music.yandex.ru/track/1",
        "https://music.yandex.ru/album/2",
    ]


def test_rich_replies_split_without_losing_links():
    rows = [
        (f"https://music.yandex.ru/track/{i}", f"Трек #{i}", "добавлено: 1, уже было: 0, ошибок: 0", 1, 0, 0)
        for i in range(120)
    ]
    chunks = format_replies(rows)
    assert len(chunks) > 1
    assert all(len(chunk.render()[0].encode("utf-16-le")) // 2 <= 4096 for chunk in chunks)
    assert sum(
        entity.type == "text_link"
        for chunk in chunks for entity in chunk.as_kwargs()["entities"]
    ) == 120
    assert sum(chunk.render()[0].count("добавлено: 1") for chunk in chunks) == 120


class FakeClient:
    def __init__(self):
        self.ids = {"1"}
        self.revision = 3
        self.calls = []

    def users_playlists(self, kind):
        return SimpleNamespace(
            tracks=[SimpleNamespace(id=track_id) for track_id in self.ids],
            track_count=len(self.ids), revision=self.revision,
        )

    def albums_with_tracks(self, album_id):
        return SimpleNamespace(volumes=[
            [SimpleNamespace(id="1"), SimpleNamespace(id="2")],
            [SimpleNamespace(id="2"), SimpleNamespace(id="3")],
        ])

    def tracks(self, track_id):
        return [SimpleNamespace(id=track_id, albums=[SimpleNamespace(id="12")])]

    def users_playlists_insert_track(self, kind, track_id, album_id, at, revision):
        assert revision == self.revision
        assert at == len(self.ids)
        self.calls.append((track_id, album_id))
        self.ids.add(track_id)
        self.revision += 1
        return self.users_playlists(kind)


def test_album_skips_existing_and_repeated_tracks():
    service = PlaylistService.__new__(PlaylistService)
    service.client = FakeClient()
    service.kind = 42

    assert service.add(("album", "12", None)) == (2, 2, 0)
    assert service.client.calls == [("2", "12"), ("3", "12")]
    assert service.add(("album", "12", None)) == (0, 4, 0)


def test_track_uses_album_from_metadata():
    service = PlaylistService.__new__(PlaylistService)
    service.client = FakeClient()
    service.kind = 42

    assert service.add(("track", "4", None)) == (1, 0, 0)
    assert service.client.calls == [("4", "12")]


def test_run_loads_dotenv_before_music_client(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        'TELEGRAM_BOT_TOKEN=telegram-test\nYANDEX_MUSIC_TOKEN=music-test\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(bot, "__file__", str(tmp_path / "bot.py"))

    class ReachedMusicClient(Exception):
        pass

    def fake_service(token, kind, name):
        assert token == "music-test"
        raise ReachedMusicClient

    monkeypatch.setattr(bot, "PlaylistService", fake_service)
    with patch.dict(os.environ, {}, clear=True), pytest.raises(ReachedMusicClient):
        asyncio.run(bot.run())
