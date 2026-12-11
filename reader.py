"""NAYA Telegram reader.

Reads the latest posts of the public channels in channels.txt with the
owner's Telegram account (read-only) and writes one RSS file per channel
to feeds/. GWN's Apps Script reads those files like any other feed.

Secrets (GitHub Actions -> Settings -> Secrets): TG_API_ID, TG_API_HASH, TG_SESSION.
Nothing is ever posted, joined or sent from the account.
"""
import asyncio, os, json, html, datetime as dt
from email.utils import format_datetime
from telethon import TelegramClient
from telethon.sessions import StringSession

PER_CHANNEL = 20          # newest posts kept per feed
MAX_AGE_H = 24            # ignore posts older than this


def rss(name, title, items):
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<rss version="2.0"><channel>',
           f'<title>{html.escape(title)}</title>', f'<link>https://t.me/{name}</link>',
           f'<description>Public Telegram channel @{name}</description>']
    for it in items:
        out += ['<item>', f'<title>{html.escape(it["title"])}</title>',
                f'<link>{it["link"]}</link>', f'<guid>{it["link"]}</guid>',
                f'<pubDate>{it["date"]}</pubDate>',
                f'<description>{html.escape(it["text"])}</description>', '</item>']
    out.append('</channel></rss>')
    return '\n'.join(out)


async def main():
    names = [l.strip().lstrip('@') for l in open('channels.txt', encoding='utf-8')
             if l.strip() and not l.startswith('#')]
    sess = ''.join(os.environ.get('TG_SESSION', '').split())   # drop spaces/newlines from pasting
    a, b = os.environ.get('TG_API_ID', '').strip(), os.environ.get('TG_API_HASH', '').strip()
    if not a.isdigit() and b.isdigit():   # the two values were saved the other way round
        a, b = b, a
    if not a.isdigit():
        raise SystemExit('TG_API_ID must be the api_id number from my.telegram.org/apps')
    print(f'::notice::session length {len(sess)}, starts with a digit: {sess[:1].isdigit()}; api_id digits: {len(a)}; api_hash length: {len(b)}')  # no secret printed
    try:
        session = StringSession(sess)
    except Exception:
        raise SystemExit('TG_SESSION is not a valid session key - paste the content of naya_session.txt again')
    client = TelegramClient(session, int(a), b)
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit('Session is not authorized - run naya_login.py again.')
    os.makedirs('feeds', exist_ok=True)
    status, cutoff = {}, dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=MAX_AGE_H)
    for name in names:
        try:
            ent = await client.get_entity(name)
            items = []
            async for m in client.iter_messages(ent, limit=PER_CHANNEL):
                text = (m.message or '').strip()
                if not text or m.date < cutoff:
                    continue
                first = text.split('\n', 1)[0]
                items.append({'title': first[:200], 'text': text[:3000],
                              'link': f'https://t.me/{name}/{m.id}',
                              'date': format_datetime(m.date)})
            with open(f'feeds/{name}.xml', 'w', encoding='utf-8') as f:
                f.write(rss(name, getattr(ent, 'title', name), items))
            status[name] = {'ok': True, 'title': getattr(ent, 'title', ''), 'items': len(items)}
        except Exception as e:  # bad/private username: report, keep going
            status[name] = {'ok': False, 'error': type(e).__name__}
        await asyncio.sleep(1)
    await client.disconnect()
    with open('feeds/status.json', 'w', encoding='utf-8') as f:
        json.dump({'updated': dt.datetime.now(dt.timezone.utc).isoformat(), 'channels': status},
                  f, ensure_ascii=False, indent=1)
    print(json.dumps(status, ensure_ascii=False))


try:
    asyncio.run(main())
except SystemExit as e:
    print(f'::error::{e}'); raise
except Exception as e:  # show the reason on the public run page (no secrets in it)
    print(f'::error::{type(e).__name__}: {str(e)[:200]}'); raise
