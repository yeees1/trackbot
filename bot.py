import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import BufferedInputFile, Message
from aiogram.utils.formatting import Bold, Code, Text, TextLink
from dotenv import load_dotenv
from yandex_music import Client

from report import build_report_html


URL_RE = re.compile(r"https?://[^\s<>]+")
MUSIC_HOSTS = {"music.yandex.ru", "music.yandex.com", "music.yandex.kz", "music.yandex.by"}
logger = logging.getLogger(__name__)


def parse_music_url(url: str) -> tuple[str, str, str | None] | None:
    parsed = urlparse(url.rstrip(".,);]"))
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in MUSIC_HOSTS:
        return None
    parts = parsed.path.strip("/").split("/")
    if len(parts) == 4 and parts[0] == "album" and parts[2] == "track" and all(p.isdigit() for p in (parts[1], parts[3])):
        return "track", parts[3], parts[1]
    if len(parts) == 2 and parts[0] in {"album", "track"} and parts[1].isdigit():
        return parts[0], parts[1], None
    return None


def find_urls(text: str) -> list[str]:
    return [match.group().rstrip(".,);]") for match in URL_RE.finditer(text)]


def format_replies(results: list[tuple[str, str, str, int, int, int]]) -> list[Text]:
    added = sum(row[3] for row in results)
    skipped = sum(row[4] for row in results)
    failed = sum(row[5] for row in results)
    header = Text(
        Bold(f"Обработано ссылок: {len(results)}"),
        f"\nДобавлено: {added} · Уже было: {skipped} · Ошибок: {failed}\n\n",
    )
    chunks = []
    parts = [header]
    for url, label, result, row_added, row_skipped, row_failed in results:
        icon = "⚠️" if row_failed else "✅" if row_added else "↪️"
        link = TextLink(label, url=url) if label else Code(url[:100])
        line = Text(icon, " ", link, "\n", result, "\n\n")
        candidate = Text(*parts, line)
        if len(candidate.render()[0].encode("utf-16-le")) // 2 > 4096:
            chunks.append(Text(*parts))
            parts = [Text(Bold("Продолжение"), "\n\n")]
        parts.append(line)
    chunks.append(Text(*parts))
    return chunks


class PlaylistService:
    def __init__(self, token: str, kind: str | None, name: str):
        self.client = Client(token).init()
        if kind:
            self.kind = int(kind)
            if self.client.users_playlists(self.kind) is None:
                raise ValueError(f"Плейлист {kind} не найден")
        else:
            playlists = self.client.users_playlists_list()
            playlist = next((p for p in playlists if p.title == name), None)
            if playlist is None:
                playlist = self.client.users_playlists_create(name)
            if playlist is None:
                raise RuntimeError("Не удалось создать плейлист")
            self.kind = playlist.kind

    def get_tracks(self, item: tuple[str, str, str | None]) -> tuple[list, str]:
        kind, music_id, album_hint = item
        if kind == "album":
            album = self.client.albums_with_tracks(music_id)
            if album is None:
                raise ValueError("Альбом не найден")
            tracks = [track for volume in (album.volumes or []) for track in volume]
            if not tracks:
                raise ValueError("В альбоме нет доступных треков")
            album_id = music_id
        else:
            tracks = self.client.tracks(music_id)
            if not tracks:
                raise ValueError("Трек не найден")
            album_id = album_hint or (str(tracks[0].albums[0].id) if tracks[0].albums else None)
            if album_id is None:
                raise ValueError("У трека нет альбома для добавления в плейлист")
        return tracks, album_id

    @staticmethod
    def track_detail(track) -> dict:
        track_id = str(track.id)
        return {
            "id": track_id,
            "title": track.title or f"Трек #{track_id}",
            "artists": [artist.name for artist in (track.artists or []) if artist.name],
        }

    def describe(self, item: tuple[str, str, str | None]) -> list[dict]:
        tracks, _ = self.get_tracks(item)
        return [self.track_detail(track) for track in tracks]

    def add(self, item: tuple[str, str, str | None]) -> tuple[int, int, int, list[dict]]:
        playlist = self.client.users_playlists(self.kind)
        if playlist is None:
            raise RuntimeError("Плейлист больше не доступен")
        existing = {str(track.id) for track in (playlist.tracks or [])}
        tracks, album_id = self.get_tracks(item)

        added = skipped = failed = 0
        details = []
        for track in tracks:
            track_id = str(track.id)
            detail = self.track_detail(track)
            if track_id in existing:
                skipped += 1
                details.append({**detail, "status": "skipped"})
                continue
            try:
                updated = self.client.users_playlists_insert_track(
                    self.kind, track_id, album_id, at=playlist.track_count,
                    revision=playlist.revision,
                )
                if updated is None:
                    raise RuntimeError("Яндекс Музыка не подтвердила добавление")
                playlist = updated
                existing.add(track_id)
                added += 1
                details.append({**detail, "status": "added"})
            except Exception:
                failed += 1
                details.append({**detail, "status": "failed"})
                logger.exception("Не удалось добавить трек %s", track_id)
                # После ошибки перечитываем ревизию и состав плейлиста.
                playlist = self.client.users_playlists(self.kind)
                if playlist is None:
                    raise RuntimeError("Плейлист больше не доступен")
                existing = {str(item.id) for item in (playlist.tracks or [])}
        return added, skipped, failed, details


