"""Self-contained HTML report from the append-only submission journal."""

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import urlparse


OLD_COUNTS = re.compile(r"добавлено: (\d+), уже было: (\d+), ошибок: (\d+)")
TRACK_IN_URL = re.compile(r"(?:^|/)track/(\d+)(?:$|/)")
MUSIC_HOSTS = {"music.yandex.ru", "music.yandex.com", "music.yandex.kz", "music.yandex.by"}
MOSCOW = timezone(timedelta(hours=3))


def _counts(record: dict) -> tuple[int, int, int]:
    if all(isinstance(record.get(key), int) for key in ("added", "skipped", "failed")):
        return record["added"], record["skipped"], record["failed"]
    match = OLD_COUNTS.search(str(record.get("result", "")))
    if match:
        return tuple(map(int, match.groups()))
    return 0, 0, 1


def _chart(title: str, rows: list[tuple[str, int]], empty: str = "Пока нет данных") -> str:
    if not rows:
        body = f'<p class="empty">{escape(empty)}</p>'
    else:
        maximum = max(value for _, value in rows) or 1
        body = "".join(
            f'<div class="rank"><div class="rank-head"><span title="{escape(label)}">{escape(label)}</span>'
            f'<strong>{value}</strong></div><div class="bar"><i style="width:{value / maximum * 100:.1f}%"></i></div></div>'
            for label, value in rows
        )
    return f'<section class="panel"><h2>{escape(title)}</h2>{body}</section>'


def _track_link(track_id: str, label: str) -> str:
    text = escape(label)
    if not track_id.isdigit():
        return text
    return f'<a href="https://music.yandex.ru/track/{track_id}" target="_blank" rel="noopener noreferrer">{text}</a>'


