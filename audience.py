"""Owner 2026-12-30 «في عدد دخول على المنتدى»: how many people see posts in the channel and in its forum. Read only, no AI, numbers only
(this repository is public: no names, no private titles). Written once a run to state/audience.json."""
import asyncio
import datetime as dt
import json
import os
import re
import statistics

from telethon.tl.functions.channels import GetFullChannelRequest


def summary(rows, now):
    """Median views by the age of the post. rows: (date, views, forwards)."""
    out = {}
    for name, lo, hi in (('under 1 h', 0, 1), ('1-6 h', 1, 6), ('6-24 h', 6, 24), ('1-3 days', 24, 72), ('3-7 days', 72, 168)):
        v = [r[1] for r in rows if lo <= (now - r[0]).total_seconds() / 3600 < hi and r[1] is not None]
        if v:
            out[name] = {'posts': len(v), 'median_views': round(statistics.median(v)), 'min': min(v), 'max': max(v)}
    return out


async def read(client, ent, days=7, limit=700):
    now = dt.datetime.now(dt.timezone.utc)
    rows, sample, own, people = [], [], 0, set()
    async for m in client.iter_messages(ent, limit=limit):
        if (now - m.date).total_seconds() > days * 86400:
            break
        if getattr(m, 'action', None):
            continue
        rows.append((m.date, getattr(m, 'views', None), getattr(m, 'forwards', None)))
        fw = getattr(m, 'fwd_from', None)
        if fw is not None and getattr(fw, 'channel_post', None):
            own += 1
        if getattr(m, 'sender_id', None):
            people.add(m.sender_id)
        if len(sample) < 25:
            sample.append({'id': m.id, 'at': m.date.strftime('%m-%d %H:%M'), 'views': getattr(m, 'views', None),
                           'from_post': getattr(fw, 'channel_post', None) if fw else None,
                           'topic': getattr(getattr(m, 'reply_to', None), 'reply_to_top_id', None) or getattr(getattr(m, 'reply_to', None), 'reply_to_msg_id', None)})
    return {'posts': len(rows), 'with_views': sum(r[1] is not None for r in rows), 'copies_of_channel_posts': own, 'senders': len(people),
            'by_age': summary(rows, now), 'latest': sample}


async def videos(client, channel, sources, log):
    """Owner 2026-12-31 «بطلت تنزل ڤيديوهات؟!»: how many posts a day carry a video, in the channel and in the sources. Read once, numbers only."""
    path, now = 'state/videos.json', dt.datetime.now(dt.timezone.utc)
    if os.path.exists(path):
        return
    kind = lambda m: 'video' if getattr(m, 'video', None) is not None else 'photo' if getattr(m, 'photo', None) is not None else 'text'
    out = {'at': now.isoformat(), 'channel_by_day': {}, 'sources_24h': {}}
    async for m in client.iter_messages(channel, limit=2500):
        if (now - m.date).days >= 8:
            break
        day = out['channel_by_day'].setdefault((m.date - dt.timedelta(hours=5)).strftime('%m-%d'), {})
        day[kind(m)] = day.get(kind(m), 0) + 1
    for name in sources:
        try:
            n = {}
            async for m in client.iter_messages(name, limit=200):
                if (now - m.date).total_seconds() > 86400:
                    break
                n[kind(m)] = n.get(kind(m), 0) + 1
            out['sources_24h'][name] = n
        except Exception as e:
            out['sources_24h'][name] = type(e).__name__
        await asyncio.sleep(3)
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    log('videos counted')


async def audience(client, channel, log):
    out = {'at': dt.datetime.now(dt.timezone.utc).isoformat()}
    try:
        full = await client(GetFullChannelRequest(channel))
        out['channel'] = {'members': full.full_chat.participants_count, **await read(client, channel)}
        gid = getattr(full.full_chat, 'linked_chat_id', None)
        groups = [c for c in full.chats if c.id == gid]
        out['linked_group'] = bool(gid)
        async for d in client.iter_dialogs(limit=400):      # a forum that is not linked to the channel: only one that carries the channel's name
            e = d.entity
            if getattr(e, 'megagroup', False) and e.id != gid and re.search(r'globe ?wire|\bGWN\b', (d.name or '') + ' ' + (getattr(e, 'username', '') or ''), re.I):
                groups.append(e)
        out['groups'] = []
        for g in groups[:3]:
            try:
                f = await client(GetFullChannelRequest(g))
                out['groups'].append({'linked': g.id == gid, 'forum': bool(getattr(g, 'forum', False)), 'public': bool(getattr(g, 'username', None)),
                                      'members': f.full_chat.participants_count, 'online': getattr(f.full_chat, 'online_count', None), **await read(client, g)})
            except Exception as e:
                out['groups'].append({'linked': g.id == gid, 'error': type(e).__name__})
    except Exception as e:
        out['error'] = type(e).__name__
    with open('state/audience.json', 'w', encoding='utf-8') as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    log('audience read', out.get('error') or f"channel {out.get('channel', {}).get('members')} groups {len(out.get('groups', []))}")
    return out