def log_submission(
    path: Path, message: Message, url: str, result: str,
    counts: tuple[int, int, int], tracks: list[dict],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "time_utc": datetime.now(timezone.utc).isoformat(),
        "chat_id": message.chat.id,
        "user_id": message.from_user.id if message.from_user else None,
        "username": message.from_user.username if message.from_user else None,
        "name": message.from_user.full_name if message.from_user else None,
        "url": url,
        "result": result,
        "added": counts[0],
        "skipped": counts[1],
        "failed": counts[2],
        "tracks": tracks,
    }
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record, ensure_ascii=False) + "\n")


def resolve_legacy(raw: bytes, service: PlaylistService, cache: dict[str, list[dict]]) -> dict[str, list[dict]]:
    for line in raw.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or isinstance(record.get("tracks"), list):
            continue
        url = str(record.get("url", ""))
        if url in cache:
            continue
        item = parse_music_url(url)
        if item is None:
            continue
        try:
            cache[url] = service.describe(item)
        except Exception:
            logger.exception("Не удалось получить метаданные старой ссылки %s", url)
    return cache


async def run() -> None:
    load_dotenv(Path(__file__).with_name(".env"))
    telegram_token = os.getenv("TELEGRAM_BOT_TOKEN")
    music_token = os.getenv("YANDEX_MUSIC_TOKEN")
    if not telegram_token or not music_token:
        raise RuntimeError("Заполните TELEGRAM_BOT_TOKEN и YANDEX_MUSIC_TOKEN в файле .env")
    allowed = {int(value) for value in os.getenv("ALLOWED_USER_IDS", "").split(",") if value.strip()}
    log_admins = {int(value) for value in os.getenv("LOGS_ADMIN_IDS", "").split(",") if value.strip()}
    log_path = Path(os.getenv("LOG_PATH", "data/submissions.jsonl"))
    service = await asyncio.to_thread(
        PlaylistService, music_token, os.getenv("YANDEX_PLAYLIST_KIND") or None,
        os.getenv("YANDEX_PLAYLIST_NAME", "Из Telegram"),
    )
    lock = asyncio.Lock()
    legacy_cache: dict[str, list[dict]] = {}
    dp = Dispatcher()

    @dp.message(CommandStart())
    async def start(message: Message) -> None:
        await message.answer(**Text(
            Bold("Добавление в плейлист"),
            "\nПришлите одну или несколько ссылок на треки или альбомы Яндекс Музыки. "
            "Повторные треки пропущу.\n\nНапример: ",
            Code("https://music.yandex.ru/album/123/track/456"),
        ).as_kwargs())

    @dp.message(Command("logs"))
    async def logs(message: Message) -> None:
        if message.from_user is None or message.from_user.id not in log_admins:
            user_id = str(message.from_user.id) if message.from_user else "неизвестен"
            await message.answer(**Text(
                Bold("Нет доступа к журналу"),
                "\nУкажите свой Telegram ID в LOGS_ADMIN_IDS: ", Code(user_id),
            ).as_kwargs())
            return
        if message.chat.type != "private":
            await message.answer("Запросите /logs в личном чате с ботом.")
            return
        try:
            raw = await asyncio.to_thread(log_path.read_bytes) if log_path.exists() else b""
            if not raw:
                await message.answer("Журнал пока пуст: сначала отправьте боту ссылку.")
                return
            async with lock:
                legacy_tracks = await asyncio.to_thread(resolve_legacy, raw, service, legacy_cache)
            report = await asyncio.to_thread(build_report_html, raw, legacy_tracks)
            if len(raw) > 50 * 1024 * 1024 or len(report) > 50 * 1024 * 1024:
                await message.answer("Файл превышает лимит Telegram для отправки документов (50 МБ).")
                return
            await message.answer_document(BufferedInputFile(raw, filename="submissions.jsonl"), caption="Исходный журнал")
            await message.answer_document(BufferedInputFile(report, filename="music_report.html"), caption="Статистика по ссылкам, трекам и исполнителям")
        except Exception:
            logger.exception("Не удалось собрать отчёт")
            await message.answer("Не удалось собрать отчёт. Подробности в логах сервера.")

    @dp.message(F.text)
    async def receive(message: Message) -> None:
        if allowed and (message.from_user is None or message.from_user.id not in allowed):
            await message.answer(**Text(Bold("Нет доступа"), "\nЭтот бот не принимает ваши ссылки.").as_kwargs())
            return
        urls = find_urls(message.text or "")
        if not urls:
            await message.answer(**Text(
                Bold("Ссылки не найдены"),
                "\nПришлите одну или несколько ссылок вида ",
                Code("https://music.yandex.ru/album/123"),
                ".",
            ).as_kwargs())
            return
        results = []
        for url in urls:
            tracks = []
            item = parse_music_url(url)
            if item is None:
                result = "неподдерживаемая ссылка"
                added = skipped = 0
                failed = 1
            else:
                try:
                    async with lock:
                        added, skipped, failed, tracks = await asyncio.to_thread(service.add, item)
                    result = f"добавлено: {added}, уже было: {skipped}, ошибок: {failed}"
                except Exception:
                    logger.exception("Не удалось обработать ссылку %s", url)
                    result = "ошибка обработки"
                    added = skipped = 0
                    failed = 1
            log_submission(log_path, message, url, result, (added, skipped, failed), tracks)
            label = f"{'Альбом' if item[0] == 'album' else 'Трек'} #{item[1]}" if item else ""
            results.append((url, label, result, added, skipped, failed))
        for reply in format_replies(results):
            await message.answer(**reply.as_kwargs())

    async with Bot(telegram_token) as bot:
        await dp.start_polling(bot)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())


if __name__ == "__main__":
    main()
