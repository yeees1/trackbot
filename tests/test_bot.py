import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import bot

from bot import PlaylistService, find_urls, format_replies, log_submission, parse_music_url, resolve_legacy
from report import build_report_html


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
            [self.track("1"), self.track("2")],
            [self.track("2"), self.track("3")],
        ])

    def tracks(self, track_id):
        return [self.track(track_id)]

    def track(self, track_id):
        return SimpleNamespace(
            id=track_id, title=f"Песня {track_id}",
            artists=[SimpleNamespace(name="Исполнитель")],
            albums=[SimpleNamespace(id="12")],
        )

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

    added, skipped, failed, details = service.add(("album", "12", None))
    assert (added, skipped, failed) == (2, 2, 0)
    assert [row["status"] for row in details] == ["skipped", "added", "skipped", "added"]
    assert service.client.calls == [("2", "12"), ("3", "12")]
    assert service.add(("album", "12", None))[:3] == (0, 4, 0)


def test_track_uses_album_from_metadata():
    service = PlaylistService.__new__(PlaylistService)
    service.client = FakeClient()
    service.kind = 42

    assert service.add(("track", "4", None))[:3] == (1, 0, 0)
    assert service.client.calls == [("4", "12")]


def test_log_and_html_report(tmp_path):
    path = tmp_path / "submissions.jsonl"
    message = SimpleNamespace(
        chat=SimpleNamespace(id=10),
        from_user=SimpleNamespace(id=7, username="anna", full_name="<Анна>"),
    )
    tracks = [{"id": "4", "title": "Песня <script>", "artists": ["Группа & Co"], "status": "added"}]
    log_submission(path, message, "https://music.yandex.ru/track/4", "добавлено: 1, уже было: 0, ошибок: 0", (1, 0, 0), tracks)
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["tracks"] == tracks
    html = build_report_html(path.read_bytes()).decode("utf-8")
    assert "Группа &amp; Co" in html
    assert "Песня &lt;script&gt;" in html
    assert "<script>" not in html
    assert "@anna" in html
    assert "Добавлено треков</span><strong>1" in html


def test_report_keeps_legacy_counts_and_track_id():
    old = {"user_id": 9, "url": "https://music.yandex.ru/track/77", "result": "добавлено: 2, уже было: 1, ошибок: 0"}
    html = build_report_html((json.dumps(old) + "\n").encode()).decode("utf-8")
    assert "Добавлено треков</span><strong>2" in html
    assert "Трек #77" in html
    assert "старых записей" in html


def test_legacy_album_metadata_is_resolved_for_artist_chart():
    service = PlaylistService.__new__(PlaylistService)
    service.client = FakeClient()
    service.kind = 42
    old = {"url": "https://music.yandex.ru/album/12", "result": "добавлено: 2, уже было: 2, ошибок: 0"}
    raw = (json.dumps(old) + "\n").encode()

    metadata = resolve_legacy(raw, service, {})
    html = build_report_html(raw, metadata).decode("utf-8")
    assert len(metadata[old["url"]]) == 4
    assert "Исполнитель" in html
    assert "Песня 2 — Исполнитель" in html
    assert "Добавлено треков</span><strong>2" in html


def test_report_includes_detailed_metrics_from_reference():
    records = [
        {"time_utc": "2026-12-14T18:01:00+00:00", "user_id": 1, "name": "Анна", "url": "https://music.yandex.ru/track/11", "result": "добавлено: 1, уже было: 0, ошибок: 0", "added": 1, "skipped": 0, "failed": 0, "tracks": [{"id": "11", "title": "Первая", "artists": ["Группа"], "status": "added"}]},
        {"time_utc": "2026-12-14T18:06:00+00:00", "user_id": 2, "name": "Борис", "url": "https://music.yandex.ru/track/11", "result": "добавлено: 0, уже было: 1, ошибок: 0", "added": 0, "skipped": 1, "failed": 0, "tracks": [{"id": "11", "title": "Первая", "artists": ["Группа"], "status": "skipped"}]},
        {"time_utc": "2026-12-14T18:07:00+00:00", "user_id": 1, "name": "Анна", "url": "https://music.yandex.ru/album/3", "result": "добавлено: 2, уже было: 0, ошибок: 0", "added": 2, "skipped": 0, "failed": 0, "tracks": [{"id": "12", "title": "Вторая", "artists": ["Группа"], "status": "added"}, {"id": "13", "title": "Третья", "artists": ["Дуэт"], "status": "added"}]},
        {"time_utc": "2026-12-14T18:08:00+00:00", "user_id": 2, "name": "Борис", "url": "https://example.com", "result": "неподдерживаемая ссылка", "added": 0, "skipped": 0, "failed": 1, "tracks": []},
    ]
    html = build_report_html("\n".join(map(json.dumps, records)).encode()).decode("utf-8")

    assert "Разных треков прислали</span><strong>3" in html
    assert "Исполнителей упомянули</span><strong>2" in html
    assert 'data-label="Участник">Анна' in html
    assert 'data-label="Чаще присылал">Группа' in html
    assert 'data-label="Людей">2' in html
    assert "21:00" in html and "21:05" in html
    assert "Неподдерживаемых ссылок: 1" in html
    assert "Посмотреть все треки (3)" in html
    assert 'href="https://music.yandex.ru/track/11"' in html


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
