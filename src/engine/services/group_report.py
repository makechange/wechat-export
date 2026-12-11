# -*- coding: utf-8 -*-
"""Date-range group daily report (deterministic, no AI).

Inspired by TraceMemo's 群聊日报 UX (today / yesterday / 7d + HTML export),
but stays local-first and model-free: stats, rankings, heatmap, keywords,
highlights, and silent-member analysis over an offline backup.
"""
from __future__ import annotations

import html
import os
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any, Optional

from engine.constants import DOW_NAMES, TZ
from engine.services.group_members import member_speaking_stats


PRESETS = (
    'today', 'yesterday', '7d', '30d', '90d', '180d', '365d', 'all', 'custom',
)


def _preset_days(preset: str) -> Optional[int]:
    mapping = {'7d': 7, '30d': 30, '90d': 90, '180d': 180, '365d': 365}
    return mapping.get((preset or '').strip().lower())


def resolve_date_range(
    preset: str = 'today',
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    *,
    today: Optional[date] = None,
) -> tuple[date, date, str]:
    """Return (start, end, label) inclusive dates in local TZ calendar days."""
    today = today or datetime.now(TZ).date()
    preset = (preset or 'today').strip().lower()
    if preset == 'yesterday':
        d = today - timedelta(days=1)
        return d, d, '昨日'
    if preset == '7d':
        return today - timedelta(days=6), today, '近 7 天'
    if preset == '30d':
        return today - timedelta(days=29), today, '近 30 天'
    days = _preset_days(preset)
    if days is not None:
        return today - timedelta(days=days - 1), today, f'近 {days} 天'
    if preset == 'all':
        # Wide calendar bounds; collect_messages uses start_ts/end_ts from caller.
        return date(2011, 1, 1), today, '全部记录'
    if preset == 'custom':
        if not start_date or not end_date:
            raise ValueError('自定义范围需要 start_date 与 end_date（YYYY-MM-DD）')
        s = date.fromisoformat(start_date)
        e = date.fromisoformat(end_date)
        if e < s:
            s, e = e, s
        return s, e, f'{s.isoformat()} ~ {e.isoformat()}'
    # today (default)
    return today, today, '今日'


def _day_bounds(
    start: date,
    end: date,
    *,
    preset: str = '',
) -> tuple[int, int]:
    if (preset or '').strip().lower() == 'all':
        start_ts = 0
        end_ts = int(datetime.now(TZ).timestamp())
        return start_ts, end_ts
    start_ts = int(datetime(start.year, start.month, start.day, tzinfo=TZ).timestamp())
    end_exclusive = datetime(end.year, end.month, end.day, tzinfo=TZ) + timedelta(days=1)
    end_ts = int(end_exclusive.timestamp()) - 1
    return start_ts, end_ts


def _char_count(content: Any) -> int:
    if not isinstance(content, str) or not content.strip() or content.startswith('['):
        return 0
    return len(content.strip())


def _rank_members(
    counter: Counter,
    total: int,
    *,
    limit: int = 20,
    extra: Optional[dict[str, dict[str, int]]] = None,
) -> list[dict[str, Any]]:
    extra = extra or {}
    rows: list[dict[str, Any]] = []
    for name, cnt in counter.most_common(limit):
        row: dict[str, Any] = {
            'name': name,
            'count': int(cnt),
            'share': round(cnt / total, 4) if total else 0.0,
        }
        if name in extra:
            row.update(extra[name])
        rows.append(row)
    return rows