def build_report_html(raw: bytes, legacy_metadata: dict[str, list[dict]] | None = None) -> bytes:
    records = []
    bad_lines = 0
    for line in raw.splitlines():
        try:
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError("not an object")
            records.append(record)
        except (ValueError, UnicodeDecodeError):
            bad_lines += 1

    user_links = Counter()
    user_added = Counter()
    user_skipped = Counter()
    user_failed = Counter()
    user_artists = defaultdict(Counter)
    user_labels = {}
    track_shares = Counter()
    track_labels = {}
    track_people = defaultdict(set)
    artist_shares = Counter()
    artist_tracks = defaultdict(set)
    artist_people = defaultdict(set)
    daily = Counter()
    five_minute = Counter()
    timestamps = []
    unsupported = 0
    added_total = skipped_total = failed_total = legacy = 0

    for record in records:
        user_id = record.get("user_id")
        user_key = str(user_id) if user_id is not None else "unknown"
        name = str(record.get("name") or f"ID {user_key}")
        username = str(record.get("username") or "")
        user_labels[user_key] = f"{name} (@{username})" if username else name
        added, skipped, failed = _counts(record)
        user_links[user_key] += 1
        user_added[user_key] += added
        user_skipped[user_key] += skipped
        user_failed[user_key] += failed
        added_total += added
        skipped_total += skipped
        failed_total += failed
        if str(record.get("result", "")) == "неподдерживаемая ссылка":
            unsupported += 1
        try:
            timestamp = datetime.fromisoformat(str(record.get("time_utc", "")).replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            timestamp = timestamp.astimezone(MOSCOW)
            timestamps.append(timestamp)
            daily[timestamp.date().isoformat()] += 1
            five_minute[timestamp.replace(minute=timestamp.minute // 5 * 5, second=0, microsecond=0)] += 1
        except ValueError:
            pass

        details = record.get("tracks")
        if not isinstance(details, list):
            details = (legacy_metadata or {}).get(str(record.get("url", "")))
        if not isinstance(details, list):
            legacy += 1
            url = str(record.get("url", ""))
            parsed = urlparse(url)
            match = TRACK_IN_URL.search(parsed.path) if parsed.hostname in MUSIC_HOSTS else None
            if match:
                track_id = match.group(1)
                track_shares[track_id] += 1
                track_people[track_id].add(user_key)
                track_labels.setdefault(track_id, f"Трек #{track_id}")
            continue

        for track in details:
            if not isinstance(track, dict) or not track.get("id"):
                continue
            track_id = str(track["id"])
            track_shares[track_id] += 1
            track_people[track_id].add(user_key)
            title = str(track.get("title") or f"Трек #{track_id}")
            artists = [str(name) for name in (track.get("artists") or []) if name]
            track_labels[track_id] = f"{title} — {', '.join(artists)}" if artists else title
            for artist in set(artists):
                artist_shares[artist] += 1
                artist_tracks[artist].add(track_id)
                artist_people[artist].add(user_key)
                user_artists[user_key][artist] += 1

    artist_rows = artist_shares.most_common(20)
    top_artist = artist_rows[0][0] if artist_rows else "Пока нет данных"
    max_user = max(user_added.values(), default=0) or 1
    contributors = "".join(
        "<tr>"
        f'<td data-label="Участник">{escape(user_labels[key])}</td>'
        f'<td data-label="Добавлено"><strong>{user_added[key]}</strong><div class="bar"><i style="width:{user_added[key] / max_user * 100:.1f}%"></i></div></td>'
        f'<td data-label="Ссылок">{user_links[key]}</td>'
        f'<td data-label="Уже было">{user_skipped[key]}</td>'
        f'<td data-label="Ошибок">{user_failed[key]}</td>'
        f'<td data-label="Чаще присылал">{escape(user_artists[key].most_common(1)[0][0]) if user_artists[key] else "—"}</td>'
        "</tr>"
        for key in sorted(user_links, key=lambda key: (-user_added[key], -user_links[key], user_labels[key].casefold()))
    ) or '<tr><td colspan="6" class="empty">Пока нет участников</td></tr>'
    max_artist = artist_rows[0][1] if artist_rows else 1
    artists_table = "".join(
        "<tr>"
        f'<td data-label="Исполнитель">{escape(artist)}</td>'
        f'<td data-label="Отправок"><strong>{count}</strong><div class="bar"><i style="width:{count / max_artist * 100:.1f}%"></i></div></td>'
        f'<td data-label="Треков">{len(artist_tracks[artist])}</td>'
        f'<td data-label="Людей">{len(artist_people[artist])}</td>'
        "</tr>"
        for artist, count in artist_rows
    ) or '<tr><td colspan="4" class="empty">Пока нет исполнителей</td></tr>'
    top_tracks = track_shares.most_common(20)
    max_track = top_tracks[0][1] if top_tracks else 1
    tracks_table = "".join(
        "<tr>"
        f'<td data-label="Трек">{_track_link(track_id, track_labels[track_id])}</td>'
        f'<td data-label="Отправок"><strong>{count}</strong><div class="bar"><i style="width:{count / max_track * 100:.1f}%"></i></div></td>'
        f'<td data-label="Людей">{len(track_people[track_id])}</td>'
        "</tr>"
        for track_id, count in top_tracks
    ) or '<tr><td colspan="3" class="empty">Пока нет треков</td></tr>'
    all_tracks = "".join(
        "<tr>"
        f'<td data-label="Трек">{_track_link(track_id, track_labels[track_id])}</td>'
        f'<td data-label="Отправок">{track_shares[track_id]}</td>'
        f'<td data-label="Людей">{len(track_people[track_id])}</td>'
        "</tr>"
        for track_id in sorted(track_shares, key=lambda key: track_labels[key].casefold())
    ) or '<tr><td colspan="3" class="empty">Пока нет треков</td></tr>'
    today = datetime.now(MOSCOW).date()
    days = [(today - timedelta(days=offset)).isoformat() for offset in range(13, -1, -1)]
    max_day = max((daily[day] for day in days), default=0) or 1
    trend = "".join(
        f'<div class="day" title="{day}: {daily[day]}"><span class="day-count">{daily[day] or ""}</span>'
        f'<div class="column"><i style="height:{daily[day] / max_day * 100:.1f}%"></i></div>'
        f'<small>{day[8:]}.{day[5:7]}</small></div>'
        for day in days
    )
    if timestamps:
        first, last = min(timestamps), max(timestamps)
        period = f'{first:%d.%m.%Y %H:%M} — {last:%d.%m.%Y %H:%M} МСК'
        active_day = last.date()
        active_slots = [slot for slot in five_minute if slot.date() == active_day]
        slot = min(active_slots)
        end_slot = max(active_slots)
        peak = max(five_minute[item] for item in active_slots)
        timeline_parts = []
        while slot <= end_slot:
            count = five_minute[slot]
            timeline_parts.append(
                f'<div class="slot" title="{slot:%d.%m %H:%M}: {count} ссылок">'
                f'<span>{count or ""}</span><div class="slot-bg"><i style="height:{count / peak * 100:.1f}%"></i></div>'
                f'<small>{slot:%H:%M}</small></div>'
            )
            slot += timedelta(minutes=5)
        timeline = "".join(timeline_parts)
        timeline_title = f'Пятиминутные интервалы · {active_day:%d.%m.%Y} МСК'
        timeline_note = f'Пик: {peak} ссылок за 5 минут.'
    else:
        period = "Время отправок неизвестно"
        timeline = '<p class="empty">Нет записей с временем отправки</p>'
        timeline_title = "Пятиминутные интервалы"
        timeline_note = ""
    outcome_total = added_total + skipped_total + max(0, failed_total - unsupported)
    outcome = "".join(
        f'<div class="segment {class_name}" style="width:{count / outcome_total * 100:.1f}%" title="{label}: {count}"></div>'
        for class_name, label, count in (
            ("added", "Добавлено", added_total),
            ("skipped", "Уже было", skipped_total),
            ("failed", "Ошибки", max(0, failed_total - unsupported)),
        ) if count and outcome_total
    )
    recent = "".join(
        "<tr>"
        f'<td data-label="Время UTC">{escape(str(record.get("time_utc", ""))[:16].replace("T", " "))}</td>'
        f'<td data-label="Отправитель">{escape(user_labels.get(str(record.get("user_id")) if record.get("user_id") is not None else "unknown", "Неизвестно"))}</td>'
        f'<td data-label="Ссылка">{escape(str(record.get("url", ""))[:100])}</td>'
        f'<td data-label="Результат">{escape(str(record.get("result", "")))}</td>'
        "</tr>"
        for record in reversed(records[-30:])
    ) or '<tr><td colspan="4" class="empty">Пока нет отправок</td></tr>'
    note = (
        f"Для {legacy} старых записей не удалось получить состав треков: их общие итоги учтены, "
        "но исполнители и треки из альбомов для них неизвестны. "
        if legacy else ""
    )
    note += f"Пропущено повреждённых строк журнала: {bad_lines}." if bad_lines else ""
    generated = datetime.now(MOSCOW).strftime("%d.%m.%Y %H:%M МСК")

    html = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Музыкальный отчёт</title><style>
:root{{--bg:#090d18;--card:#151d2f;--line:#29344a;--text:#f4f6fb;--muted:#a9b5ca;--mint:#78e6c6;--purple:#a995ff}}
*{{box-sizing:border-box}}body{{margin:0;background:radial-gradient(circle at 85% 0%,#263153 0,transparent 35%),var(--bg);color:var(--text);font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}}
.wrap{{max-width:1180px;margin:auto;padding:36px 22px 70px}}header{{padding:36px;border:1px solid var(--line);border-radius:26px;background:linear-gradient(125deg,#1d2b45,#182137 55%,#282044)}}
.eyebrow{{color:var(--mint);font-size:12px;letter-spacing:.18em;text-transform:uppercase;font-weight:800}}h1{{font-size:clamp(32px,5vw,58px);letter-spacing:-.04em;margin:10px 0 7px}}header p{{color:var(--muted);margin:0}}.chips{{display:flex;flex-wrap:wrap;gap:8px;margin-top:18px}}.chips span{{padding:5px 11px;background:#ffffff16;border:1px solid #ffffff24;border-radius:20px;color:#d9e3f2;font-size:12px}}
.kpis{{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin:18px 0}}.kpi,.panel{{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:22px}}
.kpi span{{display:block;color:var(--muted);font-size:13px}}.kpi strong{{display:block;font-size:34px;letter-spacing:-.04em;margin-top:8px}}.kpi.feature strong{{font-size:20px;line-height:1.2;color:var(--mint)}}
.grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}}.panel{{min-width:0}}.wide{{grid-column:1/-1}}h2{{margin:0 0 18px;font-size:20px;letter-spacing:-.02em}}
.rank{{margin:16px 0}}.rank-head{{display:flex;justify-content:space-between;gap:14px;margin-bottom:7px}}.rank-head span{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}.rank-head strong{{color:var(--mint)}}
.bar{{height:8px;background:#29334a;border-radius:20px;overflow:hidden}}.bar i{{display:block;height:100%;border-radius:20px;background:linear-gradient(90deg,var(--purple),var(--mint))}}td .bar{{min-width:100px;margin-top:6px}}
.trend{{display:flex;gap:10px;align-items:end;height:200px}}.day{{flex:1;min-width:0;text-align:center;color:var(--muted);font-size:11px}}.day-count{{display:block;height:18px}}.column{{height:132px;display:flex;align-items:end;background:#202b3e;border-radius:8px 8px 2px 2px;overflow:hidden}}.column i{{display:block;width:100%;background:linear-gradient(0deg,#806af5,var(--mint));border-radius:8px 8px 0 0}}.day small{{display:block;white-space:nowrap;margin-top:8px}}
.timeline-wrap{{overflow-x:auto;padding-bottom:8px}}.timeline{{display:flex;gap:4px;align-items:end;width:max-content;min-width:100%;justify-content:center;min-height:175px}}.slot{{flex:0 0 24px;text-align:center;color:var(--muted);font-size:10px}}.slot span{{display:block;height:16px}}.slot-bg{{height:100px;background:#202b3e;border-radius:4px 4px 0 0;display:flex;align-items:end}}.slot-bg i{{display:block;width:100%;background:linear-gradient(0deg,#806af5,var(--mint));border-radius:4px 4px 0 0}}.slot small{{display:block;font-size:9px;white-space:nowrap;writing-mode:vertical-rl;transform:rotate(180deg);margin:7px auto 0;height:40px}}
.stack{{display:flex;height:22px;background:#29334a;border-radius:20px;overflow:hidden}}.segment.added{{background:var(--mint)}}.segment.skipped{{background:var(--purple)}}.segment.failed{{background:#ff8c9d}}.legend{{display:flex;gap:18px;flex-wrap:wrap;margin-top:14px;color:var(--muted)}}.legend b{{color:var(--text)}}.subtitle{{color:var(--muted);margin:-8px 0 20px;font-size:13px}}details summary{{cursor:pointer;color:var(--mint);font-weight:700;margin-bottom:12px}}a{{color:#a7e8ee;text-decoration:none}}a:hover{{text-decoration:underline}}
.table-wrap{{overflow-x:auto}}table{{width:100%;border-collapse:collapse;min-width:760px}}th,td{{padding:11px 8px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}}th{{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.08em}}td:nth-child(3){{max-width:320px;overflow-wrap:anywhere}}.empty,.note,footer{{color:var(--muted)}}.note{{margin:18px 2px}}footer{{margin-top:24px;font-size:12px}}
@media(max-width:750px){{.kpis{{grid-template-columns:repeat(2,1fr)}}.grid{{grid-template-columns:1fr}}.wide{{grid-column:auto}}.wrap{{padding:16px 12px 40px}}header{{padding:24px}}.kpi,.panel{{padding:16px}}.trend{{gap:4px}}.day small{{font-size:9px;writing-mode:vertical-rl;transform:rotate(180deg);margin:7px auto 0}}table{{min-width:0}}thead{{display:none}}tbody,tr,td{{display:block}}tr{{padding:12px 0;border-bottom:1px solid var(--line)}}td{{border:0;padding:3px 0;max-width:none!important}}td:before{{content:attr(data-label) " · ";color:var(--muted);font-size:12px}}}}
</style></head><body><main class="wrap">
<header><div class="eyebrow">Яндекс Музыка · отчёт бота</div><h1>Музыка, которой делятся</h1><p>Данные журнала на {generated}</p><div class="chips"><span>{period}</span><span>Участников: {len(user_links)}</span></div></header>
<div class="kpis"><div class="kpi"><span>Отправлено ссылок</span><strong>{len(records)}</strong></div>
<div class="kpi"><span>Добавлено треков</span><strong>{added_total}</strong></div>
<div class="kpi"><span>Уже были в плейлисте</span><strong>{skipped_total}</strong></div>
<div class="kpi"><span>Разных треков прислали</span><strong>{len(track_shares)}</strong></div>
<div class="kpi"><span>Исполнителей упомянули</span><strong>{len(artist_shares)}</strong></div>
<div class="kpi feature"><span>Самый популярный исполнитель</span><strong>{escape(top_artist)}</strong></div></div>
<div class="grid"><section class="panel wide"><h2>Активность за последние 14 дней · ссылки, МСК</h2><div class="trend">{trend}</div></section>
<section class="panel wide"><h2>Активность по времени</h2><p class="subtitle">{timeline_title}. {timeline_note}</p><div class="timeline-wrap"><div class="timeline">{timeline}</div></div></section>
<section class="panel"><h2>Что произошло с отправками</h2><p class="subtitle">Сумма статусов может быть больше числа ссылок: альбомы содержат несколько треков.</p><div class="stack">{outcome}</div><div class="legend"><span>Добавлено <b>{added_total}</b></span><span>Уже было <b>{skipped_total}</b></span><span>Ошибки <b>{max(0, failed_total - unsupported)}</b></span></div><p class="subtitle" style="margin:18px 0 0">Неподдерживаемых ссылок: {unsupported}</p></section>
{_chart("Кто присылает ссылки · отправки", [(user_labels[key], count) for key, count in user_links.most_common(10)])}
<section class="panel wide"><h2>Кто сколько загрузил</h2><p class="subtitle">Рейтинг по новым трекам. Одна ссылка на альбом может добавить несколько песен.</p><div class="table-wrap"><table><thead><tr><th>Участник</th><th>Добавлено</th><th>Ссылок</th><th>Уже было</th><th>Ошибок</th><th>Чаще присылал</th></tr></thead><tbody>{contributors}</tbody></table></div></section>
<section class="panel wide"><h2>Самый популярный исполнитель</h2><p class="subtitle">Исполнителей: {len(artist_shares)}. Отправки включают повторы и треки из альбомов.</p><div class="table-wrap"><table><thead><tr><th>Исполнитель</th><th>Отправок</th><th>Треков</th><th>Людей</th></tr></thead><tbody>{artists_table}</tbody></table></div></section>
<section class="panel wide"><h2>Какие треки чаще присылали</h2><p class="subtitle">Первые 20 из {len(track_shares)} разных треков. Повторные ссылки учитываются.</p><div class="table-wrap"><table><thead><tr><th>Трек</th><th>Отправок</th><th>Людей</th></tr></thead><tbody>{tracks_table}</tbody></table></div></section>
<section class="panel wide"><details><summary>Посмотреть все треки ({len(track_shares)})</summary><div class="table-wrap"><table><thead><tr><th>Трек</th><th>Отправок</th><th>Людей</th></tr></thead><tbody>{all_tracks}</tbody></table></div></details></section>
<section class="panel wide"><h2>Последние 30 ссылок</h2><div class="table-wrap"><table><thead><tr><th>Время UTC</th><th>Отправитель</th><th>Ссылка</th><th>Результат</th></tr></thead><tbody>{recent}</tbody></table></div></section></div>
<p class="note">Ошибок обработки: {failed_total}. {escape(note)}</p>
<footer>«Добавлено» и «уже было» берутся из результата обработки ссылки. Частота треков и исполнителей считается по отправкам, включая повторы; каждый указанный исполнитель получает один голос за отправленный трек. Люди сгруппированы по Telegram user_id, графики времени показаны по Москве (UTC+3).</footer>
</main></body></html>"""
    return html.encode("utf-8")
