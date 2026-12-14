"""Self-contained HTML report from the append-only submission journal."""

import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import urlparse


OLD_COUNTS = re.compile(r"добавлено: (\d+), уже было: (\d+), ошибок: (\d+)")
TRACK_IN_URL = re.compile(r"(?:^|/)track/(\d+)(?:$|/)")
MUSIC_HOSTS = {"music.yandex.ru", "music.yandex.com", "music.yandex.kz", "music.yandex.by"}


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
    user_labels = {}
    track_shares = Counter()
    track_labels = {}
    artist_shares = Counter()
    daily = Counter()
    added_total = skipped_total = failed_total = legacy = 0

    for record in records:
        user_id = record.get("user_id")
        user_key = str(user_id) if user_id is not None else "unknown"
        user_labels[user_key] = (
            f"@{record['username']}" if record.get("username") else
            str(record.get("name") or f"ID {user_key}")
        )
        added, skipped, failed = _counts(record)
        user_links[user_key] += 1
        user_added[user_key] += added
        added_total += added
        skipped_total += skipped
        failed_total += failed
        date = str(record.get("time_utc", ""))[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            daily[date] += 1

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
                track_labels.setdefault(track_id, f"Трек #{track_id}")
            continue

        for track in details:
            if not isinstance(track, dict) or not track.get("id"):
                continue
            track_id = str(track["id"])
            track_shares[track_id] += 1
            title = str(track.get("title") or f"Трек #{track_id}")
            artists = [str(name) for name in (track.get("artists") or []) if name]
            track_labels[track_id] = f"{title} — {', '.join(artists)}" if artists else title
            for artist in set(artists):
                artist_shares[artist] += 1

    contributor_rows = [
        (user_labels[key], count) for key, count in user_added.most_common(10) if count
    ]
    track_rows = [(track_labels[key], count) for key, count in track_shares.most_common(10)]
    artist_rows = artist_shares.most_common(10)
    top_artist = artist_rows[0][0] if artist_rows else "Пока нет данных"
    today = datetime.now(timezone.utc).date()
    days = [(today - timedelta(days=offset)).isoformat() for offset in range(13, -1, -1)]
    max_day = max((daily[day] for day in days), default=0) or 1
    trend = "".join(
        f'<div class="day" title="{day}: {daily[day]}"><span class="day-count">{daily[day] or ""}</span>'
        f'<div class="column"><i style="height:{daily[day] / max_day * 100:.1f}%"></i></div>'
        f'<small>{day[8:]}.{day[5:7]}</small></div>'
        for day in days
    )
    recent = "".join(
        "<tr>"
        f'<td data-label="Время UTC">{escape(str(record.get("time_utc", ""))[:16].replace("T", " "))}</td>'
        f'<td data-label="Отправитель">{escape(user_labels.get(str(record.get("user_id")), "Неизвестно"))}</td>'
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
    generated = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")

    html = f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Музыкальный отчёт</title><style>
:root{{--bg:#090d18;--card:#151d2f;--line:#29344a;--text:#f4f6fb;--muted:#a9b5ca;--mint:#78e6c6;--purple:#a995ff}}
*{{box-sizing:border-box}}body{{margin:0;background:radial-gradient(circle at 85% 0%,#263153 0,transparent 35%),var(--bg);color:var(--text);font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}}
.wrap{{max-width:1180px;margin:auto;padding:36px 22px 70px}}header{{padding:36px;border:1px solid var(--line);border-radius:26px;background:linear-gradient(125deg,#1d2b45,#182137 55%,#282044)}}
.eyebrow{{color:var(--mint);font-size:12px;letter-spacing:.18em;text-transform:uppercase;font-weight:800}}h1{{font-size:clamp(32px,5vw,58px);letter-spacing:-.04em;margin:10px 0 7px}}header p{{color:var(--muted);margin:0}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:18px 0}}.kpi,.panel{{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:22px}}
.kpi span{{display:block;color:var(--muted);font-size:13px}}.kpi strong{{display:block;font-size:34px;letter-spacing:-.04em;margin-top:8px}}.kpi.feature strong{{font-size:20px;line-height:1.2;color:var(--mint)}}
.grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}}.panel{{min-width:0}}.wide{{grid-column:1/-1}}h2{{margin:0 0 18px;font-size:20px;letter-spacing:-.02em}}
.rank{{margin:16px 0}}.rank-head{{display:flex;justify-content:space-between;gap:14px;margin-bottom:7px}}.rank-head span{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}.rank-head strong{{color:var(--mint)}}
.bar{{height:8px;background:#29334a;border-radius:20px;overflow:hidden}}.bar i{{display:block;height:100%;border-radius:20px;background:linear-gradient(90deg,var(--purple),var(--mint))}}
.trend{{display:flex;gap:10px;align-items:end;height:200px}}.day{{flex:1;min-width:0;text-align:center;color:var(--muted);font-size:11px}}.day-count{{display:block;height:18px}}.column{{height:132px;display:flex;align-items:end;background:#202b3e;border-radius:8px 8px 2px 2px;overflow:hidden}}.column i{{display:block;width:100%;background:linear-gradient(0deg,#806af5,var(--mint));border-radius:8px 8px 0 0}}.day small{{display:block;white-space:nowrap;margin-top:8px}}
.table-wrap{{overflow-x:auto}}table{{width:100%;border-collapse:collapse;min-width:760px}}th,td{{padding:11px 8px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}}th{{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.08em}}td:nth-child(3){{max-width:320px;overflow-wrap:anywhere}}.empty,.note,footer{{color:var(--muted)}}.note{{margin:18px 2px}}footer{{margin-top:24px;font-size:12px}}
@media(max-width:750px){{.kpis{{grid-template-columns:repeat(2,1fr)}}.grid{{grid-template-columns:1fr}}.wide{{grid-column:auto}}.wrap{{padding:16px 12px 40px}}header{{padding:24px}}.kpi,.panel{{padding:16px}}.trend{{gap:4px}}.day small{{font-size:9px;writing-mode:vertical-rl;transform:rotate(180deg);margin:7px auto 0}}table{{min-width:0}}thead{{display:none}}tbody,tr,td{{display:block}}tr{{padding:12px 0;border-bottom:1px solid var(--line)}}td{{border:0;padding:3px 0;max-width:none!important}}td:before{{content:attr(data-label) " · ";color:var(--muted);font-size:12px}}}}
</style></head><body><main class="wrap">
<header><div class="eyebrow">Яндекс Музыка · отчёт бота</div><h1>Музыка, которой делятся</h1><p>Данные журнала на {generated}</p></header>
<div class="kpis"><div class="kpi"><span>Отправлено ссылок</span><strong>{len(records)}</strong></div>
<div class="kpi"><span>Добавлено треков</span><strong>{added_total}</strong></div>
<div class="kpi"><span>Уже были в плейлисте</span><strong>{skipped_total}</strong></div>
<div class="kpi feature"><span>Самый популярный исполнитель</span><strong>{escape(top_artist)}</strong></div></div>
<div class="grid"><section class="panel wide"><h2>Активность за последние 14 дней · ссылки</h2><div class="trend">{trend}</div></section>
{_chart("Кто добавил больше всего · треки", contributor_rows)}
{_chart("Какие треки чаще присылают · отправки", track_rows)}
{_chart("Популярные исполнители · отправки треков", artist_rows)}
{_chart("Кто присылает ссылки · отправки", [(user_labels[key], count) for key, count in user_links.most_common(10)])}
<section class="panel wide"><h2>Последние 30 ссылок</h2><div class="table-wrap"><table><thead><tr><th>Время UTC</th><th>Отправитель</th><th>Ссылка</th><th>Результат</th></tr></thead><tbody>{recent}</tbody></table></div></section></div>
<p class="note">Ошибок обработки: {failed_total}. {escape(note)}</p>
<footer>Частота треков и исполнителей считается по отправкам, включая повторы; каждый указанный исполнитель получает один голос за отправленный трек. Добавления считаются только при подтверждённой записи в плейлист.</footer>
</main></body></html>"""
    return html.encode("utf-8")