def _compute_day_speaker_awards(
    day_edges: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Early bird = most days as first speaker; night owl = most days as last."""
    first_wins: Counter = Counter()
    last_wins: Counter = Counter()
    for edge in day_edges.values():
        fs = edge.get('first_speaker')
        ls = edge.get('last_speaker')
        if fs:
            first_wins[str(fs)] += 1
        if ls:
            last_wins[str(ls)] += 1

    def _award(counter: Counter, title: str) -> Optional[dict[str, Any]]:
        if not counter:
            return None
        name, days = counter.most_common(1)[0]
        return {
            'title': title,
            'name': name,
            'days': int(days),
            'detail': f'在 {days} 天里担任当日首条或末条发言',
        }

    early = _award(first_wins, '早起鸟')
    if early:
        early['detail'] = f'在 {early["days"]} 天里抢到了当日第一条发言'
    night = _award(last_wins, '夜猫子')
    if night:
        night['detail'] = f'在 {night["days"]} 天里发的是当日最后一条消息'
    return {
        'early_bird': early,
        'night_owl': night,
        'first_speaker_days': dict(first_wins),
        'last_speaker_days': dict(last_wins),
    }


def resolve_group_chat(decrypted_dir: str, chat: str) -> dict[str, Any]:
    """Resolve a group chat_info dict by username or display name."""
    tip = (chat or '').strip()
    if not tip:
        raise ValueError('缺少群聊参数 chat')
    if not tip.endswith('@chatroom') and '@chatroom' not in tip:
        # allow display name; still must resolve to a group
        pass

    all_chats: list[dict] = []
    try:
        from chat_list import scan_chats
        all_chats, _, _ = scan_chats(decrypted_dir)
    except Exception:
        all_chats = []
    if not all_chats:
        try:
            from web.routes.export_api import _scan_chats_flat
            all_chats = _scan_chats_flat(decrypted_dir, tip)
        except Exception:
            all_chats = []

    tip_l = tip.lower()
    chat_info = None
    for c in all_chats or []:
        if c.get('username') == tip or c.get('display_name') == tip:
            chat_info = c
            break
    if not chat_info:
        fuzzy = [
            c for c in (all_chats or [])
            if tip_l in (c.get('display_name') or '').lower()
            or tip_l in (c.get('username') or '').lower()
        ]
        groups = [c for c in fuzzy if (c.get('username') or '').endswith('@chatroom') or c.get('is_group')]
        pool = groups or fuzzy
        if len(pool) == 1:
            chat_info = pool[0]
        elif not pool:
            raise ValueError('未找到群聊：%s' % tip)
        else:
            raise ValueError(
                '匹配到多个会话，请使用精确 username：%s'
                % ', '.join((c.get('username') or '?') for c in pool[:8])
            )

    uname = chat_info.get('username') or tip
    if not (uname.endswith('@chatroom') or chat_info.get('is_group')):
        raise ValueError('请选择群聊（当前匹配到非群会话）')
    return chat_info


def build_group_report(
    decrypted_dir: str,
    chat: str,
    *,
    preset: str = 'today',
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    highlight_limit: int = 12,
    report_kind: str = 'daily',
    rank_limit: int = 20,
) -> dict[str, Any]:
    """Build a deterministic group daily report dict.

    ``report_kind='leaderboard'`` adds 风云榜 fields (字数榜、按日首尾发言奖、近 30 天榜等)。
    """
    from chat_export import collect_messages

    chat_info = resolve_group_chat(decrypted_dir, chat)
    uname = chat_info.get('username') or chat
    display = chat_info.get('display_name') or uname
    preset_n = (preset or 'today').strip().lower()
    start_d, end_d, label = resolve_date_range(preset_n, start_date, end_date)
    start_ts, end_ts = _day_bounds(start_d, end_d, preset=preset_n)

    messages = collect_messages(chat_info, start_ts=start_ts, end_ts=end_ts, keyword=None)

    kind = (report_kind or 'daily').strip().lower()
    rank_limit = max(3, min(int(rank_limit or 20), 100))
    recent_cutoff = end_ts - 30 * 86400 if end_ts else 0

    hourly = Counter()
    dow = Counter()
    type_counter = Counter()
    member_counter: Counter = Counter()
    member_chars: Counter = Counter()
    member_media: Counter = Counter()
    member_counter_recent: Counter = Counter()
    active_days: set[str] = set()
    texts: list[str] = []
    highlights: list[dict[str, Any]] = []
    me_count = 0
    peer_count = 0
    media = stickers = voice = 0
    matrix = [[0] * 24 for _ in range(7)]
    system_skipped = 0
    day_edges: dict[str, dict[str, Any]] = {}
    min_seen_ts: Optional[int] = None
    max_seen_ts: Optional[int] = None

    for m in messages:
        if m.get('is_system'):
            system_skipped += 1
            continue
        ts = int(m.get('create_time') or 0)
        if not ts:
            continue
        try:
            dt = datetime.fromtimestamp(ts, tz=TZ)
        except (OSError, ValueError):
            continue
        if min_seen_ts is None or ts < min_seen_ts:
            min_seen_ts = ts
        if max_seen_ts is None or ts > max_seen_ts:
            max_seen_ts = ts
        hourly[dt.hour] += 1
        dow[dt.weekday()] += 1
        day_key = dt.date().isoformat()
        active_days.add(day_key)
        matrix[dt.weekday()][dt.hour] += 1

        tname = str(m.get('type_name') or m.get('type') or '其他')
        type_counter[tname] += 1
        is_media = tname in ('图片', '视频', '3', '43')
        is_sticker = ('表情' in tname) or tname in ('47',)
        is_voice = tname in ('语音', '34')
        if is_media:
            media += 1
        if is_sticker:
            stickers += 1
        if is_voice:
            voice += 1

        is_me = bool(m.get('is_me'))
        content = m.get('text') or ''
        if is_me:
            me_count += 1
            member_label = '我'
        else:
            peer_count += 1
            member_label = (m.get('sender') or '未知').strip() or '未知'
        member_counter[member_label] += 1
        member_chars[member_label] += _char_count(content)
        if ts >= recent_cutoff:
            member_counter_recent[member_label] += 1
        if is_media or is_sticker:
            member_media[member_label] += 1

        edge = day_edges.get(day_key)
        if edge is None:
            day_edges[day_key] = {
                'first_ts': ts,
                'first_speaker': member_label,
                'last_ts': ts,
                'last_speaker': member_label,
            }
        else:
            if ts < edge['first_ts']:
                edge['first_ts'] = ts
                edge['first_speaker'] = member_label
            if ts > edge['last_ts']:
                edge['last_ts'] = ts
                edge['last_speaker'] = member_label

        if isinstance(content, str) and content.strip() and not content.startswith('['):
            texts.append(content.strip())
            highlights.append({
                'time': dt.strftime('%m-%d %H:%M'),
                'ts': ts,
                'sender': member_label,
                'text': content.strip()[:240],
                'score': len(content.strip()),
            })

    if preset_n == 'all' and min_seen_ts and max_seen_ts:
        start_d = datetime.fromtimestamp(min_seen_ts, tz=TZ).date()
        end_d = datetime.fromtimestamp(max_seen_ts, tz=TZ).date()
        label = '全部记录'

    total = me_count + peer_count
    peak_hour = hourly.most_common(1)[0][0] if hourly else None
    peak_dow = dow.most_common(1)[0][0] if dow else None
    peak_dow_name = (
        DOW_NAMES[peak_dow]
        if peak_dow is not None and 0 <= peak_dow < len(DOW_NAMES)
        else None
    )

    keywords: list[dict[str, Any]] = []
    top_keyword = None
    try:
        import jieba
        from stopwords import filter_words, is_meaningful
        word_counter: Counter = Counter()
        for text in texts:
            for word in jieba.cut(text):
                word = word.strip()
                keep, weight = is_meaningful(word)
                if keep:
                    word_counter[word] += weight
        filtered = filter_words(word_counter, total or 1)[:60]
        if filtered:
            max_c = filtered[0][1] or 1
            keywords = [
                {'word': w, 'count': int(c), 'weight': float(c) / float(max_c)}
                for w, c in filtered
            ]
            top_keyword = {'word': filtered[0][0], 'count': int(filtered[0][1])}
    except Exception:
        pass

    member_extra = {
        name: {
            'media_count': int(member_media.get(name, 0)),
            'char_count': int(member_chars.get(name, 0)),
        }
        for name in member_counter
    }
    list_limit = rank_limit if kind == 'leaderboard' else 40
    members_ranked = _rank_members(
        member_counter, total, limit=list_limit, extra=member_extra,
    )

    # Prefer longer text snippets as "highlights"
    highlights.sort(key=lambda h: (-h['score'], -h['ts']))
    lim = max(0, int(highlight_limit))
    highlights = [
        {k: v for k, v in h.items() if k != 'score'}
        for h in highlights[:lim]
    ]

    speaking = member_speaking_stats(
        decrypted_dir=decrypted_dir,
        chatroom_id=uname,
        speaker_counts=dict(member_counter),
    )
    roster_n = int(speaking.get('roster_member_count') or 0)
    awards = _compute_day_speaker_awards(day_edges) if kind == 'leaderboard' else {}
    char_total = sum(member_chars.values())
    members_by_chars = _rank_members(
        member_chars,
        char_total or 1,
        limit=rank_limit if kind == 'leaderboard' else 40,
        extra={n: {'message_count': int(member_counter.get(n, 0))} for n in member_chars},
    )
    recent_total = sum(member_counter_recent.values())
    members_recent = _rank_members(
        member_counter_recent,
        recent_total or 1,
        limit=rank_limit if kind == 'leaderboard' else 40,
    )

    leaderboard = None
    if kind == 'leaderboard':
        podium = members_ranked[:3]
        leaderboard = {
            'podium': podium,
            'members_top': members_ranked,
            'members_by_chars': members_by_chars,
            'members_recent_30d': members_recent,
            'recent_window_days': 30,
            'awards': awards,
            'weekday_totals': [int(dow.get(i, 0)) for i in range(7)],
            'hourly_totals': [int(hourly.get(h, 0)) for h in range(24)],
        }

    return {
        'ok': True,
        'chat_id': uname,
        'display_name': display,
        'preset': preset_n,
        'report_kind': kind,
        'range_label': label,
        'start_date': start_d.isoformat(),
        'end_date': end_d.isoformat(),
        'start_ts': start_ts,
        'end_ts': end_ts,
        'generated_at': datetime.now(TZ).isoformat(timespec='seconds'),
        'overview': {
            'total_messages': total,
            'active_days': len(active_days),
            'messages_per_day': round(total / max(len(active_days), 1), 2),
            'unique_speakers': len(member_counter),
            'roster_members': roster_n,
            'total_characters': int(char_total),
            'me_messages': me_count,
            'peer_messages': peer_count,
            'media_count': media,
            'sticker_count': stickers,
            'voice_count': voice,
            'system_skipped': system_skipped,
            'peak_hour': peak_hour,
            'peak_weekday': peak_dow_name,
        },
        'members': members_ranked,
        'types': [{'name': n, 'count': int(c)} for n, c in type_counter.most_common(12)],
        'hourly': [int(hourly.get(h, 0)) for h in range(24)],
        'heatmap': {
            'weekday_labels': list(DOW_NAMES),
            'hour_labels': [f'{h:02d}' for h in range(24)],
            'matrix': matrix,
            'total_messages': total,
        },
        'keywords': keywords,
        'top_keyword': top_keyword,
        'highlights': highlights,
        'speaking': speaking,
        'leaderboard': leaderboard,
        'note': (
            '本报告为本地确定性统计（无 AI 总结）。'
            '沉默成员依赖通讯录成员解析；解析不全时含义见 speaking.limitations。'
            + (' 风云榜含按日首末条发言统计（早起鸟/夜猫子）。' if kind == 'leaderboard' else '')
        ),
    }


def build_group_leaderboard(
    decrypted_dir: str,
    chat: str,
    **kwargs: Any,
) -> dict[str, Any]:
    """Alias for leaderboard-style group analytics (对标群聊发言风云榜)."""
    kwargs.setdefault('report_kind', 'leaderboard')
    kwargs.setdefault('rank_limit', 20)
    kwargs.setdefault('highlight_limit', 0)
    return build_group_report(decrypted_dir, chat, **kwargs)


def render_group_leaderboard_html(report: dict[str, Any]) -> str:
    """Long-form offline HTML for 群聊发言风云榜."""
    if (report.get('report_kind') or '') != 'leaderboard':
        report = {**report, 'report_kind': 'leaderboard'}
    lb = report.get('leaderboard') or {}
    ov = report.get('overview') or {}
    display = html.escape(str(report.get('display_name') or ''))
    label = html.escape(str(report.get('range_label') or ''))
    start = html.escape(str(report.get('start_date') or ''))
    end = html.escape(str(report.get('end_date') or ''))
    awards = lb.get('awards') or {}
    early = awards.get('early_bird') or {}
    night = awards.get('night_owl') or {}

    def _rank_table(
        rows: list[dict],
        count_key: str = 'count',
        share: bool = True,
    ) -> str:
        if not rows:
            return '<p class="muted">暂无数据</p>'
        max_c = max(int(r.get(count_key) or 0) for r in rows) or 1
        out = ['<table class="rank"><thead><tr><th>#</th><th>成员</th><th></th><th>数值</th>'
               + ('<th>占比</th>' if share else '') + '</tr></thead><tbody>']
        for i, r in enumerate(rows, 1):
            name = html.escape(str(r.get('name') or ''))
            cnt = int(r.get(count_key) or 0)
            w = round(100.0 * cnt / max_c, 1)
            pct = ''
            if share and r.get('share') is not None:
                pct = f'<td>{100.0 * float(r["share"]):.1f}%</td>'
            out.append(
                f'<tr><td>{i}</td><td class="nm">{name}</td>'
                f'<td><motion class="bar" style="width:{w}%"></span></td>'
                f'<td class="num">{cnt:,}</td>{pct}</tr>'
            )
        out.append('</tbody></table>')
        return ''.join(out).replace('<motion class="bar"', '<span class="bar"')

    podium = lb.get('podium') or []
    podium_html = ''.join(
        f'<div class="pod p{i+1}"><div class="rk">{i+1}</div>'
        f'<div class="nm">{html.escape(str(p.get("name") or ""))}</div>'
        f'<div class="ct">{int(p.get("count") or 0):,} 条</div></div>'
        for i, p in enumerate(podium)
    )

    def _bars(values: list[int], labels: list[str]) -> str:
        m = max(values) if values else 1
        parts = []
        for lab, v in zip(labels, values):
            w = round(100.0 * v / m, 1) if m else 0
            parts.append(
                f'<div class="barcol"><motion class="col" style="height:{w}%"></span>'
                f'<div class="bl">{html.escape(lab)}</div><div class="bv">{v}</div></div>'
            )
        return '<div class="barchart">' + ''.join(parts).replace('<motion class="col"', '<span class="col"') + '</div>'

    wl = list(DOW_NAMES)
    weekday_html = _bars(lb.get('weekday_totals') or [0] * 7, wl)
    hourly_vals = lb.get('hourly_totals') or [0] * 24
    hourly_html = _bars(hourly_vals, [f'{h}' for h in range(24)])

    award_html = ''
    if early or night:
        award_html = '<div class="awards">'
        if early:
            award_html += (
                f'<div class="award"><div class="at">🌅 早起鸟</div>'
                f'<div class="an">{html.escape(str(early.get("name") or ""))}</div>'
                f'<div class="ad">{html.escape(str(early.get("detail") or ""))}</div></div>'
            )
        if night:
            award_html += (
                f'<div class="award"><div class="at">🌙 夜猫子</div>'
                f'<div class="an">{html.escape(str(night.get("name") or ""))}</div>'
                f'<div class="ad">{html.escape(str(night.get("detail") or ""))}</div></div>'
            )
        award_html += '</div>'

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>群聊发言风云榜 — {display}</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;
  margin:0;padding:24px;background:linear-gradient(180deg,#1a0a2e 0%,#0d1117 40%);
  color:#f0f0f0;line-height:1.5}}
.wrap{{max-width:960px;margin:0 auto}}
h1{{font-size:26px;margin:0 0 6px}}
.sub{{color:#a78bfa;font-size:14px;margin:0 0 20px}}
.stats{{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:12px;margin:0 0 24px}}
.stat{{background:rgba(255,255,255,0.06);border:1px solid rgba(167,139,250,0.35);padding:16px;text-align:center}}
.stat .v{{font-size:28px;font-weight:800;color:#c4b5fd}}
.stat .l{{font-size:12px;color:#94a3b8;margin-top:4px}}
.section{{background:rgba(0,0,0,0.35);border:1px solid rgba(255,255,255,0.08);padding:20px;margin:0 0 20px}}
.section h2{{margin:0 0 14px;font-size:18px;color:#f472b6}}
.podium{{display:flex;gap:12px;justify-content:center;align-items:flex-end;margin-bottom:16px}}
.pod{{flex:1;max-width:160px;text-align:center;padding:16px 8px;background:rgba(167,139,250,0.12);border:1px solid #7c3aed}}
.pod.p1{{order:2;min-height:120px;background:rgba(250,204,21,0.15);border-color:#eab308}}
.pod.p2{{order:1}}.pod.p3{{order:3}}
.pod .rk{{font-size:32px;font-weight:800;color:#a78bfa}}.p1 .rk{{color:#facc15}}
.awards{{display:flex;gap:16px;flex-wrap:wrap;margin:12px 0}}
.award{{flex:1;min-width:200px;padding:14px;background:rgba(56,189,248,0.08);border:1px solid #38bdf8}}
.at{{font-weight:700}}.an{{font-size:20px;margin:6px 0}}.ad{{font-size:12px;color:#94a3b8}}
table.rank{{width:100%;border-collapse:collapse;font-size:13px}}
table.rank td,table.rank th{{padding:8px 6px;border-bottom:1px solid rgba(255,255,255,0.06)}}
table.rank .nm{{max-width:120px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
table.rank .bar{{display:block;height:10px;background:linear-gradient(90deg,#a78bfa,#f472b6)}}
.barchart{{display:flex;align-items:flex-end;gap:4px;height:180px;padding-top:8px;overflow-x:auto}}
.barcol{{flex:1;min-width:28px;text-align:center;display:flex;flex-direction:column;align-items:center;height:100%}}
.barcol .col{{width:100%;max-width:36px;background:linear-gradient(180deg,#c4b5fd,#7c3aed);
  margin-top:auto;min-height:2px}}
.barcol .bl{{font-size:10px;color:#94a3b8;margin-top:6px}}
.barcol .bv{{font-size:10px}}
.muted{{color:#64748b}}
.note{{font-size:12px;color:#64748b;margin-top:24px}}
</style></head><body><div class="wrap">
<h1>{display} · 发言风云榜</h1>
<p class="sub">{display} · {label}（{start} ~ {end}）</p>
<div class="stats">
<div class="stat"><div class="v">{int(ov.get("total_messages") or 0):,}</div><div class="l">总消息</div></div>
<div class="stat"><div class="v">{int(ov.get("active_days") or 0):,}</div><div class="l">活跃天数</div></div>
<div class="stat"><div class="v">{int(ov.get("unique_speakers") or 0):,}</div><div class="l">发言人数</div></div>
<div class="stat"><div class="v">{int(ov.get("roster_members") or 0) or "—"}</div><div class="l">群成员(通讯录)</div></div>
<div class="stat"><div class="v">{ov.get("messages_per_day") or 0}</div><div class="l">日均消息</div></div>
<div class="stat"><div class="v">{int(ov.get("total_characters") or 0):,}</div><div class="l">总字数</div></div>
</div>
{award_html}
<div class="section"><h2>发言 Top 3</h2><div class="podium">{podium_html or '<p class="muted">暂无</p>'}</div></div>
<div class="section"><h2>发言条数排行 Top 20</h2>{_rank_table(lb.get("members_top") or [])}</div>
<div class="section"><h2>发言字数排行 Top 20</h2>{_rank_table(lb.get("members_by_chars") or [], count_key="count")}</div>
<div class="section"><h2>近 30 天活跃 Top 20</h2>{_rank_table(lb.get("members_recent_30d") or [])}</div>
<div class="section"><h2>按星期分布</h2>{weekday_html}</div>
<div class="section"><h2>按小时分布</h2>{hourly_html}</div>
<p class="note">{html.escape(str(report.get("note") or ""))}</p>
</div></body></html>"""


def render_group_report_html(report: dict[str, Any]) -> str:
    """Self-contained offline HTML for a group daily report."""
    if (report.get('report_kind') or '') == 'leaderboard':
        return render_group_leaderboard_html(report)
    ov = report.get('overview') or {}
    display = html.escape(str(report.get('display_name') or report.get('chat_id') or ''))
    label = html.escape(str(report.get('range_label') or ''))
    start = html.escape(str(report.get('start_date') or ''))
    end = html.escape(str(report.get('end_date') or ''))
    generated = html.escape(str(report.get('generated_at') or ''))

    def _pills(items: list[tuple[str, Any]]) -> str:
        parts = []
        for title, val in items:
            parts.append(
                f'<div class="pill"><div class="pv">{html.escape(str(val))}</div>'
                f'<div class="pl">{html.escape(title)}</div></div>'
            )
        return '<div class="pills">' + ''.join(parts) + '</div>'

    def _rank(rows: list[dict], name_key='name', count_key='count') -> str:
        if not rows:
            return '<p class="muted">暂无数据</p>'
        max_c = max(int(r.get(count_key) or 0) for r in rows) or 1
        out = ['<div class="rank">']
        for i, r in enumerate(rows, 1):
            name = html.escape(str(r.get(name_key) or ''))
            cnt = int(r.get(count_key) or 0)
            w = round(100.0 * cnt / max_c, 1)
            out.append(
                f'<div class="rr"><span class="ri">{i}</span>'
                f'<span class="rn">{name}</span>'
                f'<span class="rt"><span style="width:{w}%"></span></span>'
                f'<span class="rv">{cnt}</span></div>'
            )
        out.append('</div>')
        return ''.join(out)

    members_html = _rank(report.get('members') or [])
    silent = (report.get('speaking') or {}).get('silent_members') or []
    silent_html = _rank(
        [{'name': s.get('display_name'), 'count': 0} for s in silent[:40]],
    ) if silent else '<p class="muted">窗口内成员均有发言，或成员名单不可用</p>'
    if silent:
        # show names without fake bars
        silent_html = '<ul class="silent">' + ''.join(
            f'<li>{html.escape(str(s.get("display_name") or s.get("wxid") or ""))}</li>'
            for s in silent[:60]
        ) + '</ul>'

    kw = report.get('keywords') or []
    kw_html = '<div class="cloud">' + ''.join(
        f'<span style="font-size:{12 + int((k.get("weight") or 0) * 22)}px">'
        f'{html.escape(str(k.get("word") or ""))}</span>'
        for k in kw[:40]
    ) + '</div>' if kw else '<p class="muted">暂无关键词</p>'

    hl = report.get('highlights') or []
    hl_html = ''.join(
        '<div class="hl"><div class="hm">'
        f'{html.escape(str(h.get("time") or ""))} · {html.escape(str(h.get("sender") or ""))}'
        f'</div><div class="ht">{html.escape(str(h.get("text") or ""))}</div></div>'
        for h in hl
    ) or '<p class="muted">暂无文本摘录</p>'

    limitations = (report.get('speaking') or {}).get('limitations') or []
    lim_html = ''.join(f'<li>{html.escape(str(x))}</li>' for x in limitations)

    types = report.get('types') or []
    types_html = _rank(types, name_key='name', count_key='count')

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>群聊日报 — {display}</title>
<style>
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Noto Sans SC",sans-serif;
  margin:0;padding:24px;background:#0b1411;color:#e8f7ee;line-height:1.55}}
.wrap{{max-width:880px;margin:0 auto}}
h1{{font-size:22px;margin:0 0 4px}}
.sub{{color:#8fb9a6;font-size:13px;margin:0 0 18px}}
.card{{background:#143028;border:1px solid #2f6b54;padding:16px 18px;margin:0 0 14px}}
.card h2{{font-size:16px;margin:0 0 10px;color:#ff7a45}}
.pills{{display:flex;flex-wrap:wrap;gap:10px}}
.pill{{flex:1;min-width:100px;background:#0a1612;border:1px solid #2f6b54;padding:12px}}
.pv{{font-size:22px;font-weight:700}}.pl{{font-size:11px;color:#8fb9a6;margin-top:2px}}
.rank .rr{{display:flex;align-items:center;gap:8px;margin:0 0 6px;font-size:13px}}
.ri{{width:24px;color:#8fb9a6;text-align:right}}.rn{{width:120px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.rt{{flex:1;height:12px;background:#0a1612;border:1px solid #2f6b54}}
.rt>span{{display:block;height:100%;background:#ff7a45}}.rv{{width:48px;text-align:right}}
.cloud span{{display:inline-block;padding:2px 6px;color:#e04570}}
.hl{{border-bottom:1px solid #2f6b54;padding:8px 0}}.hm{{font-size:12px;color:#8fb9a6}}
.ht{{white-space:pre-wrap;word-break:break-word}}
.silent{{margin:0;padding-left:18px;columns:2;gap:24px}}
.muted{{color:#8fb9a6;font-size:13px}}
.note{{font-size:12px;color:#8fb9a6}}
ul.lim{{font-size:12px;color:#f4a261;margin:8px 0 0;padding-left:18px}}
</style></head><body><div class="wrap">
<h1>{display}</h1>
<p class="sub">群聊日报 · {label}（{start} ~ {end}）· 生成于 {generated}</p>
<div class="card"><h2>概览</h2>
{_pills([
    ('总消息', ov.get('total_messages', 0)),
    ('发言人数', ov.get('unique_speakers', 0)),
    ('活跃天数', ov.get('active_days', 0)),
    ('日均', ov.get('messages_per_day', 0)),
    ('图片/视频', ov.get('media_count', 0)),
    ('语音', ov.get('voice_count', 0)),
    ('最活跃时段', (str(ov.get('peak_hour')) + ':00') if ov.get('peak_hour') is not None else '—'),
    ('最活跃星期', ov.get('peak_weekday') or '—'),
])}
</div>
<div class="card"><h2>发言排行</h2>{members_html}</div>
<div class="card"><h2>沉默成员</h2>{silent_html}
<ul class="lim">{lim_html}</ul></div>
<div class="card"><h2>消息类型</h2>{types_html}</div>
<div class="card"><h2>关键词</h2>{kw_html}</div>
<div class="card"><h2>文本摘录</h2>{hl_html}</div>
<p class="note">{html.escape(str(report.get('note') or ''))}</p>
</div></body></html>
"""


def save_group_report_html(report: dict[str, Any], out_dir: str) -> str:
    """Write HTML to out_dir and return absolute path."""
    os.makedirs(out_dir, exist_ok=True)
    safe = re_safe_name(str(report.get('display_name') or report.get('chat_id') or 'group'))
    fname = f"group_report_{safe}_{report.get('start_date')}_{report.get('end_date')}.html"
    path = os.path.join(out_dir, fname)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(render_group_report_html(report))
    return path


def re_safe_name(name: str, max_len: int = 40) -> str:
    import re as _re
    s = _re.sub(r'[\\/:*?"<>|\s]+', '_', name).strip('_')
    return (s or 'group')[:max_len]
