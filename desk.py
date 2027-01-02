"""NAYA fast breaking desk (runs in GitHub Actions).

Every LOOP_S seconds, for up to RUN_MIN minutes per job:
  1. reads the public Telegram channels (owner's account, read-only) and the RSS feeds,
  2. keeps items under MAX_AGE_MIN minutes old that were not seen before,
  3. Claude: classify -> write (wire style) -> deterministic checks -> fact-check (one rewrite allowed),
  4. sends passing alerts to the owner's chat with the NAYA bot (mode ON) or saves them as drafts (mode TEST).
Also rewrites feeds/<channel>.xml so GWN's Apps Script keeps working.

Mode: desk_mode.txt = ON | TEST | OFF. Posting window: 11:00-24:00 New York time.
Each breaking (🔴) post also goes to the owner as a short draft for X, through a separate bot (X_BOT_TOKEN, @TeleXBridge_bot).
Secrets: TG_API_ID, TG_API_HASH, TG_SESSION, ANTHROPIC_API_KEY, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, X_BOT_TOKEN.
No secret is ever printed.
"""
import ownlines
import threading
import asyncio, datetime as dt, hashlib, html, json, math, multiprocessing, os, queue, re, subprocess, time
from email.utils import format_datetime
from zoneinfo import ZoneInfo

import feedparser, requests
from telethon import TelegramClient, events
from telethon.tl.functions.channels import JoinChannelRequest, LeaveChannelRequest
from telethon.tl.functions.account import UpdateNotifySettingsRequest
from telethon.tl.types import InputNotifyPeer, InputPeerNotifySettings
from telethon.sessions import StringSession

RUN_MIN = 50            # one job runs this long, then starts the next job itself (no gaps)
LOOP_S = 5              # new website items are picked up this often (Telegram's own full round has its own pace: FULL_EVERY_S)
MAX_AGE_MIN = 60        # fresh news only
# owner 2026-12-29 «ولا تحليل اجا»: these outlets publish essays in the early morning, so the one-hour rule dropped nearly all of them.
# Their items stay eligible for analysis posts for 14 hours; anything of theirs over an hour old can never become news.
# owner 2026-12-30 «مافي مقالات عربية إلا من النهار»: Arabic outlets whose articles are free to read; used for articles only, never for news
# owner 2027-01-01 «بدي مقالات منوعة… رأي ورأي معاكس»: Al-Ahed (Hezbollah's own site), As-Safir Al-Arabi and Middle East Eye's opinion pages joined them
ARTICLE_ONLY = {'Almodon', '180Post', 'Majalla', 'AlAhed', 'AssafirArabi', 'MEE'}
ARTICLE_CAMP = {'AlAhed': 'with', 'Annahar': 'against', 'Almodon': 'against', 'Majalla': 'against'}   # where the outlet's opinion pages stand on Hezbollah; the others count as neither
ANALYSIS_SOURCES = {'Foreign Policy', 'ProPublica', 'The Atlantic', 'National Review', 'The Nation'} | ARTICLE_ONLY
ARTICLE_PATHS = {'Almodon': '/politics/|/opinion/|/arabworld/', 'Majalla': '/node/', 'MEE': '/opinion/'}   # sport, culture, videos and the like never reach the paid sorter
ANALYSIS_AGE_MIN = 14 * 60


def age_limit(x):
    return ANALYSIS_AGE_MIN if x['src'] in ANALYSIS_SOURCES else MAX_AGE_MIN


MAX_PER_LOOP = 8
CORROBORATE = set(json.load(open('sources.json', encoding='utf-8')).get('telegram_corroborate', []))   # owner 2026-12-17: low-reliability channels need a second source
REGION_CAPS = {'russia_ukraine': 5, 'israel_palestine': 15, 'lebanon': 15, 'syria_iraq': 10, 'iran': 9, 'yemen': 9}   # owner 2026-12-21: «Ukraine is dominant» — 2026-12-29: now in her second tier, so 5 an hour of which 3 routine
# owner 2026-12-29 «الأخبار غير منوعة بالمرة»: seven in ten drafts were six conflicts. Routine posts (below 4/5) get fewer places per hour there, so
# the others are seen; urgent news keeps the caps above.
# Her order of coverage (2026-12-29, 5:22 PM): 1 Lebanon, Palestine, Israel, Iran, Syria, Iraq, Yemen; 2 USA, Russia, Ukraine, China;
# 3 the Gulf, Türkiye, Egypt, Europe, Taiwan, the Koreas; 4 everything else.
TIERS = [{'lebanon', 'israel_palestine', 'iran', 'syria_iraq', 'yemen'}, {'usa', 'russia_ukraine', 'china'},
         {'gulf', 'turkey', 'egypt_northafrica', 'europe', 'taiwan_korea'}]
ROUTINE_CAPS = {'israel_palestine': 6, 'lebanon': 5, 'iran': 4, 'syria_iraq': 4, 'yemen': 3, 'usa': 4, 'russia_ukraine': 3, 'china': 3,
                'europe': 3, 'gulf': 2, 'turkey': 2, 'egypt_northafrica': 2, 'taiwan_korea': 2, 'asia': 2, 'africa': 2, 'sudan': 2, 'americas': 1, 'global': 4}


def tier(region):
    return next((n for n, t in enumerate(TIERS, 1) if region in t), 4)



CUBA = re.compile(r'\bcuba|havana|كوبا|هافانا|کوبا|هاوانا|קובה|הוואנה|куб[аеуы]|гаван|\bküba', re.I)
CUBA_CAP = 3        # routine posts an hour on the story that filled a quarter of 2026-12-28; it has its own places, not Latin America's
ECON_CAP = 4      # owner 2026-12-28 «yes add economy»: when a region is full (US politics fills it daily), economy news still gets this many places an hour
REGION_CAP = 7    # per region per hour, unless 5/5 (owner 2026-12-17: variety, not only Russia/Ukraine/Iran)
PRIORITY_SOURCES = {'Al Jadeed', 'lebanondebate', 'Lebanon 24', 'almanarnews'}   # owner 2026-12-22: source priority — first in line, no hourly cap, from 2/5
SOURCE_CAP = 6    # per source per hour, unless 5/5
SOURCE_CAPS = {'Zeteobot': 10}   # 2026-12-28 (owner «أخبار كاملة»): it gathers many channels, and 6 an hour left out major stories
HOT_REGIONS = {'lebanon', 'israel_palestine'}   # owner 2026-12-27 «لبنان واسرائيل هنه الخبر الساخن»: first in line, never slowed by pacing
TOP_REGIONS = {'israel_palestine', 'lebanon', 'syria_iraq', 'iran', 'yemen', 'sudan'}   # owner 2026-12-26 (channel views): Palestine/Israel first, then Lebanon, Iraq, Iran, Sudan
LOW_REGIONS = {}   # 2026-12-29: Latin America is in her fourth tier, one routine post an hour. Before:   # owner 2026-12-26 22:10: USA is a priority again (Middle East, USA, then major world news)   # owner 2026-12-26: the most important US domestic/foreign affairs (3/5+); Latin America only 4/5+
ARAB_REGIONS = {'sudan', 'israel_palestine', 'lebanon', 'syria_iraq', 'yemen', 'gulf', 'egypt_northafrica'}   # owner 2026-12-21: Palestine, Lebanon and the Arab world must all come through (2/5 and up there)
# owner 2027-01-01, 5:37 PM «هلأ ركز على ايران بسرعة»: until midnight New York, important Iran news goes first and no hourly limit holds it. Repeat and source checks stay.
FOCUS_UNTIL = dt.datetime(2027, 1, 2, 0, 5, tzinfo=ZoneInfo('America/New_York')).timestamp()
FOCUS_WORDS = re.compile(r'إيران|ايران|طهران|الحرس الثوري|(?<!\w)[بف]?ي? ?مشهد(?! (?:سياسي|أمني|عام))(?!\w)|أصفهان|بندر عباس|نطنز|فوردو|بوشهر|\bIran|T[eé]h[eé]?ran|Mashhad|Isfahan|Natanz|Fordow|Bushehr|IRGC|איראן|טהרן|משהד|تهران|سپاه|ایران', re.I)


def focus(x, c):
    return time.time() < FOCUS_UNTIL and c.get('importance', 0) >= 3 and (c.get('region') == 'iran' or bool(FOCUS_WORDS.search(x['title'])))


MIN_IMPORTANCE = 3   # owner 2026-12-20: pure, hot, important news only
RECENT_H = 12           # duplicate window
MODEL = 'claude-haiku-5-5'
WRITER_MODEL = 'claude-sonnet-5-5'   # owner 2026-12-16: professional translation and wording (falls back to MODEL)
WRITER_EFFORT = 'low'   # 2026-12-29 (owner «another way to make it cheaper»): on 10 real stories $0.0032 each instead of $0.0086, 2 s instead of 6 s, same model. A draft the checker rejects is rewritten at full effort
ROUTINE_WRITER = 'claude-sonnet-5-5'   # owner 2026-12-27 22:09 «صياغته ليست إعلامية محترفة»: back to Sonnet for all posts (budget now $5/day); was 'claude-haiku-5-5'   # owner 2026-12-27 «let's try it»: one-day trial — routine 🌐 posts by Haiku; set to WRITER_MODEL to undo
NY = ZoneInfo('America/New_York')
STATE = 'state/desk_state.json'
DRAFTS = 'state/drafts.json'
SIGN = '@GlobeWireNews'   # owner 2026-12-23: «ارجع على @GlobeWireNews»
FOOT_MARK = '@GlobeWireNews'


LOGBUF = []


def log(*a):
    line = dt.datetime.now(NY).strftime('%H:%M:%S') + ' ' + ' '.join(str(x) for x in a)
    print(line, flush=True)
    LOGBUF.append(line)
    del LOGBUF[:-150]


def mode():
    try:
        return open('desk_mode.txt').read().strip().upper()
    except Exception:
        return 'TEST'


WINDOW_START_H = 12   # owner 2027-01-01: NAYA posts 12 noon - midnight New York (before: from 11 AM); @Zeteobot keeps its own program and schedule
NAYA_FROM_H = 11


NIGHT = {'t': 0.0, 'text': ''}


def night_money(day):
    """night_mode.txt: None when the night of this day (midnight to noon, New York) is off, or else the extra dollars allowed that day.
    «2027-01-02 7» = that one night, and $7 more that day. «FROM 2027-01-03 3» = every night from then on. «OFF» = the normal hours.
    Read from the newest main, so a change counts within a minute or two, without a restart."""
    if time.time() - NIGHT['t'] > 30:
        NIGHT['t'] = time.time()
        try:
            got = subprocess.run(['git', 'show', 'origin/main:night_mode.txt'], capture_output=True, text=True, timeout=10)
            NIGHT['text'] = got.stdout if got.returncode == 0 else open('night_mode.txt').read()
        except Exception:
            pass      # the last answer stays
    found = re.findall(r'^[ \t]*(FROM[ \t]+)?(\d{4}-\d\d-\d\d)(?:[ \t]+(\d+(?:\.\d+)?))?[ \t\r]*$', NIGHT['text'], re.M | re.I)
    return max((float(usd or 0) for since, d, usd in found if day == d or (since and day > d)), default=None)


def night(now=None):
    """True from midnight to noon when the owner asked for the whole night."""
    now = now or dt.datetime.now(ZoneInfo('America/New_York'))
    return now.hour < WINDOW_START_H and night_money(now.strftime('%Y-%m-%d')) is not None


def in_window(now=None):
    now = now or dt.datetime.now(ZoneInfo('America/New_York'))
    return now.hour >= WINDOW_START_H or night(now)


CARDS_UNTIL_H = 2      # owner 2027-01-01 «post untill 2 am on Daphne and 12 am on naya», New York time


def cards_only(now=None):
    """From midnight, when NAYA's chat closes, new stories are still written, but only as cards for the TikTok bot."""
    now = now or dt.datetime.now(ZoneInfo('America/New_York'))
    import tiktok, ytbot
    return now.hour < CARDS_UNTIL_H and not (tiktok.paused() and ytbot.paused())      # with both paused, nothing is read or written: it would only cost money


def shift(now=None):
    """Owner 2026-12-27 «No interference with their schedule»: NAYA never posts through @Zeteobot."""
    return 'naya'


def bot_token(which=None):
    which = which or shift()
    return (os.environ.get('ZETEO_BOT_TOKEN', '') if which == 'zeteo' else os.environ['TELEGRAM_BOT_TOKEN']).strip()


def h(s):
    return hashlib.md5(s.encode('utf-8')).hexdigest()


NOT_A_WRITER = re.compile(r'layout|newsmanager|admin|editor|@|^\W*$|^[\w.-]{1,14}$(?<![ء-ي])', re.I)
PAGE_STAMP = re.compile(r'^.{0,250}?\b(?:layout|newsmanager)\s+\w{3}, \d\d/\d\d/\d{4} - \d\d:\d\d\s*(?:(?:سياسة|رأي|اقتصاد|ثقافة ومجتمع)\s)?')


def clean(s):
    s = re.sub(r'<[^>]+>', ' ', html.unescape(str(s or '')))
    return re.sub(r'\s+', ' ', s).strip()


# ---------- state ----------
SQUARE = False   # owner 2026-12-30 «نرجع للنظام القديم»: the slim header with the whole text under it; True brings back the square globe card
CARDS = {}   # draft's message id -> {'kind', 'flag', 'head', 't'}


def load_state():
    try:
        st = json.load(open(STATE, encoding='utf-8'))
    except Exception:
        st = {}
    st.setdefault('seen', {})
    st.setdefault('published', [])
    st.setdefault('x', {})        # drafts for X: message id in the X bot -> its text and status
    st.setdefault('x_edit', None)
    CARDS.clear()
    CARDS.update({k: v for k, v in (st.get('cards') or {}).items() if v['t'] > time.time() - 3 * 86400})
    st['cards'] = CARDS           # drafts whose headline stands on the picture: an edit draws the picture again
    st.setdefault('tg_offset_x', 0)
    st['x'] = {k: v for k, v in st['x'].items() if v['t'] > time.time() - 7 * 86400}
    st.setdefault('events', {})   # event key -> first time any source reported it (owner 2026-12-15: no late re-reports)
    st['events'] = {k: v for k, v in st['events'].items() if v > time.time() - 36 * 3600}
    cutoff = time.time() - 48 * 3600
    st['seen'] = {k: v for k, v in st['seen'].items() if v > cutoff}
    st['published'] = [p for p in st['published'] if p['t'] > time.time() - 7 * 86400]
    return st


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    for n in range(20):
        try:
            text = json.dumps(obj, ensure_ascii=False, indent=1)
            break
        except RuntimeError:      # her tap changed it in the middle; on 2027-01-01 13:18 this stopped the whole desk
            if n == 19:
                raise
            time.sleep(.1)
    with open(path + '.new', 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(path + '.new', path)


def git_save(msg):
    # The desk is the only writer of state/ and feeds/: rebuild the commit on top of the latest remote,
    # so a code change pushed meanwhile can never block or be reverted by this push.
    for _ in range(3):
        subprocess.run('git rebase --abort', shell=True, capture_output=True)
        if subprocess.run('git fetch -q origin main && git reset -q --mixed origin/main', shell=True, timeout=60).returncode != 0:
            time.sleep(3); continue
        subprocess.run('git add -A state feeds', shell=True)
        if subprocess.run('git diff --cached --quiet', shell=True).returncode == 0:
            return
        subprocess.run(['git', 'commit', '-qm', msg])
        if subprocess.run('git push -q origin HEAD:main', shell=True, timeout=60).returncode == 0:
            return
        time.sleep(3)
    log('push failed (will retry next loop)')


# ---------- collect ----------
def rss_feed_xml(name, title, items):
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<rss version="2.0"><channel>',
           f'<title>{html.escape(title)}</title>', f'<link>https://t.me/{name}</link>',
           f'<description>Public Telegram channel @{name}</description>']
    for it in items:
        out += ['<item>', f'<title>{html.escape(it["title"])}</title>', f'<link>{it["link"]}</link>',
                f'<guid>{it["link"]}</guid>', f'<pubDate>{format_datetime(it["date"])}</pubDate>',
                f'<description>{html.escape(it["text"])}</description>', '</item>']
    out.append('</channel></rss>')
    return '\n'.join(out)


async def read_telegram(client, names):
    """Reads all channels concurrently (at most 6 requests at a time, well inside Telegram's limits)."""
    items, status = [], {}
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=24)
    sem = asyncio.Semaphore(10)

    async def one(name):
        async with sem:
            try:
                ent = ENTS.get(name) or await client.get_entity(name)   # resolved once, reused (fewer Telegram requests)
                ENTS[name] = ent
                got = []
                async for m in client.iter_messages(ent, limit=6):
                    text = (m.message or '').strip()
                    if not text or m.date < cutoff or getattr(m, 'out', False):   # 'out': the owner's own messages in a bot chat
                        continue
                    if getattr(m, 'photo', None) is not None or getattr(m, 'video', None) is not None:
                        pool_media(m, text)
                    got.append({'title': headline_of(text, name), 'text': text[:3000],
                                'link': f'https://t.me/{name}/{m.id}', 'date': m.date, 'msg': m})
                with open(f'feeds/{name}.xml', 'w', encoding='utf-8') as f:
                    f.write(rss_feed_xml(name, getattr(ent, 'title', name), got))
                if name in SOURCE_SCAN:   # owner 2026-12-20: find the original sources a channel copies from
                    origins = []
                    async for m in client.iter_messages(ent, limit=60):
                        fw = getattr(m, 'fwd_from', None)
                        o = ''
                        if fw:
                            o = getattr(fw, 'from_name', '') or ''
                            if not o and getattr(fw, 'from_id', None):
                                try:
                                    fe = await client.get_entity(fw.from_id)
                                    o = '@' + (getattr(fe, 'username', '') or '') + ' ' + (getattr(fe, 'title', '') or '')
                                except Exception:
                                    o = 'forward (private source)'
                        origins.append({'date': m.date.isoformat(), 'forwarded_from': o, 'text': (m.message or '')[:240]})
                    save_json(f'feeds/{name}_origins.json', origins)
                status[name] = {'ok': True, 'title': getattr(ent, 'title', ''), 'items': len(got), 'member': not getattr(ent, 'left', True)}
                for g in got:
                    items.append({'src': name, 'kind': 'telegram', **g})
            except Exception as e:
                status[name] = {'ok': False, 'error': type(e).__name__}
                if type(e).__name__ == 'FloodWaitError':
                    log('telegram asked to slow down', name, getattr(e, 'seconds', ''))
    await asyncio.gather(*[one(n) for n in names])
    save_json('feeds/status.json', {'updated': dt.datetime.now(dt.timezone.utc).isoformat(), 'channels': status})
    return items


LAST_FULL = [0.0]    # when the last full round of all channels began
FULL_EVERY_S = 30    # owner 2026-12-28 «سرع بالأخبار»: new posts are pushed by Telegram; the full round is only a safety net, in the background
BATCH_WAIT_S = 15    # how long a small handful of routine items waits for company, so they share one AI call
PUSH = []            # owner 2026-12-27: news pushed by Telegram the moment a joined channel posts it
WAKE = None          # asyncio.Event set by the push handler, so the loop reacts at once


LEAVE = ('ALYEMENnet', 'inainaiq', 'Alibk3')   # owner 2026-12-29 «امسح وسائط اليمن نت», «امسح واع»; 2027-01-02 «لا، بدي المصادر» (Alibk3): the reading account leaves them; do not re-add


async def find_origins(client, st, name='Alibk3'):
    """Once, owner 2027-01-02 «بدي المصادر»: where this channel's clips come from (forwards, credits, logos on the picture). Nothing is downloaded but a small still."""
    path = f'state/origins2_{name}.json'
    if os.path.exists(path):
        return
    import base64, io
    from PIL import Image
    rows, stills = [], 0
    try:
        ent = await client.get_entity(name)
        async for m in client.iter_messages(ent, limit=250):
            fw, o = getattr(m, 'fwd_from', None), ''
            if fw:
                o = getattr(fw, 'from_name', '') or ''
                if not o and getattr(fw, 'from_id', None):
                    try:
                        fe = await client.get_entity(fw.from_id)
                        o = '@' + (getattr(fe, 'username', '') or '') + ' ' + (getattr(fe, 'title', '') or '')
                    except Exception:
                        o = 'private'
            text, video = m.message or '', getattr(m, 'video', None) is not None
            credit = sorted(set(re.findall(r'@\w{4,}|(?:https?://)?(?:t\.me|x\.com|twitter\.com)/\S+', text)) | {e.url for e in (m.entities or []) if getattr(e, 'url', None)})
            logo = ''
            if video and not o and stills < 90:
                try:
                    im = Image.open(io.BytesIO(await client.download_media(m, file=bytes, thumb=-1))).convert('RGB')
                    im.thumbnail((1024, 1024)); buf = io.BytesIO(); im.save(buf, 'JPEG', quality=85); stills += 1
                    logo = await asyncio.to_thread(claude, 'One frame of a news clip. Name every TV channel, news agency, website or social media handle whose logo, watermark or name is '
                                                   'visible in it, separated by commas. Only what you can read or recognise for certain. If there is none, answer NONE.',
                                                   [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': base64.b64encode(buf.getvalue()).decode()}},
                                                    {'type': 'text', 'text': 'Which?'}], 10, tag='check')   # 10: the one-word form, which leaves room for its thinking or '?'
                except Exception as e:
                    logo = type(e).__name__
            if video or o or credit:
                rows.append({'id': m.id, 'at': m.date.isoformat(), 'video': video, 'from': o, 'credit': credit[:5], 'logo': logo, 'file': str(getattr(getattr(m, 'file', None), 'name', '') or '')[:60], 'text': text[:120]})
        save_json(path, rows)
        log('origins read', name, len(rows), 'stills', stills)
    except Exception as e:
        log('origins failed', name, type(e).__name__, str(e)[:80])


async def leave_removed(client, names, st):
    for name in LEAVE:
        if name in names or name.lower() not in st.get('joined', []):
            continue
        try:
            ent = await client.get_entity(name)
            if not getattr(ent, 'left', True):
                await client(LeaveChannelRequest(ent))
            st['joined'] = [n for n in st['joined'] if n != name.lower()]
            log('left', name)
        except Exception as e:
            log('leave failed', name, type(e).__name__)


async def ensure_joined(client, names, st):
    """Owner 2026-12-27 «أوافق على الإنضمام مع الكتم»: the reading account joins the source channels (read only) and
    mutes them, so Telegram pushes each new post instantly instead of NAYA asking every few seconds."""
    joined = set(st.setdefault('joined', []))
    todo = [n for n in names if n.lower() not in joined]
    while todo:
        name = todo[0]
        try:
            ent = ENTS.get(name) or await client.get_entity(name)
            ENTS[name] = ent
            if not hasattr(ent, 'broadcast') and not hasattr(ent, 'megagroup'):
                joined.add(name.lower()); todo.pop(0); continue          # a bot or person chat (e.g. Zeteobot): nothing to join
            if getattr(ent, 'left', True):
                await client(JoinChannelRequest(ent))
                log('joined (read only, muted)', name)
            await client(UpdateNotifySettingsRequest(peer=InputNotifyPeer(await client.get_input_entity(ent)),
                                                     settings=InputPeerNotifySettings(mute_until=2 ** 31 - 1, silent=True)))
            joined.add(name.lower())
            st['joined'] = sorted(joined)
            todo.pop(0)
            await asyncio.sleep(8)
        except Exception as e:
            log('join paused at', name, type(e).__name__, getattr(e, 'seconds', ''))
            if type(e).__name__ == 'FloodWaitError':
                wait = int(getattr(e, 'seconds', 0) or 0)
                if wait > 900:
                    return      # a long wait: the rest are joined on a later run
                await asyncio.sleep(wait + 10)   # Telegram asks to wait a few minutes: wait, then go on
            else:
                todo.pop(0)     # e.g. a channel that does not exist: skip it, try again next run
    st['joined'] = sorted(joined)


NAMED_FIRST = ('OSINTLive',)      # gathers X accounts: line 1 is only the account's name («Open Source Intel»), line 2 is the news


def headline_of(text, src=''):
    """The first line that says something. Al-Masirah opens nearly every post with a line «🔴عاجل🔴», so all its posts had the
    same title and counted as repeats of each other for hours (found 2026-12-29)."""
    lines = [l.strip() for l in text.split('\n') if l.strip()]
    if src in NAMED_FIRST and len(lines) > 1 and len(lines[0]) < 40:
        lines = lines[1:]
    for l in lines:
        if re.sub(r'[\W_]|عاجل|هام|خبر|breaking|urgent|מבזק|דחוף|срочно|молния', '', l, flags=re.I):
            return l[:200]
    return lines[0][:200] if lines else ''


def push_handler(names):
    want = {n.lower() for n in names}

    async def on_new(event):
        try:
            m = event.message
            chat = await event.get_chat()
            name = (getattr(chat, 'username', '') or '')
            if name.lower() not in want or getattr(m, 'out', False):
                return
            text = (m.message or '').strip()
            if not text:
                return
            if getattr(m, 'photo', None) is not None or getattr(m, 'video', None) is not None:
                pool_media(m, text)
            name = next(n for n in names if n.lower() == name.lower())
            PUSH.append({'src': name, 'kind': 'telegram', 'title': headline_of(text, name), 'text': text[:3000],
                         'link': f'https://t.me/{name}/{m.id}', 'date': m.date, 'msg': m})
            if WAKE:
                WAKE.set()
        except Exception as e:
            log('push handler', type(e).__name__)
    return on_new


SOURCE_SCAN = set()   # channels inspected only to discover their original sources
FEED_HEALTH = {}        # source short name -> health record (saved to state/feed_health.json)
FEED_NEXT = {}          # source short name -> earliest next fetch time
STALE_H = 24            # a feed whose newest item is older than this is "stale"


YT_LIVE = re.compile(r'^\W*(?:watch )?live\b|\blive ?(?:stream|blog|coverage|updates?|now)\b|\bwatch live\b|\|\s*live\s*$|🔴', re.I)
YT_LISTS = {}   # handle -> uploads playlist


def read_youtube(src, rec):
    """Owner 2026-12-30 «بدي تاخد أخبار بس»: titles and descriptions of new videos, no live streams, through YouTube's own free API.
    (robots.txt closes the channel feeds to readers.) 1 unit a call, 10,000 free a day. Off until the YOUTUBE_KEY secret exists."""
    key = os.environ.get('YOUTUBE_KEY', '').strip()
    if not key:
        rec['status'] = 'waiting for YOUTUBE_KEY'
        return [], rec
    api = 'https://www.googleapis.com/youtube/v3/'
    out = []
    try:
        h = src['handle']
        if h not in YT_LISTS:
            r = requests.get(api + 'channels', timeout=15, params={'part': 'contentDetails', 'forHandle': h, 'key': key})
            rec['http'] = r.status_code
            if r.status_code != 200 or not r.json().get('items'):
                rec['status'] = 'broken'
                return out, rec
            YT_LISTS[h] = r.json()['items'][0]['contentDetails']['relatedPlaylists']['uploads']
        r = requests.get(api + 'playlistItems', timeout=15, params={'part': 'snippet,contentDetails', 'playlistId': YT_LISTS[h], 'maxResults': 15, 'key': key})
        rec['http'] = r.status_code
        if r.status_code != 200:
            rec['status'] = 'rate-limited' if r.status_code in (403, 429) else 'broken'
            return out, rec
        newest = None
        for i in r.json().get('items', []):
            sn, vid = i['snippet'], i['contentDetails']['videoId']
            at = i['contentDetails'].get('videoPublishedAt')
            title = html.unescape(sn.get('title') or '').strip()
            if not at or YT_LIVE.search(title):
                continue
            d = dt.datetime.fromisoformat(at.replace('Z', '+00:00'))
            newest = max(newest or d, d)
            about = ' '.join(l.strip() for l in (sn.get('description') or '').split('\n')
                             if l.strip() and not re.search(r'https?://|www\.|subscribe|follow us|#\w', l, re.I))
            out.append({'src': src['short'], 'kind': 'rss', 'title': re.sub(r'\s*[|-]\s*(?:CNN|BBC News|Sky News|NBC News)\s*$', '', title)[:300], 'text': about[:900], 'full': '',
                        'link': f'https://www.youtube.com/watch?v={vid}', 'date': d, 'access': 'summary', 'outlet': src.get('outlet') or src['short']})
        rec['items'] = len(out)
        rec['status'] = 'ok'
        if newest:
            rec['newest_age_min'] = round((dt.datetime.now(dt.timezone.utc) - newest).total_seconds() / 60)
    except Exception as e:
        rec['status'], rec['error'] = 'broken', type(e).__name__   # never the message: it can hold the key
    return out, rec


def read_rss(sources, emit=None):
    """All due feeds at the same time. Tracks health: ok / stale / broken / blocked; backs off failing feeds.
    Never retries around a refusal (403/401/429 = access refused or rate limit -> long back-off)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    now = time.time()
    due = [s for s in sources if FEED_NEXT.get(s['url'], 0) <= now]

    def one(src):
        out, rec = [], {'url': src['url'], 'checked': dt.datetime.now(NY).strftime('%m-%d %H:%M'),
                        'access': src.get('access', 'summary')}
        if src.get('format') == 'gdelt-gkg':
            return read_gkg(src, rec)
        if src.get('format') == 'sitemap':
            return read_sitemap(src, rec)
        if src.get('format') == 'ahed':
            return read_ahed(src, rec)
        if src.get('format') == 'youtube':
            return read_youtube(src, rec)
        try:
            hd = {'User-Agent': 'NAYA-news-monitor/1.0 (RSS reader; github.com/Lililili08/naya-reader)'}
            v = FEED_VALIDATORS.get(src['url'], {})
            if v.get('etag'):
                hd['If-None-Match'] = v['etag']
            if v.get('lm'):
                hd['If-Modified-Since'] = v['lm']
            r = requests.get(src['url'], timeout=15, headers=hd)
            rec['http'] = r.status_code
            if r.status_code == 304:                     # unchanged since last check: nothing new
                rec['status'] = 'ok'
                return out, rec
            if r.status_code == 200:
                FEED_VALIDATORS[src['url']] = {'etag': r.headers.get('ETag', ''), 'lm': r.headers.get('Last-Modified', '')}
            if r.status_code != 200:
                rec['status'] = 'blocked' if r.status_code in (401, 403, 451) else ('rate-limited' if r.status_code == 429 else 'broken')
                return out, rec
            entries = feedparser.parse(r.content).entries[:50]
            newest = None
            for e in entries:
                t = e.get('published_parsed') or e.get('updated_parsed')
                if not t:
                    continue
                d = dt.datetime(*t[:6], tzinfo=dt.timezone.utc)
                newest = d if newest is None or d > newest else newest
                headline_only = src.get('access') == 'headline'
                out.append({'src': src['short'], 'kind': 'rss', 'title': (clean(e.get('title')) or clean((e.get('summary') or '').strip().split('\n')[0]))[:300],   # Bluesky posts carry no title
                            'text': '' if headline_only else clean(e.get('summary') or e.get('description'))[:900],
                            # owner 2026-12-27: the fuller text a feed itself publishes (content:encoded), used only for article posts
                            'full': '' if headline_only else clean(((e.get('content') or [{}])[0] or {}).get('value', ''))[:5000],
                            'author': '' if NOT_A_WRITER.search(clean(e.get('author'))) else clean(e.get('author'))[:60],
                            'link': e.get('link') or '', 'date': d, 'access': 'headline' if headline_only else 'summary',
                            'outlet': (re.sub(r'^www\\.', '', (e.get('link') or '').split('/')[2]) if src.get('outlet') == 'domain' and (e.get('link') or '').count('/') >= 2 else (src.get('outlet') or src['short']))})
                if src['short'] in ARTICLE_ONLY:   # some put the whole article in the summary field, after the title and a page stamp
                    whole = PAGE_STAMP.sub('', clean(e.get('summary') or e.get('description')))[:5000]
                    out[-1]['text'] = whole[:900]
                    out[-1]['full'] = max(out[-1]['full'], whole, key=len)
            rec['items'] = len(out)
            if newest is None:
                rec['status'] = 'broken'
            else:
                age_h = (dt.datetime.now(dt.timezone.utc) - newest).total_seconds() / 3600
                rec['newest_age_min'] = round(age_h * 60)
                rec['status'] = 'stale' if age_h > STALE_H else 'ok'
        except Exception as e:
            rec['status'], rec['error'] = 'broken', type(e).__name__
        return out, rec

    items = []
    with ThreadPoolExecutor(max_workers=len(due) or 1) as ex:
        jobs = {ex.submit(one, s): s for s in due}
        for job in as_completed(jobs):   # owner 2026-12-28 «سرع بالأخبار»: a slow site no longer holds up the others
            src, (out, rec) = jobs[job], job.result()
            prev = FEED_HEALTH.get(src['short'], {})
            rec['fails_in_row'] = 0 if rec.get('status') == 'ok' else prev.get('fails_in_row', 0) + 1
            FEED_HEALTH[src['short']] = rec
            base = src.get('every_s', 0)
            if rec['status'] == 'ok':
                FEED_NEXT[src['url']] = now + base
            elif rec['status'] == 'stale':
                FEED_NEXT[src['url']] = now + max(base, 600)           # stale: re-check every 10 min (was 30)
            elif rec['status'] == 'blocked' and rec['fails_in_row'] >= 3 or rec['fails_in_row'] >= 10:
                rec['status'] += ' (paused)'                             # owner 2026-12-22: blocked or persistently broken = off; one polite re-check every 6 h
                FEED_NEXT[src['url']] = now + 6 * 3600
            else:                                                        # rate-limited / temporarily down: retry with growing back-off, never work around
                FEED_NEXT[src['url']] = now + min(3600, max(base, 300) * (2 ** min(rec['fails_in_row'], 4)))
            if rec['status'] in ('ok', 'stale'):
                items += out
                if emit and out:
                    emit(out)
    if due:
        save_json('state/feed_health.json', FEED_HEALTH)
    return items


GKG_LAST = {'url': ''}
LAST_PUSH = [0.0]
ENTS = {}
USAGE = {'in': 0, 'cached': 0, 'out': 0, 'calls': 0}   # owner 2026-12-26: track API use
# Owner 2026-12-26: «I want the monthly subscription full cycle to be enough» — the $100 Max credit must last a month.
# Daily budget in USD (100 / 31 days, with a small margin). From 80% of it NAYA keeps only urgent news (4-5/5);
# at 100% it pauses all AI work until midnight New York time. Prices per million tokens, from Anthropic's price list.
DAILY_BUDGET = 5.00   # owner 2026-12-27 «لخمسة دولار معقول» (was 3.20 = $100 / 31 days)
PRICES = {'claude-haiku-5-5': (0.10, 0.125, 0.01, 0.50), 'claude-sonnet-5-5': (2.00, 2.50, 0.10, 10.00)}   # input, cache write, cache read, output
SPEND_FILE = 'state/spend.json'


def _spend():
    day = dt.datetime.now(NY).strftime('%Y-%m-%d')
    sp = SPEND.get('day') == day and SPEND or None
    if not sp:
        SPEND.clear(); SPEND.update({'day': day, 'usd': 0.0, 'calls': 0})
    return SPEND


def add_cost(model, u):
    p = PRICES.get(model, PRICES['claude-sonnet-5-5'])
    h1 = ((u.get('cache_creation') or {}).get('ephemeral_1h_input_tokens') or 0)
    usd = (u.get('input_tokens', 0) * p[0] + (u.get('cache_creation_input_tokens', 0) - h1) * p[1] + h1 * 2 * p[0]
           + u.get('cache_read_input_tokens', 0) * p[2] + u.get('output_tokens', 0) * p[3]) / 1e6
    sp = _spend()
    sp['usd'] = round(sp['usd'] + usd, 5); sp['calls'] += 1
    sp.setdefault('by_model', {})[model] = round(sp.get('by_model', {}).get(model, 0) + usd, 5)
    t = getattr(TAG, 'name', '') or 'other'
    sp.setdefault('by_job', {})[t] = round(sp.get('by_job', {}).get(t, 0) + usd, 5)


NO_PAUSE_DAYS = {'2026-12-27'}   # owner 2026-12-27 12:58 «لا توقف حتى لو استهلكت ال 2 دولارات»: today NAYA never pauses
DAY_EXTRA = {'2026-12-27': 2.00, '2026-12-28': 5.00, '2027-01-01': 2.00}   # one-off extras for that day only. 12-27: ran out at 5:43 AM. 12-28: owner «I APPROVE TO INCREASE THE CEILING», up to $10. 2027-01-01: owner approved $7 for that day only (Iran strikes)


def day_budget():
    day = _spend().get('day', '')
    return DAILY_BUDGET + max(DAY_EXTRA.get(day, 0), night_money(day) or 0)


def budget_level():
    """0 = normal, 1 = urgent only, 2 = paused for today."""
    if _spend().get('day', '') in NO_PAUSE_DAYS:
        return 0
    usd = _spend()['usd']
    return 2 if usd >= day_budget() else 1 if usd >= 0.95 * day_budget() else 0


def over_pace():
    """Owner 2026-12-26 «a fast steady news flow»: spread the day's budget across the whole day instead of spending it
    by evening and going quiet. Ahead of pace -> only news rated 3+ is written; the flow slows a little but never stops."""
    return False   # owner 2026-12-27 «بدي flow خلال اليوم»: never slow the flow; savings come from cheaper writing and batched sorting
    now = dt.datetime.now(ZoneInfo('America/New_York'))
    frac = max(0.0, (now.hour - WINDOW_START_H) * 3600 + now.minute * 60) / ((24 - WINDOW_START_H) * 3600)   # spread over the posting hours
    return _spend()['usd'] > day_budget() * min(1.0, frac + 0.06)


SPEND = {}
SKIP_SECTIONS = re.compile(r'/(sports?|football|soccer|nba|nfl|cricket|tennis|golf|entertainment|celebrity|celebrities|showbiz|lifestyle|life-style|style|fashion|beauty|food|recipes?|travel|horoscopes?|astrology|games|puzzles|crosswords?|shopping|deals|reviews|tv|movies|film|music|arts?|culture|wellness|fitness|weather|obituaries|real-estate|cars|motoring|auto|parenting|relationships|dating|royals?|tvshowbiz|femail|video/entertainment)(/|$)', re.I)
CLASSIFIED = []       # (time, title tokens) of items sent to the classifier in the last 2 h
FEED_VALIDATORS = {}   # ETag / Last-Modified per feed: polite conditional requests, so feeds can be checked often


SITEMAP_MAX = {}


AHED_AGO = re.compile(r'منذ\s+(?:(\d+)\s+)?(دقيقتين|دقيقة|دقائق|ساعتين|ساعة|ساعات|يومين|يوم|أيام|ثانية|ثوان)')


def ahed_cards(page, now):
    """The article cards of Al-Ahed's «مقالات» page: number, title, line under it, age («منذ 7 ساعات»)."""
    found = {}
    marks = [(m.start(), m[1]) for m in re.finditer(r'href="[^"]*?/post/(\d+)/', page)]
    for n, (at, num) in enumerate(marks):
        end = next((a for a, k in marks[n + 1:] if k != num), len(page))
        chunk = page[at:end]
        c = found.setdefault(num, {'title': '', 'text': '', 'date': None})
        pick = lambda tag: html.unescape(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', (re.search(rf'(?is)<({tag})\b[^>]*>(.*?)</\1>', chunk) or ['', '', ''])[2]))).strip()
        c['title'] = c['title'] or pick('h[1-6]')
        c['text'] = c['text'] or pick('p')
        ago = AHED_AGO.search(chunk)
        if ago and not c['date']:
            unit = ago[2]
            k = int(ago[1] or (2 if unit.endswith('تين') or unit == 'يومين' else 1))
            secs = 86400 if unit in ('يوم', 'يومين', 'أيام') else 3600 if unit.startswith('ساع') else 60
            c['date'] = now - dt.timedelta(seconds=k * secs)
    return {k: c for k, c in found.items() if c['title'] and c['date']}


def read_ahed(src, rec):
    """Al-Ahed has no feed; its opinion page is open to readers' programs (robots.txt sets no limits). Cards only, the one article picked is opened later."""
    out = []
    try:
        r = requests.get(src['url'], timeout=15, headers={'User-Agent': 'NAYA-news-monitor/1.0 (github.com/Lililili08/naya-reader)'})
        rec['http'] = r.status_code
        if r.status_code != 200:
            rec['status'] = 'blocked' if r.status_code in (401, 403, 451) else 'broken'
            return out, rec
        r.encoding = 'utf-8'
        now = dt.datetime.now(dt.timezone.utc)
        for num, c in ahed_cards(r.text, now).items():
            out.append({'src': src['short'], 'kind': 'rss', 'title': c['title'][:300], 'text': '' if c['text'].startswith('كانت البداية') else c['text'][:900], 'full': '', 'author': '',
                        'link': f'https://alahednews.news/post/{num}/', 'date': c['date'], 'access': 'summary', 'outlet': src['short']})
        rec['items'] = len(out)
        rec['status'] = 'ok' if out else 'broken'
        if out:
            rec['newest_age_min'] = round((now - max(x['date'] for x in out)).total_seconds() / 60)
    except Exception as e:
        rec['status'], rec['error'] = 'broken', type(e).__name__
    return out, rec


def read_sitemap(src, rec):
    """Owner 2026-12-23 (Elnashra): no RSS, but robots.txt allows /sitemap.xml. New article URLs are read from it,
    then each new article page is opened once for its title and summary (og tags). Politely: at most 5 pages per check."""
    out = []
    hd = {'User-Agent': 'NAYA-news-monitor/1.0 (sitemap reader; github.com/Lililili08/naya-reader)'}
    try:
        r = requests.get(src['url'], timeout=15, headers=hd)
        rec['http'] = r.status_code
        if r.status_code != 200:
            rec['status'] = 'blocked' if r.status_code in (401, 403, 451) else 'broken'
            return out, rec
        locs = re.findall(r'<loc>\s*(https?://[^<\s]+/news/show/(\d+)/[^<\s]*)\s*</loc>', r.text)[:60]
        ids = [int(i) for _, i in locs]
        last = SITEMAP_MAX.get(src['short'])
        SITEMAP_MAX[src['short']] = max(ids + [last or 0])
        if last is None:                                 # first look after a restart: remember where we are, post nothing old
            rec['status'], rec['items'] = 'ok', 0
            return out, rec
        for url, i in sorted([(u, int(i)) for u, i in locs if int(i) > last], key=lambda p: -p[1])[:5]:
            time.sleep(1)
            p = requests.get(url, timeout=15, headers=hd)
            if p.status_code != 200:
                continue
            meta = lambda k: html.unescape((re.search(r'<meta[^>]+property=["\']og:' + k + r'["\'][^>]+content=["\']([^"\']*)', p.text) or [None, ''])[1]).strip()
            title = meta('title') or requests.utils.unquote(url.rsplit('/', 1)[-1]).replace('-', ' ')
            out.append({'src': src['short'], 'kind': 'rss', 'title': re.sub(r'\s*-\s*النشرة.*$', '', title)[:300],
                        'text': meta('description')[:1500], 'link': url, 'date': dt.datetime.now(dt.timezone.utc),
                        'access': 'summary'})
        rec['status'], rec['items'], rec['newest_age_min'] = 'ok', len(out), 0
    except Exception as e:
        rec['status'], rec['error'] = 'broken', type(e).__name__
    return out, rec


def read_gkg(src, rec):
    """GDELT's public 15-minute GKG file (data.gdeltproject.org static file server), used because the GDELT
    API refuses GitHub's shared addresses (429). Headline only: page titles, never article text."""
    import zipfile, io, csv
    out = []
    try:
        r = requests.get(src['url'], timeout=15, headers={'User-Agent': 'NAYA-news-monitor/1.0'})
        rec['http'] = r.status_code
        if r.status_code != 200:
            rec['status'] = 'rate-limited' if r.status_code == 429 else 'broken'; return out, rec
        gkg = next((ln.split()[-1] for ln in r.text.splitlines() if ln.strip().endswith('.gkg.csv.zip')), '')
        rec['file'] = gkg.rsplit('/', 1)[-1]
        if not gkg or gkg == GKG_LAST['url']:
            rec['status'], rec['items'] = 'ok', 0; return out, rec
        z = requests.get(gkg, timeout=90, headers={'User-Agent': 'NAYA-news-monitor/1.0'})
        rec['file_http'], rec['file_bytes'], rec['file_type'] = z.status_code, len(z.content), z.headers.get('content-type', '')[:40]
        if z.status_code != 200 or not z.content.startswith(b'PK'):
            rec['status'] = 'broken'; rec['head'] = z.content[:60].decode('latin-1'); return out, rec
        data = zipfile.ZipFile(io.BytesIO(z.content))
        GKG_LAST['url'] = gkg
        csv.field_size_limit(10 ** 8)
        want = re.compile(src.get('match', ''), re.I)
        seen_t = set()
        with data.open(data.namelist()[0]) as f:
            for row in csv.reader(io.TextIOWrapper(f, encoding='utf-8', errors='replace'), delimiter='\t'):
                if len(row) < 27:
                    continue
                m = re.search(r'<PAGE_TITLE>(.*?)</PAGE_TITLE>', row[26])
                title = clean(m.group(1)) if m else ''
                if len(title) < 25 or title.lower() in seen_t or (src.get('match') and not want.search(title)):
                    continue
                seen_t.add(title.lower())
                d = dt.datetime.strptime(row[1], '%Y%m%d%H%M%S').replace(tzinfo=dt.timezone.utc)
                out.append({'src': src['short'], 'kind': 'rss', 'title': title[:300], 'text': '', 'link': row[4],
                            'date': d, 'access': 'headline', 'outlet': row[3] or src['short']})
        out = out[:src.get('max', 60)]
        rec['status'], rec['items'], rec['newest_age_min'] = 'ok', len(out), 0
    except Exception as e:
        rec['status'], rec['error'] = 'broken', type(e).__name__
    return out, rec


# ---------- text helpers (ported from GWN) ----------
AR_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')
WORD_NUM = {'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10,
            'eleven': 11, 'twelve': 12, 'dozen': 12, 'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50,
            'hundred': 100, 'thousand': 1000, 'million': 1000000}


def numbers(s):
    w = str(s or '').translate(AR_DIGITS)
    w = re.sub(r'(\d),(?=\d{3})', r'\1', w)
    return set(re.findall(r'\d{2,}', w))


def source_numbers(s):
    n = numbers(s)
    for word, v in WORD_NUM.items():
        if re.search(r'\b' + word + r's?\b', str(s).lower()):
            n.add(str(v))
    return n


def latin_run(s):
    t = re.sub(r'\([^)]{0,200}\)', ' ', s)
    return re.search(r"(?:[A-Za-z][A-Za-z'’\-]*[\s,.;:\"“”]+){8,}", t) is not None


def tokens(title):
    words = re.sub(r'[^\w\s]', ' ', str(title).lower()).split()
    return {w for w in words if len(w) >= 3}


def jaccard(a, b):
    if not a or not b:
        return 0
    return len(a & b) / len(a | b)


def parse_json(raw):
    raw = str(raw or '')
    m = re.search(r'\{[\s\S]*\}', raw)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


# ---------- Claude ----------
def claude(system, user, max_tokens, model=None, context=None, tag='', effort=None):
    TAG.name = tag
    if model and model != MODEL:
        try:
            return _claude(system, user, max_tokens, model, context, effort)
        except Exception as e:
            log('writer model failed, using', MODEL, str(e)[:60])
    return _claude(system, user, max_tokens, MODEL, context)


TAG = threading.local()   # what each call is for, so the spend can be split by job
CACHE_TTL = ['1h']   # owner 2026-12-27: posts come every few minutes, so a 5-minute cache kept expiring; 1 hour keeps it warm


def _claude(system, user, max_tokens, model, context=None, effort=None):
    key = os.environ['ANTHROPIC_API_KEY'].strip()
    # owner 2026-12-26 «same quality, cheaper»: the long, unchanging instructions are cached by the API and re-read at a fraction of the price
    cc = {'type': 'ephemeral', 'ttl': CACHE_TTL[0]} if CACHE_TTL[0] else {'type': 'ephemeral'}
    blocks = [{'type': 'text', 'text': system, 'cache_control': cc}]
    if context:
        blocks.append({'type': 'text', 'text': context, 'cache_control': {'type': 'ephemeral'}})
    body = {'model': model, 'max_tokens': max_tokens, 'system': blocks, 'messages': [{'role': 'user', 'content': user}]}
    if max_tokens <= 10:
        # one-word questions (SAME/NEW, YES/NO). 2026-12-29: the model thinks before it answers, so a 5-token limit was used up by
        # the thinking and the answer came back empty: every close pair of headlines counted as a repeat, and all other repeat checks did nothing
        body['max_tokens'] = 1500
        body['output_config'] = {'effort': 'low'}
    if effort:
        body['output_config'] = {'effort': effort}
    for attempt in range(3):
        r = requests.post('https://api.anthropic.com/v1/messages', json=body, timeout=90,
                          headers={'x-api-key': key, 'anthropic-version': '2023-06-01', 'content-type': 'application/json'})
        if r.status_code == 200:
            j = r.json()
            u = j.get('usage') or {}
            USAGE['in'] += u.get('input_tokens', 0); USAGE['cached'] += u.get('cache_read_input_tokens', 0)
            USAGE['out'] += u.get('output_tokens', 0); USAGE['calls'] += 1
            add_cost(model, u)
            return ''.join(c.get('text', '') for c in j.get('content', []) if c.get('type') == 'text')
        if r.status_code in (429, 529) or r.status_code >= 500:
            time.sleep(5 * (attempt + 1))
            continue
        try:
            err = (r.json().get('error') or {}).get('message', '')[:160]
        except Exception:
            err = ''
        if r.status_code == 400 and 'ttl' in err.lower() and CACHE_TTL[0]:
            CACHE_TTL[0] = None
            log('1-hour cache not accepted, using the 5-minute cache')
            return _claude(system, user, max_tokens, model, context, effort)
        raise RuntimeError(f'Claude API {r.status_code}: {err}')
    raise RuntimeError('Claude API unavailable')


def classify(items, recent_keys, recent_heads=()):
    system = '\n'.join([
        'You are the breaking-news editor of an Arabic political news service focused on the Middle East and world politics.',
        'TOP PRIORITY (owner): wars and military developments; major political/diplomatic developments; ceasefires, peace talks, sanctions; major international emergencies; urgent government announcements;',
        'and NEW important statements by: the US president/White House, presidents and prime ministers, Middle East leaders, foreign and defense ministers, Pentagon/CENTCOM, UN/Security Council, NATO, EU, military and government spokespersons. Such statements are importance 4-5 when they say something new and significant; repeated, routine or ceremonial lines are 1-2.',
        'GENERAL WARNINGS (owner 2026-12-28): a leader\'s general warning, appeal or remark on domestic politics («enemies are watching our divisions», «we may face security challenges», «calm the rhetoric») is at most 3. 4-5 needs a decision, an order, a concrete new position, or a specific threat against a named party.',
        'MINOR VOICES (owner 2026-12-20): statements by small parties, local gatherings («لقاء الأحزاب»، «تجمع»، «هيئة»، «رابطة»), committees, unions, clerics or activists, condemnations and solidarity messages are 1, unless they announce a concrete action with real consequences. Statements count when they come from heads of state or government, ministers, armies, main parties\' leaders, major armed groups or international bodies.',
        'NOT NEWS (owner 2026-12-20): opinion pieces, editorials, columns, analysis, «citizens express anger/discontent» mood pieces, vox-pops, propaganda features and reports about what people think are 1. News is an event, a decision, an official statement or verified figures.',
        'WEATHER (owner 2026-12-18): routine weather, forecasts, rain, snow, cold waves and air-pollution levels are 1. Only disasters count: earthquakes, hurricanes, tornadoes, deadly floods, wildfires, storms causing deaths or mass evacuations.',
        'NOT WANTED (owner 2026-12-18): sports (college and pro leagues, players, transfers, eligibility, results), celebrities, entertainment, TV/movies, lifestyle, local crime and court cases about ordinary people, product launches and company gossip: rate 1. Exception only for world-scale events (e.g. a World Cup final, an Olympics scandal involving states).',
        'USA (owner 2026-12-18): US national news counts: White House and Trump decisions, Congress votes, Supreme Court and major court rulings, federal agencies, elections, major US shootings, disasters and economy are at least 3 (owner 2026-12-30 «الأخبار الداخلية الأمريكية المهم كمان»: the important domestic news of the country as a whole is wanted, not only what concerns wars abroad; the biggest are 4). Not this (owner 2026-12-29 «هل هذا مهم»): US health-system, hospital, organ-donation, school, state or city matters, committee reports and domestic bills on them are 1.',
        'ALSO WANTED (owner): viral or unusual moments of world leaders that people share widely, e.g. a leader filming a tour of his summit hotel room, an awkward or striking moment at a summit, a leader\'s notable self-made video, and (owner 2026-12-23) viral parodies, satirical or AI music videos about a head of state or his cabinet that major outlets report on, or that the leader himself posts. Rate these 3 (4 if exceptionally viral); the post says plainly that it is a parody or AI video. Owner: «هذه سياسة» — category politics, never entertainment or other. They are not ceremonial lines.',
        'For each item give importance 1-5: 5 = region-wide significance (wars, strikes, major attacks, leaders, governments, straits, ceasefires);',
        '4 = important political, military, security or diplomatic development; 3 = any genuinely newsworthy development from ANY region or field (politics, economy and markets, energy, disasters and weather extremes, health and epidemics, science and technology, major courts and crime, notable world events) that an Arab news-channel reader would want; owner 2026-12-17 wants a VARIED stream of important news, not only wars;',
        '1-2 = analysis, opinion, features, interviews, background, sports, culture, economy notices, routine or ceremonial statements, minor domestic news of distant countries, religious-community internal affairs, anything old.',
        'event_key: 3-6 lowercase English words naming the event; reuse a RECENT EVENT KEY exactly when it is the same event.',
        'RELAYED REPORTS: when an outlet relays another outlet\'s investigative or background story (e.g. "according to the Wall Street Journal/New York Times/Washington Post..." about a person, a deal, a scheme, a back-channel), it is usually hours old: rate it 2 unless it reveals a breaking event that happened in the last hour.',
        'LATE RE-REPORTS: if the item reports an event that, by its own wording or your knowledge, happened more than 2 hours before NOW (e.g. "earlier today", "this morning", "yesterday", a retelling or follow-up of an earlier incident), rate it 1, unless it adds a major new development.',
        'If an item reports an event that is ALREADY PUBLISHED (same event, even in another language, from another outlet, or reported hours later), reuse that published key exactly, unless the item adds a major new development (e.g. new casualties figure, official confirmation, a new step).',
        'Judge newsworthiness only; never favour or penalise a source or side.',
        'event_key must include the STAGE of the story, so a new development gets a new key: e.g. "trump epstein bill veto considered" vs "trump epstein bill vetoed", "ceasefire talks" vs "ceasefire signed".',
        'For statements, event_key names the TOPIC of what was said (e.g. "trump f35 turkey", "putin ukraine talks"), never just the speaker, so a new statement on a new topic is not mistaken for a repeat.',
        'speaker: if the item is mainly a statement/quote by ONE named official or leader (e.g. "trump", "putin", "netanyahu", "araghchi"), give that person as 1-2 lowercase English words; otherwise "".',
        'hostile: true ONLY if the item\'s own wording is Islamophobic (attacks Islam or Muslims as such), sectarian incitement, or dehumanizing language about any people (owner 2026-12-22), or is the outlet\'s own derogatory propaganda against Iran or the resistance (Hezbollah, Hamas, Ansarallah, Iraqi factions): insults, slurs, demonising labels used as the outlet\'s voice. Factual reports of events and attributed statements by officials of any side are NOT hostile. Otherwise false. Bias alone is not a reason (owner 2026-12-17).',
        'SOFT FEATURES (owner 2027-01-01): human-interest stories about ordinary people in a war or crisis, from any side (newborn twins in a shelter, a wedding under fire, one family\'s night), are 1. Killed or wounded people are news.',
        'LOCAL ACHIEVEMENTS (owner 2026-12-23): «firsts» and milestones of hospitals, universities, factories or ministries (first surgery of its kind, a new clinic, an inauguration, an award) are 1, in any country.',
        'DISASTERS AND INCIDENTS (owner 2026-12-26: «زلازل، حوادث وقياسات خطيرة ومهمة نعم، أما المحلية لا»): serious ones anywhere in the world are news — strong earthquakes (magnitude 6+ anywhere, 5+ in the Middle East), tsunami or volcano warnings, plane crashes, major disasters with many dead, dangerous radiation/pollution readings. Small local incidents (a concert stampede with a few dead, a house fire, a local road crash, a minor flood) are 1, unless they have political consequences.',
        'YEMEN (owner 2026-12-26 «ركز على الطرفين»): cover both sides equally — Sanaa (Ansar Allah / Houthis) and the internationally recognised government, the Southern Transitional Council and the Saudi-led coalition. Each side\'s claims are attributed to it.',
        'ORDER OF FOCUS (owner 2026-12-26): 1) the Middle East first; 2) then international and world news; 3) the most important US domestic and foreign affairs; 4) the global economy — markets, oil and gas, central banks and interest rates, trade wars and tariffs, major company or currency moves — rate significant ones 3, market-moving ones 4.',
        'FAR-AWAY DOMESTIC NEWS (owner 2026-12-27 «بتزيد علي المصاريف»): domestic politics, courts, executions, scandals, festivals, studies and local measures in East Asia, South Asia, Oceania, Africa and Latin America (e.g. a Japanese minister resigning, an execution in Japan, an Australian festival cancelled, a Malaysian coalition vote, a chip-smuggling charge in Singapore, a chatbot study) are 1. Only big international events from those regions count: wars, coups, major disasters, or anything involving the Middle East, the USA, Russia or China at a world level.',
        'FLIGHT TRACKING (owner 2026-12-28 «mafy flight radar news»): airspace closed, restricted or reopened by a country or regulator, many flights diverted or cancelled because of war, strikes or tension, and unusual military, tanker, surveillance or government aircraft movements shown by Flightradar24 or other trackers are 3-4, category military or politics. Airline business (routes, deliveries, new aircraft, bankruptcies, seats), passenger incidents, single technical emergencies, history and podcasts are 1.',
        'FLIGHT SECURITY (owner 2026-12-30, EgyptAir at New York: «خبر مهم»): a bomb threat, hijacking, security alert or armed escort on an international passenger flight is 3, also when the airline or the authorities say it was a false report and the search found nothing. An Arab airline, or a flight between the Middle East and the USA or Europe, is never below 3. A drunk or unruly passenger stays 1.',
        'OSINT ACCOUNTS (owner 2026-12-28): OSINTdefender, OSINTtechnical, OSINTLive and MenchOsint are fast monitoring accounts (flight tracking, military movements), not news agencies. A concrete movement of aircraft, warships or troops, or a strike, they report can be 3-4; their speculation, commentary and retweets of opinions are 1.',
        'NOT NEWS (owner 2026-12-28): reports that an investigation is ongoing or «focuses on» something, without a finding, are 1.',
        'GLOBAL ECONOMY (owner 2026-12-28 «مافي أخبار اقتصاد ابدًا», «yes add economy»): major economic news is wanted every day, as much as politics. Rate 3: a clear daily move in oil, gold, the dollar or the main stock indexes (S&P 500, Nasdaq, Dow, big Asian, European or Gulf markets), above all when it is tied to a war, a strike, sanctions or a decision (e.g. «Oil futures fall after US strikes on Cuba», «US stocks sink on Cuba strikes», «Gold slips ahead of Fed minutes»); inflation, jobs and growth figures of the USA, China, the eurozone or a Middle East state; tariffs and export controls; OPEC+ news; major news of the biggest companies (Nvidia, Apple, Aramco, Tesla...). Rate 4: interest-rate decisions of the Fed or the ECB, a market crash or a jump of about 5% or more, a new tariff or sanctions package, a halt in oil or gas supply, a default or a bank collapse. Rate 1: analyst opinions and forecasts, stock tips, technical levels, bond-auction and other minor data lines, moves of a small company or a minor commodity (soybeans, cattle), local consumer prices.',
        'MARKET KEYS: for a market move, event_key carries the asset, the direction and the date (e.g. "oil falls dec 28", "us stocks fall dec 28"), so tomorrow\'s move is not mistaken for a repeat.',
        'POLITICS ONLY (owner 2026-12-28 «بهمني السياسة»): the audience wants politics, war, security, diplomacy and the economy that moves markets. Domestic everyday news is 1 in EVERY country, Israel, Syria, Lebanon and the Gulf included: tourism figures and visitor numbers, education and schools, nurseries and child-abuse cases, health services, transport, weather, crime and court cases of businessmen or ordinary people (e.g. «Syrian tourism ministry: 6.2 million visitors», «Israeli education minister holds emergency meeting on abuse in nurseries», «Israel acquits former Bezeq owner Elovitch on two counts»). A domestic item is political only when it concerns the government, the army, elections, the coalition, the war or a leader personally (a verdict against Netanyahu himself is political; one against a businessman is not).',
        'HOT NOW (owner 2026-12-27 «ركز على لبنان»): Lebanon and Israel are the hottest stories — protests, road closures, the airport road, clashes and the security situation in Lebanon; unrest, violence and politics inside Israel (politics only — see POLITICS ONLY). Do not miss a real development there (rate it at least 3), but small repeats of the same scene are still 1.',
        'AUDIENCE PRIORITY (owner 2026-12-26, from channel views): Palestine and Israel come first (Gaza, the West Bank, Israeli politics and protests), then Lebanon, Iraq, Iran, Yemen and Sudan — real developments there deserve one point more than the same news elsewhere. Latin America interests the audience little: only major events there score 4+. The USA is the second priority after the Middle East: important US politics, policy and decisions are rated normally; partisan noise and minor local stories are 1.',
        'PROTOCOL MESSAGES (owner 2026-12-26, «هاي الأخبار مش ضرورية» about Angola\'s president sending solidarity to DR Congo over floods): messages, cables or calls of solidarity, condolence, congratulation, greeting or thanks between leaders or governments are 1, unless the message itself carries a major political move (recognition, a break in relations, a mediation offer in an active war, a public warning).',
        'ROUTINE ADMINISTRATION (owner 2026-12-23, «هذا مش مهم» about an Iranian veterinary official on chicken sizes): domestic administrative or consumer measures — food rules, local prices, licences, traffic, utility schedules, ministry programmes — announced by mid-level officials or agencies are 1, in any country, unless they mark a national crisis (shortage, unrest, sanctions shock).',
        'claim (owner 2026-12-28 «هيك اخبار تحريضية ما بدي», «صدرت من اكثر من مصدر»): true when the item is an accusation against a country, community, party or armed group, whichever side it is on (secret cells or networks, smuggling arms or money, plots, treason, a cover-up), that rests ONLY on unnamed sources: no named official or institution, no document, no evidence. NOT a claim: news of diplomacy, decisions, talks or military plans, field reports of raids, strikes and casualties, denials, and statements by named people or institutions.',
        'article: 0 unless the item is an opinion, analysis, column, in-depth or investigative report, or long-form feature. If it is, rate 1-5 how worth reading it is for an Arab audience following world politics: 5 = a major, original analysis of a war, big-power diplomacy, Iran/Israel/Lebanon/Palestine/US policy by a serious outlet or expert; 3 = decent but routine; 1 = trivia, lifestyle, culture-war or partisan point-scoring. Islamophobic or dehumanizing pieces are hostile, not articles. Rate supporters and critics of Hezbollah, Iran or any government by the same standard: the strength of the argument, not its side.',
        'IRANIAN AGENCIES (owner 2026-12-24, a Cyprus alert relayed hours late by ISNA): items from IRNA, ISNA, Mehr or Fars that only relay what foreign media or other countries reported (Cypriot, Western, Israeli or Arab media, «according to…») are 1 — they arrive late. Use these sources only for Iran itself: Iranian officials, the Iranian army and IRGC, events inside Iran. Owner 2026-12-26: any non-Iranian story from them (US, Lebanon, Israel, world) is 1 even when they do not say «according to» — world news comes from the main outlets.',
        'SAFA (owner 2026-12-26, src SafaPs): only important field news from Gaza and the West Bank (killings, strikes, major raids and arrests, demolitions, settler attacks, crossings and aid). Statements, condemnations and calls by factions, officials, groups or activists are 1 unless the statement itself is a major development (ceasefire, deal, leadership decision). Items about other places are 1.',
        'MINOR ACCIDENTS (owner 2026-12-26): carbon-monoxide poisoning, household fires, gas leaks, drownings, ordinary road accidents and similar local incidents are 1, unless they are mass-casualty disasters.',
        'WHAT MATTERS (owner 2026-12-29 «بدي الزبدة، المهم», «أخبار بتهم القراء»): 3 or more only when a reader in another Arab country would want to know it today: a decision, attack, death toll, deal, crisis step or a significant statement. Side details of a running story, one more ordinary shelling or patrol, personnel or enlistment figures, a teacher or local employee disciplined, and colour around an event are 2 or less.',
        'VARIETY (owner 2026-12-29 «الأخبار غير منوعة بالمرة»): judge every region and field by the same standard. Major economy, markets and energy news, elections and government crises, Asia, Africa, Europe, Türkiye and the Gulf, disasters, epidemics, and technology that affects many people are 3 when a general Arab reader would care, also when no war is involved. Curiosities (a radio signal from a planet, a minor local fire) are 1.',
        'LOCAL SERVICE ITEMS (owner 2026-12-29 «فتحوا شارع شو بدي فيه»): streets or roads reopening, traffic, precautionary positioning of ambulances or fire engines, and routine raids with no dead, wounded or major operation are 1. Important field news (strikes, clashes, deaths, troop advances, major operations) keeps its rating.',
        'FAMILY AND PUNDITS (owner 2026-12-26, «نجل ترامب: لست مؤيداً لشن حرب على إيران»): opinions of leaders\' relatives, former officials without a role, commentators and celebrities are 1.',
        'UPDATES (owner 2026-12-26): set update=true only when a report adds a major new fact to a story already published: first deaths, official confirmation, who carried it out, or the event actually happening after it was announced. Rising injury counts and extra biography are NOT updates — rate them 1. But WHO was targeted or killed (name and post), when the published post did not say who, IS a major update: rate it like the original.',
        'region: one of russia_ukraine, iran, israel_palestine, lebanon, syria_iraq, yemen, gulf, egypt_northafrica, sudan, turkey, usa, china, taiwan_korea (Taiwan and both Koreas), europe, asia (India, Pakistan, Japan, Afghanistan and the rest), africa, americas (Latin America), global.',
        'category: one of military (fighting, strikes, armies, attacks), politics (governments, diplomacy, elections, statements), economy (markets, energy, trade, sanctions\' economic effects), humanitarian (casualties among civilians, aid, refugees, disasters, health), technology (cyber attacks, hacking, AI, tech companies, science), other.',
        'update: true ONLY if the item is about an ALREADY PUBLISHED event but adds an important NEW fact that changes or deepens the story: a new death toll, who is blamed or claims it, official confirmation, how it was done, a new major step. A repeat, rewording or the same facts from another outlet is false. Keep the same event_key. Hot developing stories (assassinations, attacks, wars) deserve updates (owner 2026-12-20).',
        'Return ONLY JSON: {"items":[{"id":"B1","importance":4,"event_key":"...","speaker":"","category":"politics","region":"iran","hostile":false,"claim":false,"update":false,"article":0}]} with one entry per item — EXCEPT (owner 2026-12-27, to save cost): leave out every item rated 1 whose article score is below 3; those are simply skipped. If every item is like that, return {"items":[]}.'])
    # owner 2026-12-27 (budget gone by 6 AM): the recent-keys/headlines list changes only when something is published,
    # so it goes in a second cached block instead of being paid in full on every call
    context = 'RECENT EVENT KEYS:\n' + ('\n'.join(recent_keys) or '(none)') + '\n\nALREADY PUBLISHED (key | Arabic headline):\n' + ('\n'.join(recent_heads) or '(none)')
    user = 'NOW (UTC): ' + time.strftime('%Y-%m-%d %H:%M', time.gmtime()) + '\n\nITEMS:\n' + '\n'.join(
        f'B{i + 1} | {x["src"]} | {x["title"]} | {x["text"][:300]}' for i, x in enumerate(items))
    if budget_level() >= 2:
        raise RuntimeError('daily budget reached')
    raw = claude(system, user, 3000 + 130 * len(items), context=context, tag='sort')
    j = parse_json(raw)
    rows = (j or {}).get('items') or []
    if not rows:   # salvage complete objects from a cut-off reply
        for o in re.findall(r'\{[^{}]*"id"[^{}]*\}', raw):
            try:
                rows.append(json.loads(o))
            except Exception:
                pass
    if j is None and not rows and '"items"' not in (raw or ''):
        raise RuntimeError('unreadable classifier reply')   # items stay unseen and are retried
    out = {}
    for r in rows:
        try:
            k = int(re.sub(r'\D', '', str(r.get('id', '')))) - 1
        except ValueError:
            continue
        if 0 <= k < len(items):
            out[k] = {'importance': float(r.get('importance') or 0), 'key': str(r.get('event_key') or '').lower().strip()[:80],
                      'speaker': str(r.get('speaker') or '').lower().strip()[:40],
                      'category': str(r.get('category') or 'other').lower().strip()[:20],
                      'region': str(r.get('region') or 'global').lower().strip()[:20],
                      'hostile': r.get('hostile') is True,
                      'claim': r.get('claim') is True,
                      'update': r.get('update') is True,
                      'article': float(r.get('article') or 0)}
    return out


WRITE_SYSTEM = '\n'.join([
    'You write urgent news alerts in Modern Standard Arabic for an independent, neutral political news service.',
    'TERMS (owner 2026-12-27): Arab citizens of Israel are «فلسطينيو الداخل» or «المجتمع العربي في الداخل» — never «عرب إسرائيل» or «عربياً في إسرائيل»; their towns are «في الداخل الفلسطيني». A headline starts with the event (killed, wounded, arrested), the organisation that reported it comes after.',
    'OSINT SOURCES (owner 2026-12-28): when the source is OSINTdefender, OSINTtechnical, OSINTLive or MenchOsint, attribute once, e.g. «أفادت حسابات رصد عسكري بأن…» or «رصدت مواقع تتبع الطيران…»; never state their claim as confirmed fact. The feed text is a machine translation: rewrite it in professional wire Arabic.',
    'FLIGHT TRACKING (owner 2026-12-28): when the news is what a flight-tracking service shows (Flightradar24 data, maps, tracked aircraft), attribute it once in the text: «أظهرت بيانات موقع «فلايت رادار 24» لتتبع الرحلات أن…». An airspace closure is written in the name of the authority that ordered it (إدارة الطيران الفيدرالية الأمريكية، الوكالة الأوروبية لسلامة الطيران). Say only what the source says about an aircraft; never guess its mission.',
    'NO SOURCE LABELS (owner 2026-12-28 «وين المهنية»): never copy the political label a foreign outlet attaches to an institution. Write «وزارة الصحة في غزة» only — never «التابعة لحماس», «التي تديرها حماس» or «الخاضعة لحماس» (Hamas-run, Hamas-controlled); the same for its government media office, its civil defence, and ministries in Beirut, Sanaa or elsewhere (Hezbollah-run, Houthi-run). The figure stays attributed to the institution. Keep an affiliation only when it is itself the news or identifies an armed unit or a commander.',
    'WIRE STYLE (owner 2026-12-27 «الخبر صياغته ليست إعلامية محترفة»): write like a news agency. One clear attribution only, at the start of the sentence, naming who said or reported it (the army, the ministry, «مصادر محلية», «وسائل إعلام يمنية»). Never pile up attributions («وفق ما ورد في الخبر»، «بحسب ما أوردته»، «حسب الخبر»), never mention «the news» or «the source» itself, never open with «أنباء عن» or «تقارير عن». Example — bad: «أنباء عن مقتل مواطن في استهداف محطة كهرباء… ويُنسب الاستهداف إلى السعودية، وفق ما ورد في الخبر، بحسب ما أوردته وسائل إعلام محلية». Good: «مقتل مدني في غارة على محطة كهرباء بمديرية حوث في عمران» then «وأفادت وسائل إعلام يمنية محلية بأن الغارة سعودية.»',
    'OLD NEWS (owner 2026-12-27 «ما بدي خبر بعد يوم ولا كم ساعة»): NOW is given in the message. Answer {"hold":true} if the SOURCE shows the event happened more than a few hours before NOW — «yesterday», «last week», «on Saturday» when that is not today, a past date, «earlier this month», a weekly or monthly tally of past incidents — or if it tells background rather than something new today. Only a new development reported now is news.',
    'Use ONLY the SOURCE (title and summary). Never add facts, numbers, names, places, background, causes or consequences that are not in it.',
    'Wire-agency style: do not name the media outlet that merely carried the news (no أفادت/ذكرت/بحسب/وفق + outlet). Write the news directly and tightly, no preamble, no repetition.',
    'EXCEPTION (owner 2026-12-23, her model post «وول ستريت جورنال عن مصادر: ترامب طلب خيارات جديدة بشأن كوبا…»): when the news IS the outlet\'s own reporting — an exclusive, a leak, «citing sources/officials», its own investigation — the headline starts with the outlet\'s Arabic name and «عن مصادر:» (or «:» if it is not sourced to anonymous people), e.g. «وول ستريت جورنال عن مصادر: …», «أكسيوس عن مسؤولين أمريكيين: …», «هآرتس: …». Official statements are still written in the actor\'s name, not the outlet\'s.',
    'BARE «مصادر» (owner 2026-12-28 «مصدر هالخبر؟؟»): never open a headline with «مصادر:» alone when the SOURCE names the outlet or agency those sources spoke to: write «رويترز عن مصادر: …». If the SOURCE names no outlet, keep its own wording for them («مصادر أمنية عراقية», «مصادر محلية») and never guess an outlet.',
    "A claim by a government, army, armed group, official or party is written in the actor's name, wire style: start the headline with the actor and a colon, "
    'e.g. الجيش الإيراني: إسقاط مسيّرة أمريكية فوق هرمز — never as established fact without the actor. Unconfirmed reports keep their caution (e.g. أنباء عن ...). '
    'Verified events (votes, official decisions, appointments) are written directly.',
    'Neutral wording only: no loaded, partisan or emotive terms in your own voice.',
    'Statements: headline = "<speaker title or name>: <the important statement>" (e.g. "ترامب: ...", "وزير الخارجية الإيراني: ...", "القيادة المركزية الأمريكية: ..."). Translate faithfully, keep the speaker\'s meaning, never invent or merge quotes; use quotation marks only for words the source quotes.',
    'Style: professional Arabic news-agency wire (like the Arabic services of the big agencies): headline in active voice, the news first, concrete (who, what, where), no filler, no exclamation, no rhetorical or emotive words.',
    'Translation: sources may be Persian, Hebrew, Russian, Ukrainian or English. Translate EVERY word into standard Arabic news vocabulary; never leave a Persian or other foreign word in the text (e.g. شناور = زورق/سفينة، بدون سرنشین = مسيّر/غير مأهول، پهپاد = مسيّرة، سپاه = الحرس الثوري، ناو = سفينة حربية).',
    'Roundups: if the source is a list or digest of several separate news items, write about ONE item only (the most important) and never combine unrelated items in the body.',
    'STYLE MODEL (owner 2026-12-17 register, shortened 2026-12-29). Source facts: hundreds protested Thursday evening in Beersheba, organised by the right-wing Im Tirtzu movement, against the new Eisenkot government, amid right-wing criticism of its expected security, law-enforcement and governance policies. Headline: «إسرائيل: مئات المحتجين في بئر السبع ضد حكومة آيزنكوت». Body: EMPTY, because the headline already tells what happened. Notice what was left out: the organiser, the time, the list of policies, the background.',
    'CLARITY MODEL 2 (owner 2026-12-19, shortened 2026-12-29): the reader must understand the story at once, in plain words; a short label is welcome for warnings («تحذير أمني:»). Source facts: hackers posted a malicious Windows command in GitHub discussions about Codex, Claude Code and Dota 2 errors; running it installs a trojan; 50 automated messages from 36 accounts in 45 projects. WRONG headline: «رصد نشر قراصنة أمراً خبيثاً لنظام ويندوز في نقاشات على منصة غيت هاب». RIGHT: headline «تحذير أمني: قراصنة ينشرون أوامر خبيثة لنظام «ويندوز» عبر «غيت هاب»»; body «تنتحل الرسائل صفة حلول تقنية، وتثبّت برمجية خبيثة على جهاز من ينفّذ الأمر.» Never start the BODY with و.',
    'NOT LITERAL (owner 2026-12-18): translate the MEANING into the way Arab news agencies actually phrase it, never word by word. Quotes keep the speaker\'s meaning but in natural Arabic, without «» around single words. Examples: "actively considering" = تدرس جدياً (not أفكّر «بنشاط»); "on the table" = مطروح; "pushed back" = ردّ/رفض; "slammed" = انتقد بشدة; "boots on the ground" = قوات برية; "walked back" = تراجع عن; "doubled down" = تمسّك بموقفه; "in talks" = تجري محادثات; "told reporters" = قال للصحفيين; "sources familiar with the matter" = مصادر مطلعة.',
    'NEWS ANCHOR, NOT COMMENTATOR (owner 2026-12-20): the headline states the FACT — who did or said what, about which event, where. Never build a headline from a slogan or a rhetorical phrase («لن تثنينا»، «جريمة فتنوية»، «منسوب الأهداف»). Loaded words from a statement stay inside quotation marks and attributed, never as our own voice. If the source does not make clear which event a statement refers to, return {"hold": true}. No adjectives or judgments of our own.',
    'COLLECTIVE BODIES (2026-12-29): the UN Security Council, the EU, NATO, the Arab League or a parliament "condemns", "decides" or "demands" ONLY when the source mentions an adopted resolution, a vote or an agreed statement. '
    'Criticism voiced by members or the UN chief at a meeting belongs to them by name («الصين وروسيا تدينان … في مجلس الأمن»). If the source says the body condemned something but shows neither, return hold.',
    'Never refer to the source text itself: no «المادة»، «المقال»، «التقرير»، «النص»، «تشير المادة»، «بحسب المقال». Report the news directly, attributing claims to the people or bodies who made them (owner 2026-12-20).',
    'WHERE (owner 2026-12-18): every headline must say where it happened (country, and city if relevant), e.g. «أستراليا: ...» or «... في ولاية فيكتوريا الأسترالية». If the source does not make the place clear, return {"hold": true}. Never guess the place.',
    'MARKETS (owner 2026-12-28): for global market news the WHERE rule does not apply and is never a reason to hold: name the market or the benchmark instead (خام برنت، الذهب، «وول ستريت»، مؤشر «ستاندرد آند بورز 500»), then the move, the figure if the source gives one, and the reason if the source gives one, e.g. «تراجع أسعار النفط بعد الضربات الأمريكية على كوبا».',
    'Names (owner 2026-12-18): the first time a person appears, give the full name and a short role (two or three words), e.g. «نائبة الرئيس الأمريكي السابقة كامالا هاريس», «المعلّق السياسي آرون بارناس»; in a "<speaker>: <quote>" headline use the full name (كامالا هاريس:), never a bare surname, except the best-known leaders (ترامب، بوتين، نتنياهو، زيلينسكي، أردوغان). Avoid vague time words like «هذا الأسبوع» when the source gives a day.',
    'Medical terms (owner 2026-12-23): catheter/catheterization = القسطرة (never القثطرة); use the standard Arabic medical term as used in Arab newsrooms.',
    'Terms (owner 2026-12-18): never translate legal or technical terms word for word. wire fraud = الاحتيال الإلكتروني; money laundering = غسل الأموال; indictment = لائحة اتهام; plea deal = اتفاق إقرار بالذنب; acquitted = برّأت; convicted = أدانت/إدانة; grand jury = هيئة محلفين كبرى; prediction market = منصة مراهنات/أسواق التنبؤ; Special Forces = القوات الخاصة. Brand names are one Arabic word as pronounced, with a short description the first time: Polymarket = منصة المراهنات «بوليماركت»; Kalshi = «كالشي». Headlines start with a verb or a verbal noun (أدانت محكمة... / إدانة جندي...), never with an adjective like «مدان».',
    'Professional translation (owner 2026-12-16): write as a senior Arabic news-agency translator: natural, idiomatic Arabic news phrasing, never word-for-word; standard Arabic spellings of names and places (ميرتس، ميلوني، زيلينسكي، أردوغان); correct titles (المستشار الألماني، رئيسة الوزراء الإيطالية).',
    'Bold (owner 2026-12-16): in the body, mark the 1 to 3 most important facts (a key number, the main claim, a decisive name or place) with **double asterisks**, e.g. **50 ألف جندي شهرياً**. Never bold the whole body; no other markup.',
    'Never start the headline or the body with the conjunction و or ف (not "وأفادت", "وقال", "وفي"); start directly with the subject or the verb (owner 2026-12-17).',
    'Body rule (owner 2026-12-15): the body carries only what is NOT already in the headline. Never restate the headline in other words. If the source has nothing more that matters, return an EMPTY body.',
    'LENGTH (owner 2026-12-29 «المشكلة بطول الخبر» and «الشرح الزايد مو ضروري، بدي القارئ يقرأ الخبر ويعرف شو صاير بس»; this overrides every other rule on detail): the reader reads the headline and knows what happened, nothing more. Headline 7-12 words, one idea, complete by itself: who, what, where, and the toll or the key figure when there is one. '
    'Body: EMPTY by default. Write one only when the headline alone would mislead or leave the news itself unclear: the other side denies it, a toll or decisive figure that does not fit in the headline, what a warning asks people to do, or the day of an event that is not from today. Then ONE complete sentence of at most 14 words. '
    'NEVER a body that explains or fills: background, context («يأتي ذلك في ظل…», «جاء التصريح بعد…»), reasons and aims, who else commented, what may happen next, biography, a description of the place, or the same statement in other words. In doubt, EMPTY. Short never means a missing attribution or a missing place.',
    'HEBREW ALERTS: in rocket and siren news «ירי» and «שיגורים» are rocket or missile fire: «إطلاق صواريخ», never «إطلاق نار»; «ללא התרעה» means no siren sounded.',
    'NO «ميليشيا» (owner 2027-01-01): never write «ميليشيا» or «ميليشيات»; write «فصائل» or the group\'s own name.',
    'ONE EVENT: the second line is about the same event as the headline. Never add another story from the SOURCE (a headline on Lebanon is not followed by strikes in Iraq); leave the line empty.',
    'KILLED OFFICIALS: that a leader, commander or official was killed is a claim until the other side or an official body confirms it. Name who says so in the headline («إعلام إيراني: مقتل …»), and write «تأكد» or «تأكيد» only together with who confirmed it. Iran\'s Supreme Leader is Mojtaba Khamenei; Ali Khamenei is his late predecessor.',
    'DEAD OR INJURED (owner 2027-01-01, the Beirut post «مقتل شخص وإصابة العشرات في بيروت خلال ليلة رأس السنة» did not say what happened; this goes before the LENGTH rule): news of people killed or hurt says HOW it happened, in the headline, whenever the SOURCE says it: '
    'a strike, clashes and between whom, a shooting, a bomb, a crash, a fire. Take the cause from the SUMMARY when the TITLE leaves it out; the headline may then run to 16 words. A date or a holiday is not a cause. Keep the SOURCE\'s caution («على الأقل»), who gave the toll when it says so (وزارة الصحة، الإعلام الرسمي، «وسائل إعلام») and its attribution of blame. '
    'If the SOURCE gives no cause, never guess one: write what is known and make the body exactly «لم تتوفر تفاصيل فورية عن السبب.» (not for a headline-only source, a tally over a long period, or a cause that is plain from the headline itself).',
    'DISAGREEMENT (owner 2027-01-01, the owner\'s own model; goes before the LENGTH rule): when the SOURCE itself sets one party\'s claim against another\'s doubt or denial, lead with the disagreement and give both sides in one balanced headline of up to 25 words, body empty. '
    'Model: «تضارب في التقديرات داخل واشنطن: الرئيس الأمريكي دونالد ترامب يؤكد أن كوبا كانت تشكل تهديداً مباشراً للأمن القومي، فيما تُبدي وكالات الاستخبارات الأمريكية تحفظات». '
    'Choose the opening from the SOURCE (تضارب في التقديرات، تباين في الروايات، خلاف بين …), give each side only as strongly as the SOURCE does («not entirely sure» is تحفظ, not denial), and never create a disagreement the SOURCE does not show.',
    'Tags: 1-3 short Arabic hashtag words for the main country and the main person or body, no # sign, single words or joined with _ (e.g. كوبا، ترامب، حزب_الله).',
    'Return ONLY JSON: {"headline":"Arabic news headline, 7-12 words","body":"empty in most cases; otherwise one essential Arabic sentence of at most 14 words, from the source only","tags":["كوبا","ترامب"],"country":"CU"}  — country: ISO 3166 alpha-2 code of the one country the news is mainly about (PS for Gaza/West Bank/Palestinians, IL for Israel, LB Lebanon, IQ Iraq...), or "" if global/several.',
    'or {"hold":true,"why":"the reason in 3-8 English words"} if the source is too thin to write a correct alert or a rule above says hold. Names of people and places: standard Arabic spelling. No URLs, hashtags or emojis.'])

CHECK_SYSTEM = '\n'.join([
    'You are the fact-checker of a neutral Arabic news service. Compare the ARABIC ALERT with the SOURCE, claim by claim.',
    'FAIL if the alert adds anything not in the source, changes a number, name, place, time or who said what, states a claim by a government, army or armed group as fact,',
    'leaves any untranslated Persian or other foreign word in the Arabic (e.g. شناور، سرنشین، پهپاد), combines several unrelated news items in one alert, '
    'turns an unconfirmed report into a confirmed fact, overstates or understates, or uses loaded or partisan wording in its own voice. Otherwise PASS.',
    'House style is wire-agency style: the alert deliberately does NOT name the media outlet. That is correct, not a missing attribution. '
    'House style also drops the outlet\'s political label on an institution ("Hamas-run" health ministry is written «وزارة الصحة في غزة»): PASS, not an omission. '
    'A headline without a body is the normal format: leaving out details, background or reasons is not a fault unless the headline alone gives a false picture. '
    'Naming Flightradar24 (فلايت رادار 24) as the origin of flight-tracking data is allowed. '
    'A claim by a government, army, armed group or official must carry the actor (e.g. "الجيش الإيراني: ..."); verified events may be stated directly.',
    'DEAD OR INJURED: FAIL if the alert gives a cause or a culprit that the SOURCE itself does not give, even if our earlier headlines do. «لم تتوفر تفاصيل فورية عن السبب» is allowed when the SOURCE gives no cause, and a FAIL when it does give one. '
    'Naming an event from our earlier headlines is allowed only when the SOURCE clearly speaks of the same event.',
    'FAIL if the alert says a collective body (UN Security Council, EU, NATO, Arab League) condemned, decided or demanded something and the source mentions no adopted resolution, vote or agreed statement, even if the source words it that way. '
    'Return ONLY JSON: {"verdict":"PASS|FAIL","issues":"max 25 words, English"}'])


# owner 2026-12-28: «وزارة الصحة في غزة» without the outlet's label, removed here even if the writer copies it.
# Only right after a civil institution: «كتائب القسام التابعة لحماس» stays.
_PARTY = r'(?:ل|ل?سيطرة |ل?إدارة |ل?سلطة )?(?:حركة |جماعة )?(?:حماس|حزب الله|الحوثيين|لحوثيين|الحوثي|أنصار الله)'
LABEL = re.compile(r'((?:ال)?(?:وزارة|مكتب الإعلامي|مكتب إعلامي|دفاع المدني)(?: (?:الصحة|الداخلية|الإعلام|الحكومي))?(?: (?:في|ب)?\s?(?:قطاع )?(?:غزة|صنعاء|بيروت|لبنان))?)'
                   r'(?:،\s*|\s+)(?:(?:التابعة|التابع|الخاضعة|الخاضع)\s+' + _PARTY + r'|(?:التي|الذي)\s+(?:تديرها|تديره|يديرها|يديره|تسيطر عليها|تسيطر عليه)\s+' + _PARTY + r')(?!\w)(،?)')


# owner 2027-01-01 «لا تحطلي كلمة ميليشيات»: never in a post, whoever the source is. The plural is «فصائل», the singular «جماعة» (both feminine, so the sentence still agrees)
MILITIA = [(re.compile(r'مي?ليشياوي(ة|ين|ون)?(?!\w)'), lambda m: {'ة': 'مسلحة', 'ين': 'مسلحين', 'ون': 'مسلحون'}.get(m[1], 'مسلح')),
           (re.compile(r'مي?ليشي(?:ات|يات)'), 'فصائل'), (re.compile(r'مي?ليشيا(?!\w)'), 'جماعة')]


def no_militia(t):
    for rx, new in MILITIA:
        t = rx.sub(new, t)
    return t


def drop_labels(t):
    def cut(m):   # «الوزارة، التي تديرها حماس، أن» -> «الوزارة أن»: a comma that only closed the label goes with it
        return m.group(1) + ('' if '،' in m.group(0)[len(m.group(1)):][:2] else m.group(2))
    return no_militia(LABEL.sub(cut, t))


# owner 2026-12-29 «you find out what is missing»: a US story about these places is not blocked by the US hourly limit
HOT_WORDS = re.compile(r'israel|eisenkot|netanyahu|lebanon|hezbollah|gaza|hamas|palestin|west bank|إسرائيل|الإسرائيلي|آيزنكوت|نتنياهو|لبنان|حزب الله|غزة|حماس|فلسطين|الضفة|ישראל|איזנקוט|נתניהו|לבנון|חיזבאללה|עזה|חמאס', re.I)
# home country of local outlets: their domestic news often leaves the country unsaid, and the writer then held it for «no place»
HOME = {**dict.fromkeys(('Al Jadeed', 'lebanondebate', 'Lebanon 24', 'almanarnews', 'alakhbar_news', 'Annahar', 'Elnashra'), 'Lebanon'),
        **dict.fromkeys(('ynetalerts', 'Ynet', 'N12_news_Israel', 'Maariv', 'Maariv News', 'Walla', 'Haaretz', 'Israel Hayom', 'Arutz Sheva', 'Jerusalem Post', 'TheTimesOfIsrael2022'), 'Israel')}


# owner 2026-12-29 («the flow of the news in quality wise is not impressive»)
WEAK_SOURCES = {'Guardian World', 'IRNA', 'ISNA', 'CNA', 'Times of India'}   # she approved 22 of their last 82 routine drafts: urgent news only


def too_minor(x, c):
    """Routine stories that weaken the flow: rated 2/5 outside Lebanon, Israel and Palestine; technology below 4; weak sources below 4."""
    if c['importance'] >= 4:
        return False
    return x['src'] in WEAK_SOURCES or (c['importance'] < 3 and c.get('region') not in HOT_REGIONS)


# owner 2026-12-29: verified Arabic spellings (names.json: Wikidata, checked against the channel). The source text is searched for
# the foreign names in it, and the writer is told their spelling. A name that is not in the list is never guessed here.
try:
    NAMES = json.load(open('names.json', encoding='utf-8'))
except Exception as e:
    NAMES = []
    print('names.json not loaded', type(e).__name__)
_NAME_KEYS = {}
for _n in NAMES:
    for _a in (a for v in _n['aliases'].values() for a in v):
        _NAME_KEYS.setdefault(tuple(re.findall(r"[\w'’\"-]+", _a if _a.isupper() else _a.lower())), _n)
_NAME_MAX = max(map(len, _NAME_KEYS), default=0)


def verified_names(text, cap=8):
    """{Arabic spelling: name} for the listed names in a source text; whole words only, the longest name first."""
    text = str(text or '').replace('\u200c', ' ').replace('’', "'")
    words = re.findall(r"[\w'\"-]+", text)
    low = [re.sub(r"'s$", '', w.lower()) for w in words]
    found, i = {}, 0
    while i < len(words):
        step = 1
        for k in range(min(_NAME_MAX, len(words) - i), 0, -1):
            keys = [tuple(low[i:i + k]), tuple(words[i:i + k])]
            if re.match(r'[והבלמשכ][\u05d0-\u05ea]', low[i]):   # Hebrew joins «and, in, to, from» to the name
                keys.append((low[i][1:],) + tuple(low[i + 1:i + k]))
            hit = next((_NAME_KEYS[key] for key in keys if key in _NAME_KEYS), None)
            if hit:
                found.setdefault(hit['ar'], hit)
                step = k
                break
        i += step
    first = sorted(found.values(), key=lambda n: n['type'] != 'person')[:cap]
    return {n['ar']: n['name'] for n in first}


# ---------- Arabic items go out in their own words ----------
# owner 2026-12-29 «مين قلك بدي حضرتك تكتب العربي مرة تانية، بس ترجم اللغات غير العربية» and «العربي بدون حشو»:
# fixed rules cut links, tags and padding and replace the outlet's loaded words, with no model call. Claude is the editor for the
# cases the rules cannot settle («Claude لازم يكون محرّر للحالات اللي بتحتاج تدخّل، مش محطة إجبارية لكل بوست»).
ARABIC_DIRECT = True
MACHINE_ARABIC = {'OSINTdefender', 'OSINTtechnical', 'OSINTLive', 'CNN Breaking', 'Investing X'}   # Arabic made by a feed service: translated properly instead
_ISR = {'مدفعية': 'المدفعية الإسرائيلية', 'طيران': 'الطيران الإسرائيلي', 'قوات': 'القوات الإسرائيلية', 'جيش': 'الجيش الإسرائيلي', 'طائرات': 'طائرات إسرائيلية',
        'مسيرة': 'مسيّرة إسرائيلية', 'مسيّرة': 'مسيّرة إسرائيلية', 'آليات': 'آليات إسرائيلية', 'دبابات': 'دبابات إسرائيلية', 'زوارق': 'زوارق إسرائيلية', 'سلطات': 'السلطات الإسرائيلية', 'شرطة': 'الشرطة الإسرائيلية'}
_FOE = r'(?:العدو|الاحتلال)(?: (?:الإسرائيلي|الاسرائيلي|الصهيوني))?'
SWAPS = [(re.compile(a), b) for a, b in [
    (r'\b(' + '|'.join(_ISR) + r') ' + _FOE + r'(?! السعودي)\b', lambda m: _ISR[m[1]]),
    (r'\bلطيران (?:العدوان|العدو) السعودي\b', 'للطيران السعودي'), (r'\bطيران (?:العدوان|العدو) السعودي\b', 'الطيران السعودي'), (r'(استهداف|قصف|غارات|غارة|نيران) العدو السعودي\b', r'\1 الجيش السعودي'), (r'^العدو السعودي (?=يستهدف|استهدف|يقصف|قصف|يشن|شن)', 'الجيش السعودي '),
    (r'\bالعدوان (السعودي|الأمريكي|الأميركي|الاميركي|الامريكي|الإسرائيلي|الاسرائيلي)\b', r'الهجوم \1'), (r'\bعدوان (سعودي|أمريكي|أميركي|إسرائيلي|اسرائيلي)\b', r'هجوم \1'),
    (r'(الضفة(?: الغربية)?|القدس) المحتلة\b', r'\1'), (r'\bشهداء\b', 'قتلى'), (r'\bالشهداء\b', 'القتلى'), (r'\bإعلام العدو السعودي\b', 'إعلام سعودي'), (r'\bشهيد(?:اً|ًا|ا)', 'قتيلاً'), (r'\bشهيدين\b', 'قتيلين'), (r'\bشهيد\b', 'قتيل'), (r'\bاستشهاد\b', 'مقتل'),
    (r'\b(?:ال)?(?:مليشيا|ميليشيا|مليشيات|ميليشيات)(?:ت)? (?:الحوثي|الحوثية)(?: الإرهابية)?\b', 'الحوثيين'),
    (r'(إسرائيلية?) معادية?\b', r'\1'), (r'\s*\bبفضل الله(?: تعالى)?\b', ''), (r'\bالغاشم(?:ة)?\b\s*', '')]]
LOADED = re.compile(r'\b(?:و|ب|ل|لل|ال|وال|بال)?(?:عدو|عدوان|إرهابي|إرهابية|إرهابيين|مليشيا|ميليشيا|مرتزقة|مجرم|جريمة|جرائم|مجزرة|معتدي|صهيوني|صهيونية|كيان|احتلال|مجاهدين)\b')
SLUR = re.compile(r'إرهابي|ارهابي|مليشيا|ميليشيا|مرتزقة|صهيوني|شهيد|شهداء|مجرم|\bالعدو\b|\bالعدوان (?:السعودي|الأمريكي|الأميركي)')
PADDING = re.compile(r'\s*[،,.]?\s*(?<!\w)و?(?:وذلك|في ظل|في وقت|في خطوة|يأتي ذلك|يأتي هذا|ويأتي|جاء ذلك|حيث|علماً|علما|يذكر أن|يُذكر أن|وسط أجواء|في انتهاك (?:صارخ|فاضح|واضح))\s.*$')
CREDIT = re.compile(r'^\W*(?:متابعة صفا|مراسل(?:نا|تنا)?(?: صفا| المسيرة| الميادين| المنار| الجديد)?|مصادر للمسيرة|خاص|بالفيديو|بالصور|شاهد|فيديو|صور|متابعات?|عاجل|هام|خبر عاجل|خبر حصري|حصري)\s*(?=[:|/–-]|في \w+\s*:)\s*[:|/–-]?\s*')
PLACES = ['لبنان', 'بيروت', 'غزة', 'الضفة_الغربية', 'القدس', 'إسرائيل', 'فلسطين', 'سوريا', 'دمشق', 'العراق', 'اليمن', 'صنعاء', 'تعز', 'الحديدة', 'السعودية', 'إيران', 'مضيق_هرمز', 'مصر', 'الأردن', 'تركيا', 'قطر', 'الإمارات', 'الكويت',
          'كوبا', 'روسيا', 'أوكرانيا', 'الصين', 'أمريكا', 'فرنسا', 'بريطانيا', 'ألمانيا', 'السودان', 'ليبيا', 'ترامب', 'آيزنكوت', 'نتنياهو', 'حزب_الله', 'حماس', 'الحوثيون', 'مجلس_الأمن', 'الأمم_المتحدة', 'النفط', 'الذهب']


# owner 2026-12-29 «شغّليها، بالشروط: … وذكر المصدر»: a post in an outlet's own words names the outlet
SOURCE_NAMES = {'almasirahnews': 'المسيرة', 'Al Jadeed': 'الجديد', 'Annahar': 'النهار', 'SANA': 'سانا', 'Investing AR': 'Investing.com', 'Elnashra': 'النشرة',
                'Lebanon 24': 'لبنان 24', 'alakhbar_news': 'الأخبار اللبنانية', 'lebanondebate': 'ليبانون ديبايت', 'almanarnews': 'المنار', 'SafaPs': 'وكالة صفا'}


SHOW_SOURCE = False   # owner 2026-12-30 «بدون مصدر»: no source line; who says or claims something stays inside the sentence
# an outlet's name after the headline: «… غرب طهران - المدن»
TAIL_OUTLET = re.compile(r'\s+[-–—|]\s*(?:نقلا عن |نقلاً عن |المصدر: ?)?(?:(?:صحيفة|وكالة|قناة|موقع|شبكة) )?[^\s\d:،-]+(?: [^\s\d:،-]+){0,2}\s*$')


def line_source(ar, x):
    """A line added to an earlier draft carries its own outlet, since the draft may come from another one."""
    if not SHOW_SOURCE or not x.get('direct') or x['src'] in RELAYS:   # owner 2026-12-29: @Zeteobot's name never appears on a post
        return ar
    head, sep, rest = ar.partition('\n')
    return head + ' (' + source_name(x) + ')' + sep + rest


def source_name(x):
    return SOURCE_NAMES.get(x.get('outlet') or x['src']) or SOURCE_NAMES.get(x['src']) or LABELS.get(x['src']) or x.get('outlet') or x['src']


def with_source(text, x):
    if not x.get('direct') or x['src'] in RELAYS:   # owner 2026-12-29: @Zeteobot's name never appears on a post
        return text
    if not SHOW_SOURCE:
        return text
    name = source_name(x)
    return text.replace('\n\n' + SIGN, '\n\nالمصدر: ' + html.escape(name, quote=False) + '\n\n' + SIGN, 1)


try:
    LABELS = json.load(open('sources.json', encoding='utf-8')).get('telegram_labels', {})
except Exception:
    LABELS = {}


NO_NEWS = re.compile(r'(?:^|:\s*)(?:و?[تي]أتي|و?جاء(?:ت)?)\s+(?:هذه|هذا|ذلك|تلك)\b')      # «these reports come…»: points at news told elsewhere


EDITED_ARABIC = set()   # Arabic sources whose wording the paid editor redoes. Empty until the owner says yes to the cost (asked 2027-01-01)


def own_arabic(x):
    """True for an item that is Arabic at the source (Persian has its own letters; machine-made Arabic is translated again)."""
    t = x['title']
    letters = re.findall(r'[^\W\d_]', t)
    return bool(ARABIC_DIRECT and x['src'] not in MACHINE_ARABIC and letters and not re.search('[پچژگیک]', t)
                and len(re.findall('[ء-ي]', t)) >= .75 * len(letters))


# owner 2026-12-30 «المصدر؟؟؟؟؟» on «إيران «تنتج مئات الطائرات…»»: a quoted sentence that names nobody. The quote was a US official's, in the Washington Post
SAYS = re.compile(r'قال|يقول|تقول|أعلن|[يت]علن|أكد|[يت]ؤكد|صر[\u0651]?ح|[يت]صر[\u0651]?ح|بحسب|وفق|نقل|كشف|[يت]كشف|أفاد|[يت]فيد|ذكر|وصف|[يت]صف|اتهم|[يت]تهم|حذ[\u0651]?ر|[يت]حذر|هدد|[يت]هدد|نفى|[يت]نفي|دعا|[يت]دعو|طالب|[يت]طالب|'
                  r'رد[\u0651]?|[يت]رد|شكك|[يت]شكك|تعهد|[يت]تعهد|زعم|[يت]زعم|اعتبر|[يت]عتبر|تقرير|تقييم|صحيفة|وكالة|وثائق|(?<!\w)عن(?!\w)|قانون|عملية|مشروع|عنوان|شعار|(?:شركة|شبكة|طراز|قناة|منصة|صاروخ|سفينة|ناقلة|حزب|حركة|برنامج|كتاب|فيلم|اتفاق|خطة)\s*$')
NO_SPEAKER = 'a quote that names nobody'


def quote_without_speaker(t):
    q = re.search(r'«([^»]+)»', t)
    return bool(q) and len(q[1].split()) >= 4 and ':' not in t[:q.start()] and not SAYS.search(t[:q.start()].rstrip()) and not SAYS.search(t[q.end():])


# owner 2026-12-30 «اليمن ولا غزة؟؟»: a blast in Gaza's Sheikh Radwan went out under «اليمن:», guessed by the sorter, and the source had cut the word «غزة» off
GAZA_CITY = re.compile(r'(?:حي |منطقة |محيط |في |ب)(?:الشيخ رضوان|الشجاعية|الرمال|التفاح|الصبرة|تل الهوا|الدرج|النصر الغربي)(?!\w)|الشيخ رضوان|تل الهوا(?!\w)|مخيم الشاطئ|مستشفى الشفاء|مجمع الشفاء')
GAZA_STRIP = re.compile(r'خان ?يونس|دير البلح|جباليا|بيت لاهيا|بيت حانون|النصيرات|مخيم البريج|مخيم المغازي|بني سهيلا|القرارة|(?<!\w)[وب]?رفح(?!\w)|مواصي|نتساريم')
CUT_OFF = re.compile(r'(?<!\w)(?<!\d )(?:مدينة|بلدة|حي|قرية|مخيم|محافظة|منطقة|شارع|في|من|على|إلى|عن|قرب|بين|خلال|مع|أن|أو|ضد|داخل|وسط|حول|عبر|[بلكفو])$')
CUT_TEXT, NO_PLACE = 'the headline is cut off', 'the place is not named'
LOCAL = {'lebanon': {'lebanondebate', 'Al Jadeed', 'Annahar', 'alakhbar_news', 'almanarnews', 'LBCI', 'NNA', 'Elnashra', 'Almodon', 'LBC'},
         'yemen': {'almasirahnews'}}


# owner 2026-12-30 «دقق في الأخبار»: slips of the sources in items that go out as they are, put right for free
SPELL = [(re.compile(a), b) for a, b in [
    (r'(?<!\w)(و?)ا(صابة|صابات|ضرار|طلاق|علان|غلاق|خلاء|سقاط)(?!\w)', lambda m: m[1] + ('أ' if m[2] == 'ضرار' else 'إ') + m[2]),
    (r'(?<!\w)(إثر|جراء|بعد|قبل|خلال|قرب)(?=(?:غارة|غارات|عدوان|هجوم|قصف|انفجار|استهداف)(?!\w))', r'\1 '),
    (r'(\d00) ?شخصا(?!\w)', r'\1 شخص'), (r'(\d) ?شخصا(?!\w)', r'\1 شخصاً')]]
# a place the reader cannot know, or a sentence translated by machine: these need the editor, not a copy
VAGUE = re.compile(r'(?<!\w)(?:في|من|إلى|على) (?:هذه |هذا )?(?:المدينة|البلدة|القرية|المحافظة|الحي)(?: نفسها)?$|(?<!\w)(?:مدينة|بلدة|قرية|محافظة) (?:سودانية|سورية|عراقية|يمنية|لبنانية|إيرانية|أوكرانية|روسية|كوبية)(?!\w)')
# owner 2027-01-01 «بدي صيغة تحريرية محترفة»: teasers and digest titles that say no news by themselves
TEASER = re.compile(r'^(?:قريب[\u064b]?ا[\u064b]?|ترقبوا|تابعونا|بالتفاصيل|تفاصيل)\s*:|وأخبار أخرى|(?<!\w)اللحظة التي (?:س|سوف)|إليكم (?:ما|أبرز|أهم)|(?:ما|كل ما) (?:تحتاج|يجب أن تعرف)')
MEANWHILE = re.compile(r'\s+في هذه ال[أا]ثناء$')
# owner 2027-01-01 «هاد خبرك والصيغة الأفضل»: a claim that the same sentence puts in doubt is written by the editor, disagreement first
DISPUTED = re.compile(r'(?:يقول|قال|يؤكد|أكد|يزعم|زعم|يعلن|أعلن|يصر|يدعي|ادعى)(?!\w).{10,}(?:لكن|بينما|فيما|في حين|غير أن|إلا أن)(?!\w).{0,60}?(?:ليس[ت]? متأكد|غير متأكد|غير مؤكد|[تي]?شكك|شكوك|تحفظ|[تي]نفي|نفت|نفى|[تي]ناقض|[تي]خالف|لا (?:دليل|أدلة|[تي]دعم)|لم [تي](?:جد|ثبت|ؤكد))')
ROUGH = re.compile(r'«هنا \d+»|تنطلق على عجل|الهجوم المفاجئ الذي')


def in_gaza(t):
    """A well-known Gaza place in a text that names neither Gaza nor another country."""
    return bool((GAZA_CITY.search(t) or GAZA_STRIP.search(t)) and not re.search('غزة|مصر|اليمن|لبنان|سوريا|العراق', t))


SAUDI = re.compile('سعودي')
YEMEN_ARMY = re.compile(r'((?:المتحدث |متحدث |الناطق )(?:العسكري |الرسمي )?(?:باسم )?)?القوات المسلحة اليمنية')


# 2027-01-01, 8:33 PM: «مراسلنا: تأكد مقتل سعيد جليلي …» lost its «مراسلنا» and went out as a confirmed fact; only some media had reported it.
# The killing of an official with nobody named as saying so is «unconfirmed reports», by rule and without a model call.
OFFICIAL = r'(?:ال)?(?:قائد|قادة|وزير|رئيس|مرشد|ممثل|نائب|مستشار|قيادي|قياديين|أمين|مسؤول|جنرال|لواء|عميد|سفير|متحدث)'
BARE_DEATH = re.compile(r'^(تأك[يّ]?دت?|مؤكد|رسمي[\u064b]?ا[\u064b]?)?\s*[:،]?\s*(?:نبأ |خبر |أنباء )?((?:مقتل|اغتيال|استشهاد|تصفية)\s.+)$')
SAID_BY = re.compile(r'[:：]|مصادر|مصدر|وسائل إعلام|إعلام|وكالة|تلفزيون|التلفزيون|قناة|أنباء|تقارير|بيان|(?<!\w)(?:وفق|بحسب|حسب|نقلا|نقلاً)|(?<!\w)(?:[تي]?علن|أعلنت?|[تي]ؤكد|أكدت?|أفادت?|[تي]فيد|قالت?|[تي]قول|[تي]نعى|نعت?|[تي]نفي|نفت?)(?!\w)|ذكرى|محاولة')


def unconfirmed(t):
    m = BARE_DEATH.match(t)
    if not m or SAID_BY.search(t) or not (m[1] or re.search(r'(?<!\w)' + OFFICIAL + r'(?!\w)', m[2])):
        return t
    return 'أنباء غير مؤكدة عن ' + m[2]


def direct_arabic(x):
    """The source's own headline, trimmed by fixed rules, or None when it needs an editor. No model call."""
    raw = ownlines.clean(x['title'].strip()) or x['title'].strip()      # owner 2027-01-01: «تفاصيل أكثر مع مراسلنا …» is the source's line, not ours
    if raw.endswith(':'):   # «name, title:» on one line and the statement on the next
        rest = [l.strip() for l in (x.get('text') or '').split('\n') if l.strip() and l.strip() != raw]
        raw += ' ' + (rest[0] if rest else '')
    t = re.sub(r'https?://\S+|\S*\b[tT]\.me/\S+|@\w+', '', raw)
    reporter = bool(re.search(r'مراسل(?:نا|تنا)? في', t))
    t = re.sub(r'[^\w\s\u064B-\u0652«»"“”()،؛:؟!.,…|%$€/–+-]', '', t.replace('#', '').replace('_', ' '))
    t = re.sub(r'\s+', ' ', t).strip(' -–|/.،:')
    t = re.sub(r'\.{2,}', '…', t)
    while CREDIT.search(t) and len(CREDIT.sub('', t).split()) >= 4:
        t = CREDIT.sub('', t)
    if len(TAIL_OUTLET.sub('', t).split()) >= 5:
        t = TAIL_OUTLET.sub('', t)
    t = re.sub(r'^في (\w+(?: \w+)?)\s*:', r'\1:', t).replace('ترمب', 'ترامب')
    t = re.sub(r'^(?:اقتصاد|سياسة|دولي|عربي|محلي|رياضة)\s*/\s*', '', t)
    t = re.sub(r'^مراسل ["“”«][^"“”»]+["“”»]\s*:\s*', '', t)
    t = re.sub(r'^([\w ]{3,22}?)\s*\|\s*(?=\w)', r'\1: ', t).replace('امريكا', 'أمريكا')
    t = re.sub(r'\s+([:،.])', r'\1', t)
    t = re.sub(r'["“”]([^"“”]+)["“”]', r'«\1»', t)
    t = LEAD_WAW.sub('', t)
    first = re.split(r'(?<=[؛!؟])\s|\.\s', t)[0].strip()
    if len(first.split()) >= 5:
        t = first
    short = PADDING.sub('', t)
    if len(short.split()) >= 6 and not NO_NEWS.search(short):   # 2026-12-30 «شو هاد؟»: the cut left «تأتي هذه الأنباء» and removed the news
        t = short
    lead = t.split(':', 1)[0].strip() if ':' in t[:70] else ''
    # what a named person or body says keeps its words; our own voice and unnamed sources get neutral ones
    quoted = bool(lead) and not reporter and not re.search(r'مصادر|مصدر|مراسل|وسائل إعلام|إعلام', lead) and lead not in [p.replace('_', ' ') for p in PLACES[:32]] and lead not in ('ايران', 'الضفة', 'جنوب لبنان')
    if not quoted:
        if x['src'] in ('alakhbar_news', 'almanarnews', 'Al Jadeed', 'lebanondebate'):
            t = re.sub(r'(مسي[\u0651]?رة|طائرة|قذيفة|غارة) معادية', r'\1 إسرائيلية', t)
        for rx, new in SWAPS:
            t = rx.sub(new, t)
    if x['src'] == 'almasirahnews':
        t = re.sub(r'^((?:متحدث |المتحدث باسم )?القوات المسلحة)(?! اليمنية)', r'\1 اليمنية', t)
    t = re.sub(r'\s+', ' ', t).strip(' -–|/.،:!؛')
    if not quoted or not SLUR.search(t):
        t = re.sub(r'(إسرائيلية?) معادية?(?!\w)', r'\1', t)
    for rx, new in SPELL:
        t = rx.sub(new, t)
    t = MEANWHILE.sub('', t)
    t = unconfirmed(t)
    t = re.sub(r'((?:ممثل|مستشار|مكتب) المرشد(?: الأعلى)?(?: الإيراني)?) علي خامنئي', r'\1', t)      # Ali Khamenei is dead, the office is Mojtaba Khamenei's
    if SAUDI.search(t):      # both sides in Yemen call themselves this; the one that counts Saudi raids is the Houthis
        t = YEMEN_ARMY.sub(lambda m: (m[1] or '') + ('الحوثيين' if m[1] else 'الحوثيون'), t)
    if in_gaza(t):
        t = t + ' غزة' if re.search(r'(?<!\w)مدينة$', t) and GAZA_CITY.search(t) else t if ':' in t[:60] else 'غزة: ' + t
    home = x['src'] in LOCAL.get(x.get('region'), ())
    named = any(p.replace('_', ' ') in t for p in PLACES[:24]) or re.search('لبنان|اليمن|يمني', t)
    why = (CUT_TEXT if CUT_OFF.search(t) else
           NO_PLACE if VAGUE.search(t) else
           'machine translation' if ROUGH.search(t) else
           'question, teaser or slogan' if TEASER.search(t) else
           'two sides disagree' if DISPUTED.search(t) else
           NO_PLACE if x.get('region') in LOCAL and ':' not in t[:60] and not home and not named else
           'fragment or too long' if not 4 <= len(t.split()) <= 24 else
           'lead-in, the news is further on' if NO_NEWS.search(t) else
           'question, teaser or slogan' if re.search(r'[؟|!]|…|\\w[ـ.]\\w*[ـ.]\\w|:.*:.*:|^(?:تابع|اشترك|انضم|احذروا|للاشتراك)|عبر الرابط|جودة منخفضة|حصاد|ترجمة صفا', t) else
           NO_SPEAKER if quote_without_speaker(t) else
           'loaded words in our voice' if LOADED.search(t) and not quoted else
           'loaded words in a statement' if quoted and SLUR.search(t) else '')
    if why:
        x['editor'] = why
        return None
    if home and ':' not in t[:60]:
        place = {'lebanon': 'لبنان', 'yemen': 'اليمن'}[x['region']]
        if not any(p.replace('_', ' ') in t for p in PLACES[:24]) and place[:4] not in t:
            t = place + ': ' + t
    x['tags'] = [p for p in PLACES if re.search(r'\b(?:و|ب|ل|ف)?' + p.replace('_', ' ') + r'\b', t)][:3]
    x['country'] = ''
    x['direct'] = True
    return drop_labels('🔴 عاجل | ' + t)


HURT = re.compile(r'شهيد|شهداء|استشه|قتيل|قتلى|مقتل|ضحي[ةه]|ضحايا|جريح|جرحى|[إا]صاب|مصاب|\b(?:kill\w*|dead|deaths?|died|injur\w*|wound\w*|casualt\w*)\b|הרוג|נהרג|פצוע|נפצע|کشته|زخمی|مجروح', re.I)


def earlier_posts(st, key, now=None):
    """Our latest headlines on the same event in the last 24 h (at most 3, oldest first), for a story about dead or injured."""
    now = now or time.time()
    out = []
    for p in reversed(st.get('published') or []):
        if key and p.get('key') == key and now - p['t'] < 24 * 3600:
            h = re.sub(r'<[^>]+>', '', p['text']).split('\n')[0].strip('🔴🌐 ')[:160]
            if h and h not in out:
                out.append(h)
        if len(out) == 3:
            break
    return out[::-1]


def earlier_note(x):
    """Owner 2027-01-01: the writer and the checker both see what we already said about the event. It names the event, it never supplies a cause."""
    if not x.get('earlier'):
        return ''
    return ('\n\nOUR EARLIER HEADLINES, filed under the same event (background, NOT part of the source): ' + ' / '.join('«' + h + '»' for h in x['earlier'])
            + '\nThey may be used only to name the event this news belongs to, and only when the SOURCE clearly speaks of the same event (same place, same time, same people). '
            'Never take from them a cause, a culprit, a number or a link that the SOURCE does not give: «during the protests» is not «because of the protests». '
            'If the link is uncertain, leave it out.')


def write(x, fix=None, model=None):
    if own_arabic(x) and x['src'] not in EDITED_ARABIC and (not fix or x.get('day')):
        ar = direct_arabic(x)
        if ar:
            log('arabic as it is, no AI', x['src'], '|', ar[9:90])
            return ar + (f'\n\nيعود الحدث إلى يوم {x["day"]}.' if x.get('day') else '')
        log('arabic needs an editor:', x['editor'], '|', x['src'], '|', x['title'][:70])
        rest = (x.get('text') or '').replace(x['title'].strip(), '').strip()
        if x['editor'] == NO_SPEAKER and not (len(rest) >= 30 and SAYS.search(rest)):
            log('held: a quote that names nobody, and the source does not say who', x['src'], '|', x['title'][:70])
            return None
        if x['editor'] == CUT_TEXT and len(rest) < 30:
            log('held: the source cut the sentence off', x['src'], '|', x['title'][-70:])
            return None
    x['direct'] = False
    user = f'SOURCE: {x["src"]}\nPUBLISHED: {x["date"].isoformat()}\nTITLE: {x["title"]}\nSUMMARY: {x["text"] or "(none)"}'
    names = verified_names(x['title'] + '\n' + (x['text'] or ''))
    if names:
        user += ('\nVERIFIED ARABIC SPELLINGS (use them exactly if you mention these names; they add no fact, title or rank): '
                 + '; '.join(f'{en} = {ar}' for ar, en in names.items()))
    if HOME.get(x['src']):
        user += (f'\nOUTLET BASED IN: {HOME[x["src"]]}. Its domestic news (ministers, army, courts, parliament, parties, towns there) often leaves the country unsaid: '
                 'for such an item that is the place, so do not hold it for a missing place. For news about other countries the usual rule stays.')
    if x.get('editor') in (CUT_TEXT, NO_PLACE):
        user += ('\nPLACE: name the country or city only when the source names it or it is certain from a place in the text (e.g. حي الشيخ رضوان is in Gaza City); '
                 'never guess. If it stays unknown, or the cut sentence cannot be completed from the SUMMARY, hold it.')
    if x.get('access') == 'headline':
        user += ('\n\nHEADLINE-ONLY SOURCE: only the headline above is available; the article was NOT read. '
                 'Write the headline only and an EMPTY body. Do not add any detail that is not in the headline.')
    if x.get('update_of'):
        user += ('\n\nUPDATE: we already published: «' + x['update_of'] + '». Lead the headline with what is NEW in this source '
                 '(e.g. who the victims were, a new toll, who is blamed); do not repeat the old facts except as brief context.')
    user += earlier_note(x)
    if fix:
        user += '\n\nA FACT-CHECKER REJECTED YOUR PREVIOUS DRAFT. Write it again and fix exactly this: ' + fix
    user = 'NOW (UTC): ' + time.strftime('%Y-%m-%d %H:%M %A', time.gmtime()) + '\n' + user
    j = parse_json(claude(WRITE_SYSTEM, user, 3000, model=model or WRITER_MODEL, tag='write',
                          effort=None if fix else WRITER_EFFORT))
    if not j or j.get('hold') or not j.get('headline'):
        log('writer held', x['src'], '|', str((j or {}).get('why') or 'no reason')[:90])
        return None
    c = lambda s: re.sub(r'\s+', ' ', re.sub(r'[*_#`]', '', str(s or ''))).strip()
    body = re.sub(r'\s+', ' ', re.sub(r'[_#`]', '', str(j.get('body') or ''))).strip()
    if body.count('**') % 2 or body.count('**') > 6:   # unbalanced or too much bold: drop the marks
        body = body.replace('**', '')
    body = re.sub(r'(?<!\*)\*(?!\*)', '', body)
    x['tags'] = [re.sub(r'[^\w]', '', str(t).replace(' ', '_'))[:25] for t in (j.get('tags') or [])][:3]
    cc = str(j.get('country') or '').strip().upper()
    x['country'] = cc if re.fullmatch(r'[A-Z]{2}', cc) else ''
    return drop_labels('🔴 عاجل | ' + c(j['headline']) + ('\n\n' + body if body else ''))


ARTICLE_SYSTEM = '\n'.join([
    'You write Arabic summaries of analysis and opinion articles for a news channel (owner 2026-12-23: separate article posts).',
    'Headline: a clear Arabic title that states the article\'s main argument or finding (max 14 words). Do not translate the original title literally.',
    'Body (owner 2026-12-27 «اطول مش لدرجة الملل لكن بكل ما هو مهم»): two short paragraphs, 5-7 sentences in all, 90-140 words, in professional Modern Standard Arabic, entirely in your own words: the main argument; the key facts, figures and evidence the writer gives; the important names; and the conclusion or what the writer expects next. Opinion stays the writer\'s: give contested claims and judgements as the writer\'s view (يرى الكاتب، برأيه), never as fact, and do not soften or sharpen them, whichever side the writer is on. Every sentence carries something important — no filler, no repetition, no generic background. Use only what the SOURCE says; never invent. Attribute the view to the writer or outlet («يرى الكاتب»، «تقول المجلة»). Never present opinion as fact. The whole post must stay under 900 characters.',
    'No quotations longer than 10 words; at most one. No URLs. No Persian words. Never start with و.',
    'Owner 2026-12-30 «خليه مقال بجد لا قصير ولا كتير طويل»: never a one-sentence post. When the source is too thin for at least 70 words of facts and argument, return {"hold":true}.',
    'Return ONLY JSON: {"headline":"...","body":"...","writer":"name of the author if given, else empty"}'])


ARTICLE_MIN = 900       # characters of real text an article post needs; feeds often carry only two or three lines
ARABIYA_ONLY = re.compile(r'قناة «?العربية|«العربية»|al.?arabiya|אל.?ערביה|al.?hadath|قناة «?الحدث', re.I)
ROBOTS = {}


def page_article(link):
    """The article's own page, read once for the one article picked in the hour. Only where robots.txt allows it and the page is free to read."""
    from urllib.parse import urlsplit
    from urllib.robotparser import RobotFileParser
    ua = 'NAYA-news-monitor/1.0'
    try:
        u = urlsplit(link)
        if u.scheme != 'https' or u.netloc in ('t.me', ''):
            return ''
        if u.netloc not in ROBOTS:
            r = requests.get(f'https://{u.netloc}/robots.txt', timeout=10, headers={'User-Agent': ua})
            rp = RobotFileParser()
            if r.status_code in (401, 403) or r.status_code >= 500:
                rp.disallow_all = True
            elif r.status_code >= 400:
                rp.allow_all = True
            else:
                rp.parse(r.text.splitlines())
            ROBOTS[u.netloc] = rp
        if not ROBOTS[u.netloc].can_fetch(ua, link):
            return ''
        r = requests.get(link, timeout=15, headers={'User-Agent': ua})
        if r.status_code != 200 or re.search(r'"isAccessibleForFree"\s*:\s*"?false', r.text, re.I):
            return ''
        if not re.search(r'charset', r.headers.get('content-type', ''), re.I):
            r.encoding = 'utf-8'
        page = re.sub(r'(?is)<(script|style|nav|footer|aside|form|figure|header)\b.*?</\1>', ' ', r.text)
        by = ''
        if u.netloc == 'alahednews.news' and 'blog-description' in page:   # the writer stands above the text, other cards and the site's own blurb around it
            w = re.search(r'(?is)/author/.*?<h5[^>]*>\s*(.*?)\s*-\s*كاتبة?\s*</h5>', page)
            by = 'بقلم: ' + html.unescape(w[1]).strip() + '\n' if w and 2 < len(w[1]) < 60 else ''
            page = page[page.index('blog-description'):]
        body = max(re.findall(r'(?is)<article\b.*?</article>', page) or [page], key=len)
        paras = [re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', t))).strip() for t in re.findall(r'(?is)<p\b[^>]*>(.*?)</p>', body)]
        return (by + '\n'.join(t for t in paras if len(t) >= 60 and not t.startswith('كانت البداية في 18 حزيران')))[:5000]
    except Exception as e:
        log('article page not read', type(e).__name__)
        return ''


def with_full_text(x):
    """True when there is enough of the article to write a real post from."""
    if len(x.get('full') or '') < ARTICLE_MIN:
        t = page_article(x.get('link') or '')
        if len(t) > len(x.get('full') or ''):
            x['full'] = t
    have = [x.get('full') or ''] + ([] if x['src'] in ARTICLE_ONLY else [x.get('text') or ''])   # a feed summary is cut at 900 characters
    return max(map(len, have)) >= ARTICLE_MIN


def write_article(x, outlet):
    full = x.get('full') or ''
    user = f'OUTLET: {outlet}\nWRITER: {x.get("author") or "(see the text)"}\nTITLE: {x["title"]}\nSUMMARY: {x["text"] or "(none)"}' + (f'\nARTICLE TEXT (as published in the feed): {full}' if len(full) > len(x.get('text') or '') + 200 else '')
    j = parse_json(claude(ARTICLE_SYSTEM, user, 1500, model=WRITER_MODEL, tag='article'))
    if not j or j.get('hold') or not j.get('headline') or not j.get('body'):
        return None
    c = lambda t: html.escape(re.sub(r'\s+', ' ', re.sub(r'[*_#`]', '', str(t or ''))).strip())
    if re.search(r'[پچژگ]|https?://', j['headline'] + j['body']):
        return None
    by = c(j.get('writer'))
    if x.get('src') in RELAYS:   # a relay's own name never appears; articles from real outlets keep theirs (owner 2026-12-30 «مصدر للمقالات ماشي»)
        return no_militia(f'<b>🟠 مقال | {c(j["headline"])}</b>\n\n{c(j["body"])}') + (f'\n\n<i>{by}</i>' if by else '')
    return no_militia(f'<b>🟠 مقال | {c(j["headline"])}</b>\n\n{c(j["body"])}') + f'\n\n<i>{c(outlet)}' + (f' — {by}' if by else '') + '</i>'


MORNING_ON = False        # owner 2026-12-25: «الغي صباحات نايا» — cancelled
MORNING_HOUR = 7          # owner 2026-12-24: daily morning words, 7:00 Beirut/Amman time
MORNING_SYSTEM = '\n'.join([
    'You write one short opening line for an Arabic news channel\'s daily morning post, placed before a quotation.',
    'Eloquent Modern Standard Arabic, warm and engaging, 6-16 words, starting with a morning greeting (صباح الخير / صباحكم نور / أسعد الله صباحكم…).',
    'It may gently echo the quotation\'s idea, but never quote it, never attribute anything, no news, no politics of the day, no emojis, no hashtags.',
    'Return ONLY JSON: {"line":"..."}'])


def morning_post(st):
    import random
    now = dt.datetime.now(ZoneInfo('Asia/Beirut'))
    day = now.strftime('%Y-%m-%d')
    if not MORNING_ON or now.hour != MORNING_HOUR or st.get('morning_day') == day:
        return
    bank = json.load(open('morning_bank.json', encoding='utf-8')).get('items', [])
    if not bank:
        return
    order = st.get('morning_order') or []
    if len(order) != len(bank) or st.get('morning_i', 0) >= len(order):
        order = list(range(len(bank))); random.shuffle(order); st['morning_order'] = order; st['morning_i'] = 0
    q = bank[order[st['morning_i']]]
    st['morning_i'] += 1
    st['morning_day'] = day
    e = lambda t: html.escape(t, quote=False)
    text = f"{'☀️' if st['morning_i'] % 2 else '🌸'} {e(q['text'])}"   # owner 2026-12-24: simple, text only, ☀️ or 🌸, no channel name
    if send(text):
        log('MORNING', q['text'][:40])


ARTICLES_PER_DAY = 8       # owner 2026-12-23: a few article posts a day, separate from breaking news
ARTICLE_GAP_S = 60 * 60   # owner 2026-12-26: «لا تنسى المقالات والتقارير»


GROUP_SYSTEM_EXTRA = '\n'.join([
    'The SOURCE contains SEVERAL statements by the SAME official, posted within minutes (owner 2026-12-14: one post per speaker).',
    'Write ONE post: headline = the official, a colon, and the most important statement (max 12 words).',
    'Body = the other important statements as short lines, each starting with "📌 " (max 4 lines, each max 14 words), most important first; skip repeats and trivia.',
    'Return ONLY JSON: {"headline":"...","body":"📌 ...\\n📌 ..."}'])


def write_group(items):
    x = {'src': items[0]['src'], 'date': items[0]['date'], 'title': items[0]['title'],
         'text': '\n---\n'.join(f"[{i['src']}] {i['title']}\n{i['text'][:600]}" for i in items)}
    j = parse_json(claude(WRITE_SYSTEM + '\n' + GROUP_SYSTEM_EXTRA,
                          f'SOURCE (several posts):\n{x["text"]}', 3000, model=WRITER_MODEL))
    if not j or j.get('hold') or not j.get('headline'):
        return None, x
    c = lambda t: re.sub(r'[ \t]+', ' ', re.sub(r'[*_#`]', '', str(t or ''))).strip()
    lines = [c(l) for l in str(j.get('body') or '').split('\n') if c(l)]
    return '🔴 عاجل | ' + c(j['headline']) + ('\n\n' + '\n'.join(lines) if lines else ''), x


# Owner 2026-12-28 «هيك اخبار تحريضية ما بدي خصوصا العربية والحدث»: their own reporting and unnamed sources are dropped, also when
# another channel relays it. A named person's statement given to them stays (she approved such posts).
BARRED = r'(?:العربية|الحدث)'
BARRED_LEAD = re.compile(r'^\W*(?:قناة\s+)?[«"“]?' + BARRED + r'(?:[ .]?نت)?[»"”]?\s*(?:[:/|–-]|عن\s|تكشف|نقلا)')
BARRED_NAME = re.compile(r'قنا(?:ة|تي)\s+[«"“]?' + BARRED + r'(?!\w)|[«"“]' + BARRED + r'(?:[ .]?نت)?[»"”]|(?:مصادر|مصدر|مراسل)\s+(?:قناة\s+)?(?:لل|ال)(?:عربية|حدث)(?!\w)(?!\s+(?:ال|سعودي|سوري))|'
                         r'العربية[ .]نت|al[- ]?arabiya|al[- ]?hadath', re.I)
UNNAMED = re.compile(r'(?<!\w)(?:ال|لل?|و)?(?:مصادر|مصدر|مصدرين|مصادرها)(?!\w)|(?<!\w)(?:sources?|exclusive)(?!\w)', re.I)


def barred_outlet(title, text='', link=''):
    if re.search(r'//(?:[\w-]+\.)*(?:alarabiya|alhadath)\.', link or '', re.I):
        return True
    t = re.sub(r'<[^>]+>', ' ', (title or '') + '\n' + (text or ''))
    return bool(BARRED_LEAD.search(title or '') or (BARRED_NAME.search(t) and UNNAMED.search(t)))


def validate(x, ar, label):
    bad = []
    if not ar.startswith('🔴 عاجل | '):
        bad.append('wrong header')
    if label and label in ar and not re.search(r'عن (مصادر|مسؤول|مسؤولين|دبلوماسي|مصدر)|' + re.escape(label) + r'\s*:', ar.split('\n')[0]):
        bad.append('names the media outlet')   # owner 2026-12-23: naming the outlet is right only for its own reporting («X عن مصادر:»)
    if barred_outlet(ar.replace('🔴 عاجل | ', '')):
        bad.append('Al Arabiya / Al Hadath own reporting')
    if re.search(r'https?://|www\.|#', ar):
        bad.append('URL or hashtag')
    if len(ar) > 900:
        bad.append('too long')
    if latin_run(ar):
        bad.append('English commentary')
    if re.search(r'(تشير|تقول|تذكر|وفق|بحسب|أفادت)\s+(المادة|المقال|التقرير|النص)|\bالمادة\b|\bالمقال\b', ar):
        bad.append('refers to the source text instead of reporting')
    if re.search('[پچژگیک]', ar) or re.search(r'شناور|سرنشين|سرنشین|پهپاد|بدون سرنش|هواشناس|بارش|برف|می‌|نمی|است\b|هستند|گزارش', ar):
        bad.append('untranslated Persian word')
    src = source_numbers(x['title'] + ' ' + x['text'])
    bad += ['number not in source: ' + n for n in numbers(ar) if n not in src]
    return bad


def check(x, ar):
    ar = ar.replace('🔴 عاجل | ', '', 1)   # internal marker, never published: the checker must not judge it (it was holding good stories as «adds urgency»)
    user = f'SOURCE ({x["src"]}):\nTITLE: {x["title"]}\nSUMMARY: {x["text"] or "(none)"}{earlier_note(x)}\n\nARABIC ALERT:\n{ar}'
    j = parse_json(claude(CHECK_SYSTEM, user, 1200, tag='check'))
    if not j or not j.get('verdict'):
        return False, 'no verdict'
    v = str(j['verdict']).upper()
    return v == 'PASS', v + (' — ' + str(j.get('issues'))[:200] if j.get('issues') else '')


MARKS = {'military': '🟠', 'politics': '🔵', 'economy': '🟢', 'humanitarian': '🟣', 'technology': '💻', 'other': '⚪'}


FIXED_TERMS = {'القثطرة': 'القسطرة', 'بالقثطرة': 'بالقسطرة', 'قثطرة': 'قسطرة'}


def to_html(ar, importance, category='other', tags=None):
    """Owner 2026-12-16: no word 'عاجل'. Red circle for urgent (importance 4-5); otherwise a colour by type of news."""
    for bad, good in FIXED_TERMS.items():          # owner 2026-12-23: known wrong renderings, corrected every time
        ar = ar.replace(bad, good)
    head, _, body = ar.partition('\n\n')
    head = LEAD_WAW.sub('', head.replace('🔴 عاجل | ', '', 1).strip())
    body = LEAD_WAW.sub('', body.strip())   # owner 2026-12-17: posts never begin with و
    esc = lambda t: html.escape(t, quote=False)
    mark = '🔴' if importance >= 4 else '🌐'   # owner 2026-12-26 (back): 🌐 for news, 🔴 for urgent
    out = '<b>' + mark + ' ' + esc(head) + '</b>'
    if body.strip() and not repeats(head, body.replace('**', '')):   # owner 2026-12-15: same as the headline -> headline only
        out += '\n\n' + re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', esc(body.strip()))   # owner 2026-12-16: key facts in bold
    tagline = ' '.join('#' + t for t in (tags or []) if t)
    return no_militia(out + '\n\n' + SIGN + ('\n' + tagline if tagline else ''))


FILLER = set('''افاد افادت قال قالت ذكر ذكرت اشار اشارت اضاف اضافت اكد اكدت اوضح اوضحت تابع تابعت نقل نقلت مصادر المصادر مصدر وفق بحسب حسب ان بان انه انها الى في من على عن مع اضافه كما الذي التي هذا هذه ذلك تلك وقد قد كان كانت محافظه مدينه منطقه بلده تقارير انباء اليوم امس حيث بعد قبل خلال'''.split())


def stem(w):
    w = re.sub('[\u064B-\u0652]', '', w)
    w = re.sub('[أإآ]', 'ا', w).replace('ة', 'ه').replace('ى', 'ي')
    for p in ('وبال', 'وال', 'بال', 'فال', 'كال', 'لل', 'ال', 'و', 'ف', 'ب', 'ل'):
        if w.startswith(p) and len(w) - len(p) >= 3:
            w = w[len(p):]; break
    if len(w) >= 5 and w[0] in 'تياسن':
        w = w[1:]
    for suf in ('يين', 'ون', 'ين', 'ات', 'يه', 'ه', 'ي'):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[:-len(suf)]; break
    return w


def repeats(head, body):
    """True when the body only says what the headline says (owner 2026-12-17: same news twice -> headline only)."""
    words = lambda t: [w for w in re.sub(r'[^\w\s]', ' ', t).split() if len(w) > 1]
    hs = {stem(w) for w in words(head)}
    new = [w for w in words(body) if stem(w) not in hs and stem(w) not in FILLER and re.sub('[أإآ]', 'ا', w).replace('ة', 'ه') not in FILLER]
    new = [w for w in new if not any(stem(w)[:4] == h[:4] for h in hs if len(h) >= 4)]
    return bool(words(body)) and len(new) <= 3


KEEP_WAW = ('وزير', 'وزار', 'وكال', 'وفد', 'وقف', 'وصول', 'واشنطن', 'ولي', 'وسائل', 'ولاي', 'وحد', 'وثيق', 'وفا', 'وسط', 'وقود', 'ورق', 'وطن', 'وضع', 'واقع', 'وكيل', 'وادي', 'وجود', 'وعد', 'وقت', 'ورش', 'وارسو', 'ويلز', 'ويتكوف', 'والتز', 'وانغ', 'وول', 'ويل', 'وليد', 'وائل', 'وهاب')


class _LeadWaw:
    """Owner 2026-12-17: a post never begins with the conjunction و (وأفادت، ويُقال، وفي ...).
    Owner 2026-12-19: only the CONJUNCTION is removed: words that start with و themselves (وصل، وقع، وزير) stay whole."""
    AFTER = set('''أفاد أفادت افاد افادت قال قالت يقال تقال ذكر ذكرت أضاف أضافت اضاف اضافت أكد أكدت اكد اكدت أشار أشارت اشار اشارت
        تابع تابعت أوضح أوضحت اوضح اوضحت كان كانت جاء جاءت في بحسب وفق وفقا نقل نقلت لفت لفتت شدد شددت أعلن أعلنت اعلن اعلنت
        يأتي تأتي من على يقول تقول يشير تشير قد لم لا بينما فيما تم جرى أظهر أظهرت اظهر اظهرت أفادت بعد قبل خلال منذ أيضا أيضاً
        هذا هذه ذلك تلك كما إذ اذ عن إلى الى أن ان إن تعد يعد تعتبر يعتبر يأتي أكدت أبلغ أبلغت أوردت أورد نشر نشرت بث بثت'''.split())

    def sub(self, _repl, text):
        t = text.lstrip()
        first = t.split(None, 1)[0] if t else ''
        plain = re.sub('[\u064B-\u0652]', '', first)
        if len(plain) > 1 and plain[0] == 'و' and plain[1:] in self.AFTER:
            return t[1:].lstrip('\u064B\u064C\u064D\u064E\u064F\u0650\u0651\u0652')
        return t


LEAD_WAW = _LeadWaw()


CHANNEL = '@GlobeWireNews'
COMMUNITY = ''   # NAYA posts to the owner's chat (2026-12-18: community request was about DAPHNE, not NAYA)
TARGET = {'chat': None, 'id': None}


# owner 2026-12-30 «ازا صار في خطأ مافي مجال تتصحح»: Edit stays after Approve, and corrects the draft and the channel's copy together
PUBLISHED_KEYS = json.dumps({'inline_keyboard': [[{'text': '✅ Published', 'callback_data': 'done'}, {'text': '✏️ Edit', 'callback_data': 'ed'}]]})
AGE_MARK_S = 45 * 60    # owner 2026-12-30 «الخبر قبل ساعة»: a draft still waiting after this shows when it arrived, above its buttons


MARK_WAITING = False      # owner 2026-12-30 «لا ما تغير شي»: not wanted; the drafts stay as they were


def mark_waiting(st):
    """Drafts that have waited long get a line «⏰ وصل 5:57 مساءً» over their buttons. Free, silent, once per draft, never on a decided one."""
    now, since = time.time(), st.setdefault('rejects_kept_from', time.time())     # earlier rejections were not recorded: those drafts are left alone
    st['rejected'] = {k: t for k, t in st.get('rejected', {}).items() if t > now - 2 * 86400}
    n = 0
    for p in st.get('published', []):
        mid = str(p.get('message_id') or '')
        if (not mid.isdigit() or p.get('aged') or p['t'] <= since or not AGE_MARK_S < now - p['t'] < 6 * 3600 or mid in st.get('approved', {})
                or mid in st['rejected'] or str((st.get('editing') or {}).get('mid')) == mid):
            continue
        at = dt.datetime.fromtimestamp(p['t'], NY)
        rows = [[{'text': f'⏰ وصل {at.hour % 12 or 12}:{at.minute:02d} {"صباحاً" if at.hour < 12 else "مساءً"}', 'callback_data': 'age'}]] + json.loads(KEYBOARD)['inline_keyboard']
        p['aged'] = True
        bot_api('editMessageReplyMarkup', chat_id=post_chat(), message_id=int(mid), reply_markup=json.dumps({'inline_keyboard': rows}))
        n += 1
        if n == 5:
            break
    return n


def post_chat():
    return TARGET['chat'] or os.environ['TELEGRAM_CHAT_ID'].strip()
BUTTONS = True   # owner 2026-12-15: Approve / Reject under each post; Approve publishes it to the channel
KEYBOARD = json.dumps({'inline_keyboard': [[{'text': '✅ Approve', 'callback_data': 'ok'}, {'text': '✏️ Edit', 'callback_data': 'ed'}, {'text': '❌ Reject', 'callback_data': 'no'}]]})
# owner 2026-12-31: one post per person. More words after the post went out come as a draft of the whole post; its Approve updates the post on the channel
ADD_KEYS = json.dumps({'inline_keyboard': [[{'text': '✅ Update the post', 'callback_data': 'ok'}, {'text': '✏️ Edit', 'callback_data': 'ed'}, {'text': '❌ Reject', 'callback_data': 'no'}]]})
MORE_KEYS = json.dumps({'inline_keyboard': [[{'text': '✅ Published · more below ⬇️', 'callback_data': 'done'}]]})


def send(text):
    tok, chat = bot_token(), post_chat()
    for _ in range(3):
        r = requests.post(f'https://api.telegram.org/bot{tok}/sendMessage', timeout=30,
                          data={'chat_id': chat, 'text': text, 'parse_mode': 'HTML', 'disable_web_page_preview': 'true',
                                **({'reply_markup': KEYBOARD} if BUTTONS else {})})
        if r.status_code == 200 and r.json().get('ok'):
            return r.json()['result']['message_id']
        if r.status_code == 429:
            time.sleep(int((r.json().get('parameters') or {}).get('retry_after', 5)) + 1)
            continue
        if r.status_code >= 500:
            return 'uncertain'   # delivery uncertain: never retry, to avoid duplicates
        try:
            why = r.json().get('description', '')[:80]
        except Exception:
            why = ''
        log('telegram send refused', r.status_code, why)
        return 'refused'
    return 'refused'


MAX_MEDIA_BYTES = 49 * 1024 * 1024   # Telegram bot upload limit is 50 MB


async def read_channel(client, st):
    """Reads the last posts of @GlobeWireNews (public). Posts NAYA did not publish — @Zeteobot's or the owner's — are
    remembered for two days, so NAYA never repeats a story already on the channel."""
    mine = {v for v in (st.get('chan_ids') or {}).values() if v}
    cp = [p for p in st.get('channel_posts', []) if p['t'] > time.time() - 7 * 86400]
    have = {p['id'] for p in cp}
    for m in await client.get_messages(CHANNEL, limit=40):
        txt = (m.message or '').strip()
        if not txt or m.id in mine or m.id in have:
            continue
        cp.append({'id': m.id, 't': m.date.timestamp(), 'text': txt[:300]})
    st['channel_posts'] = cp[-400:]


# owner 2026-12-28 «لشو بتكرر هالخبر» (the Yaounde stampede went out four times in two days): an accident is told once.
ACCIDENT = re.compile(r'(?<!\w)(?:وال|بال|لل|ال|و|ب|ل)?(تدافع(?! عن)|انهيار|حريق|حرائق|فيضان|تحطم|غرق|تصادم|اصطدام|انزلاق|انقلاب حافلة)')
# not accidents: tankers and mines at Hormuz, strikes, shells — each of those can be a new event
WAR = re.compile(r'ناقل|سفين|لغم|ألغام|مقذوف|صاروخ|مسي[ّ]?رة|غارة|غارات|قصف|هجوم|الجيش|الحرس الثوري')
PLAIN_WORDS = set('امطار غزيره مبني سكني شخص شخصا شخصين اشخاص اثنين ثلاثه اربعه خمسه سته سبعه ثمانيه تسعه عشره ايام علي الاقل جراء مقتل اصابه مدينه ولايه ارتفاع حصيله قتلي ضحايا وفاه بسبب خلال بعد قبل طوابق انباء'.split())
DEATHS = re.compile(r'مقتل|قتلى|قتيل|وفاة|وفيات|مصرع|ضحايا|جثث|جثة')


def same_accident(ar, st):
    """The earlier headline when this is another report of an accident already published in the last 7 days: the same kind of
    accident and two more rare words in common (the town, the event). A new toll is a repeat; the first deaths are not."""
    plain = lambda t: re.sub(r'<[^>]+>', '', t.split('\n')[0])
    head = plain(ar)
    kinds = set(ACCIDENT.findall(head))
    if not kinds or WAR.search(head):
        return None
    old = [plain(p['text']) for p in st.get('published', []) + st.get('channel_posts', []) if p.get('text') and p['t'] > time.time() - 7 * 86400]
    seen = {}
    for w in (w for t in old for w in _norm_words(t)):
        seen[w] = seen.get(w, 0) + 1
    generic = PLAIN_WORDS | {w for k in kinds for w in _norm_words(k)}
    mine = {w for w in _norm_words(head) - generic if seen.get(w, 0) <= 12}
    # 2026-12-29: a new toll says so itself, then the town alone is enough (Leverkusen came back this way)
    need = 1 if re.search(r'حصيلة|ارتفاع عدد', head) else 2
    for t in old:
        if kinds & set(ACCIDENT.findall(t)) and len(mine & _norm_words(t)) >= need and (DEATHS.search(t) or not DEATHS.search(head)):
            return t
    return None


# field news: the same sentence with another town is another event, so shared words alone do not make it a repeat
FIELD = re.compile(r'اقتحام|تقتحم|يقتحم|مواجهات|غارة|غارات|قصف|إطلاق نار|تطلق|يطلق|مداهم|تداهم')


def same_fact(new, old, days=False):
    """Do two headlines that share many words tell the same fact? On an error the shared words decide, except across days."""
    plain = lambda t: re.sub(r'<[^>]+>', '', t).replace('🔴 عاجل | ', '')[:200]
    # 2026-12-29: checked on 23 real pairs from the log (22 right)
    sys_ = ('Two Arabic news headlines share many words. ' + ('The second came one to three days after the first: a new raid, strike, session, price move, '
            'count or meeting on a new day is NEW, the same announcement or order told again is SAME. ' if days else '') +
            'Decide whether a reader of the FIRST already knows what the SECOND says. '
            'SAME: the same incident, statement or decision, also when it is reworded, shorter, vaguer, or reported by another outlet or another body of the same side '
            '(a ship hit a mine: the army says it, then the navy, then a news agency). '
            'NEW: another person or country speaks (one envoy at the UN, then another envoy; one state condemns, then the UN chief condemns), another action '
            '(a ship hit a mine, then a boat was destroyed), a poll, a decision such as cutting relations, another town or road, or a later step '
            '(a meeting requested, then scheduled; calls planned, then a briefing held). Sharing a topic, a place or names is not enough for SAME. '
            'Reply with one word: SAME or NEW.')
    try:
        return 'NEW' not in (claude(sys_, 'FIRST: ' + plain(old) + '\nSECOND: ' + plain(new), 5, tag='repeat') or '').upper()
    except Exception as e:
        log('headline comparison failed', type(e).__name__)
        return not days


# different words for the same thing, so that two reports of one event meet: names of the sides, strikes, deaths
SAME_WORDS = [(re.compile(a), b) for a, b in (
    (r'القوات المسلحه اليمنيه|انصار الله|قوات صنعاء|جماعه الحوثي', 'الحوثيون'), (r'الولايات المتحده|واشنطن|امريكا', 'امريكي'),
    (r'قوات التحالف|تحالف دعم الشرعيه', 'التحالف'), (r'طهران', 'ايران'), (r'هافانا', 'كوبا'), (r'تل ابيب', 'اسرائيل'), (r'موسكو', 'روسيا'),
    (r'ترمب', 'ترامب'), (r'جيزان', 'جازان'), (r'منشاه', 'محطه'), (r'معامل|ورش|مصانع', 'معمل'),
    (r'هاجم|ضربات|ضربه|قصف|غارات|غاره|استهداف|استهدف|هجوم', 'ضرب'), (r'قتلي|وفاه|مصرع|ضحايا', 'مقتل'))]
COMMON = set('بعد قبل خلال هذا هذه ذلك التي الذي منذ حتي وسط اثر بشان عبر امام تحت فوق لدي نحو عاجل قال قالت اعلن اعلنت اكد اكدت متحدث باسم رئيس وزير وزاره '
             'وزراء بيان يوم اليوم مصادر جديد جديده اكثر غير خارجيه دفاع علي الي بين ضد حول'.split())


def _stems(t):
    t = re.sub(r'<[^>]+>', '', t).split(FOOT_MARK)[0]
    t = re.sub('[\u064b-\u0652\u0640]', '', t).translate(str.maketrans('أإآىة', 'ااايه'))
    for a, b in SAME_WORDS:
        t = a.sub(b, t)
    out = set()
    for w in re.findall(r'[\u0621-\u064a]{3,}|\d+', t):
        if not w.isdigit():
            w = re.sub(r'^[وف]?(?:ال|بال|لل)(?=.{3})', '', w)
            if w in COMMON:
                continue
            w = re.sub(r'^[وبل](?=.{4})', '', w)
            if len(w) > 4:
                w = re.sub(r'(?:يين|يون|تين|ات|ون|ين|ان|يه|ها|ه|ي|ا)$', '', w)
            w = w[:5]
        out.add(w)
    return out


def nearest_posts(ar, st, n=10):
    """Owner 2026-12-29 («YOU STILL REPEATING»): the repeats told a fact that stood in the BODY of an earlier post, or came back
    hours later in other words. The new headline is matched, by its rarer words, with whole posts of the last three days."""
    now = time.time()
    posts = [p for p in st.get('published', []) + st.get('channel_posts', []) if p.get('text') and p['t'] > now - 3 * 86400]
    sets = [_stems(p['text']) for p in posts]
    count = {}
    for w in (w for s in sets for w in s):
        count[w] = count.get(w, 0) + 1
    head = _stems(ar.split('\n')[0])
    weight = {w: math.log((len(posts) + 1) / (1 + count.get(w, 0))) for w in head}
    total = sum(weight.values()) or 1
    # a shared exact figure («1237 عملية») points to the same statement, whatever the headline says
    figures = lambda t: {n for n in re.findall(r'\d{3,}', re.sub(r'(?<=\d)[,.٬](?=\d{3})', '', re.sub(r'<[^>]+>', '', t))) if not re.fullmatch(r'(19|20)\d\d', n)}
    mine = figures(ar)
    scored = sorted(((sum(weight[w] for w in head & s) / total + (1 if mine & figures(p['text']) else 0), p) for s, p in zip(sets, posts)), key=lambda x: -x[0])
    return [p for score, p in scored[:n] if score >= 0.2]


# owner 2026-12-30 «مكرر»: Kyiv's army, then Moscow's ministry, announced the same New Year truce with the same dates
TRUCE = re.compile(r'هدنة|الهدنة|وقف (?:ال)?[إا]طلاق(?: ال)? ?النار|وقف النار')
TRUCE_START = re.compile(r'بدء|يبدأ|تبدأ|بدأ|سريان|يسري|تسري|دخول|يدخل|حيز التنفيذ|\bمن \d|\bحتى \d|اعتبار[اًا]* من')
TRUCE_TURN = re.compile(r'تمديد|تمدد|يمدد|انتهاء|انتهت|خرق|انتهاك|انهيار|[إا]لغاء|تعليق|رفض|ترفض|يرفض|اتهم|تتهم|يتهم|قتل|قتيل|[إا]صاب|قصف|هجوم|هجمات|ضربات|غارة|غارات|تبادل|أسير|أسرى|استئناف')
TRUCE_SIDES = {'ukraine': 'أوكراني|اوكراني', 'lebanon': 'لبنان|حزب الله', 'gaza': 'غزة|حماس', 'yemen': 'اليمن|صنعاء|الحوثي', 'sudan': 'السودان', 'iran': '[إا]يران', 'syria': 'سوريا|السويداء', 'cuba': 'كوبا'}


def same_truce(ar, st):
    """The start of a truce is one story for two days, whichever side announces it; a breach, an extension or its end is news."""
    head = lambda t: re.sub(r'<[^>]+>', '', t).split('\n')[0]
    sides = lambda t: {k for k, rx in TRUCE_SIDES.items() if re.search(rx, t)}
    new = head(ar)
    if not (TRUCE.search(new) and TRUCE_START.search(new)) or TRUCE_TURN.search(new):
        return None
    for p in st.get('published', []) + st.get('channel_posts', []):
        if p.get('text') and p['t'] > time.time() - 2 * 86400:
            old = head(p['text'])
            if TRUCE.search(old) and TRUCE_START.search(old) and not TRUCE_TURN.search(old) and sides(old) and sides(old) == sides(new):
                return old
    return None


def same_story(ar, st, src='', words_only=False):
    return story_verdict(ar, st, src, words_only)[0] == 'SAME'


# owner 2027-01-01 «شو هالخبر»: Friday's count of raids on Yemen was taken for Tuesday's, and the post said «يعود الحدث إلى يوم الثلاثاء»
TALLY = re.compile(r'24 ساعة|\d+ غار(?:ة|ات)')


def story_verdict(ar, st, src='', words_only=False):
    """('SAME' | 'NEW' | 'DATED', the earlier post): DATED = a real development of something that happened on an earlier day,
    while the new post reads as if it had just happened (owner 2026-12-29 «بدي أخبار اللحظة مش امبارح إلا إذا صار تطور»)."""
    """Owner 2026-12-23 («مكرر»): one last check before sending — is this the same event as a post from the last 3 hours?"""
    # owner 2026-12-26 «مكرر كتير»: stories run over days — the last 6 hours in full, plus anything from the last two days
    # that shares names/words with the new headline (so an old story is never pushed out of the list)
    mine = _norm_words(ar.split('\n')[0])
    again = same_accident(ar, st)
    if again:
        log('repeat of accident:', again[:80])
        return 'SAME', None
    again = same_truce(ar, st)
    if again:
        log('repeat of a truce start:', again[:80])
        return 'SAME', None
    # owner 2026-12-27 «لشو كررت الأخبار»: a headline sharing most of its words with one from the last 24 hours is a
    # repeat outright (catches the same story worded slightly differently, before asking the model). 2026-12-28: the looser
    # three-word rule for @Zeteobot items is gone: it took every new Cuba or raid story for a repeat; the model decides those
    for p in st.get('published', []) + st.get('channel_posts', []):
        if p.get('text') and p['t'] > time.time() - 3 * 86400:
            old = p['t'] < time.time() - 86400   # 2026-12-29: up to three days back, but then the model always compares the two
            w = _norm_words(p['text'].split('\n')[0])
            sh = len(mine & w)
            r = sh / max(1, min(len(mine), len(w)))
            field = FIELD.search(ar.split('\n')[0])
            if (sh >= 4 and r >= (0.75 if field else 0.5)) or (sh >= 6 and r >= 0.4 and not field):
                # inside one big story (Cuba, 2026-12-28) every headline shares its words: unless nearly all of them match,
                # the cheap model compares the two headlines
                if (old or r < 0.85) and not same_fact(ar.split('\n')[0], p['text'].split('\n')[0], old):
                    continue
                log('repeat of:', re.sub(r'<[^>]+>', '', p['text'].split('\n')[0])[:80], '| new:', ar.split('\n')[0].replace('🔴 عاجل | ', '')[:80])
                return 'SAME', None
    if words_only:
        return 'NEW', None
    sys_ = ('You compare a new Arabic news post with posts already published (headline and body, with their age). Answer SAME if one of them, in its headline or in its body, already reports the same event '
            '(same incident, protest, strike, statement or decision), even with different wording, a different source or a vaguer «أنباء عن» phrasing. '
            'An ongoing event counts as ONE story: small follow-ups of it are SAME (more arrests, scuffles, protesters climbing a building, injuries count rising slightly, flights rerouted, another outlet or official repeating it, reactions and welcomes). '
            'Investigation status is SAME too (owner 2026-12-28 «هل هذا خبر منطقي»): «the investigation focuses on…», «authorities are examining…», «the probe continues» about an incident already published. '
            'A planned event with a known time (a truce, a meeting, a visit, a vote) is ONE story (owner 2026-12-30 «مكرر»): when its date or start was already published, the other side or another official announcing the same date is SAME. '
            'Market prices (owner 2026-12-28): a move on another day, or in the other direction, is NEW; the same day\'s same move is SAME. '
            'Follow-ups days later are SAME too (owner 2026-12-27): an apology, regret, condolence, inquiry or reaction about an incident already published (e.g. the army apologising for UN peacekeepers it killed days ago). '
            'Stories last for days: a report that repeats what was already published in the last two days (a denial already reported, the same plan or deal again, another outlet citing the same report) is SAME. '
            'Also SAME (owner 2026-12-26 «مكرر», 2026-12-27 «هالخبر تنعاد كتير»): extra name, biography or record of a person whose identity or post was already published, and updated death or injury counts of an event already published (9 dead, then 21 dead is SAME). '
            'But (owner 2026-12-26 «بكير» — Hezbollah\'s chief of staff was named 9 hours late): when the published headline only said «a senior commander / a leader / a target» without saying who, the first report of WHO was targeted or killed (name and post) is NEW and urgent. '
            'Owner 2026-12-29 «YOU STILL REPEATING»: SAME also when the main fact of the new post stands in the BODY of a published one; when it retells an event of a day '
            'or two ago as if it had just happened, or gives its reason again; when another side or outlet reports the same strike minutes later with one more place name; when it takes another figure from the same statement, tally or report. '
            'Answer NEW only if it is a different event or a major turn of the same one: first deaths (when the published post had none), official confirmation of something only reported, who is responsible, or escalation to a new place or level; '
            'the first denial, answer or confirmation by a side that has not spoken yet; what an official, a state or a party says when no published post '
            'carries that same message from them; or a different matter that only shares a name or a topic with a published post. '
            'Answer SAME only when you can point to the one published post that already tells it. '
            'Each published post carries the day and hour it went out, and NOW is given. Answer DATED instead of NEW when the news is a real development '
            '(a new toll with a new number, a new reaction, a new decision) of a strike, accident or incident that a published post reported on an EARLIER day, and the new '
            'post reads as if the incident itself happened today. The same number, target or fact again on a later day is SAME, not DATED. '
            'Reply with one word: SAME, NEW or DATED, and after SAME or DATED the number of the published post, e.g. «DATED 2».')
    plain = lambda t: re.sub(r'\s*\n\s*', ' — ', re.sub(r'<[^>]+>', '', t).replace('🔴 عاجل | ', '').split(FOOT_MARK)[0].strip())
    near = nearest_posts(ar, st)
    if not near:
        return 'NEW', None
    day = lambda t: dt.datetime.fromtimestamp(t, NY).strftime('%A %d %b %H:%M')
    r = (claude(sys_, 'PUBLISHED:\n' + '\n'.join(f"{n}. ({day(p['t'])}) {plain(p['text'])[:300]}" for n, p in enumerate(near, 1))
                + f'\n\nNOW: {day(time.time())}\nNEW: ' + plain(ar)[:400], 5, tag='repeat') or '').upper()
    m = re.search(r'\b(SAME|DATED)\b\D{0,12}(\d+)?', r)
    if not m:
        return 'NEW', None
    old = near[int(m[2]) - 1] if m[2] and 0 < int(m[2]) <= len(near) else near[0]
    if m[1] == 'DATED' and dt.datetime.fromtimestamp(old['t'], NY).date() == dt.datetime.now(NY).date():
        return 'NEW', None   # the earlier post is from today: nothing to date
    if m[1] == 'DATED' and TALLY.search(plain(ar)) and TALLY.search(plain(old['text'])):
        log('a new daily count, not an earlier event', '|', plain(ar)[:80])
        return 'NEW', None
    log('told before' if m[1] == 'SAME' else 'development of an earlier day', '| new:', plain(ar)[:80], '| earlier:', plain(old['text'])[:80])
    return m[1], old


def said_before(ar, st, speaker):
    """Owner 2026-12-28 «تكرر كتير»: Eisenkot's same warning came three times in a day with other words. When the news is a
    person's statement, the whole new post is compared with that person's posts of the last three days, headlines and bodies
    (2026-12-29: his order for a ministerial team came back 25 hours later)."""
    sp = speaker_id(speaker)
    if not sp:
        return False
    plain = lambda t: re.sub(r'<[^>]+>', '', t).replace('🔴 عاجل | ', '').split(FOOT_MARK)[0].strip()
    head = plain(ar).split('\n')[0]
    lead = re.match(r'([^:«]{3,60}?)\s*:', head)
    words = (lead.group(1).split()[-1:] if lead else re.findall(r'\w+', head)[:1])
    name = words[0] if words and len(words[0]) >= 4 else ''
    earlier = [plain(p['text'])[:450] for p in st.get('published', []) if p.get('text') and p['t'] > time.time() - 3 * 86400
               and (p.get('sp') == sp or (name and name in p['text']))][-15:]
    if not earlier:
        return False
    sys_ = ('You compare a new Arabic news post, a statement by one person, with posts already published in the last three days. Answer SAME if the '
            'same person already said its main message in one of them, even in other words, in the body text, or as another quote of the same '
            'general warning or call. Answer NEW if it is about another subject, or brings a new decision, demand, position, named threat, '
            'figure or fact. Posts by other people do not count. If unsure, answer SAME only when the subject is the same. '
            'Reply with one word: SAME or NEW.')
    try:
        ans = claude(sys_, 'PUBLISHED:\n' + '\n---\n'.join(earlier) + '\n\nNEW POST: ' + plain(ar)[:600], 5, tag='repeat')
    except Exception as e:
        log('speaker repeat check failed', type(e).__name__)
        return False
    if (ans or '').strip().upper().startswith('SAME'):
        log('said before:', sp, '| new:', head[:90])
        return True
    return False


SAME_EVENT_S = 3 * 3600   # 24 hours tried on three days of posts: it dropped 5, 4 of them developments she approved


def same_event(c, st):
    """Owner 2026-12-29 «مكرر ثلاث مرات» (three posts in 17 minutes on two jets in Tucson, all with one event key): once an event is posted,
    another report of it within three hours is a detail, not a post, unless it is urgent. Decided before any writing is paid for."""
    k = c.get('key')
    old = [p for p in st['published'][-600:] if k and p.get('key') == k and time.time() - p['t'] < SAME_EVENT_S]
    if old and c.get('update') and time.time() - old[-1]['t'] > 1800 and len(old) < 3 \
            and sum(1 for t in KEY_SOURCES.get(k, {}).values() if t > old[-1]['t']) >= 2:
        # 2026-12-30: the Lebanese army finding no weapons in the Tripoli bus came from ten outlets and was held as "same event" for two hours.
        # A new fact that two outlets carry goes on to the text checks, which still stop plain repeats.
        log('development of an event, two outlets', k[:50])
        return False
    return bool(old)


QUIET_S = 600   # owner 2026-12-30 «ليه الأخبار بالقطارة»: with fewer than QUIET_MIN drafts in ten minutes, hourly region and source limits do not hold important news back
QUIET_MIN = 5   # owner 2026-12-30: two was still a trickle (7 drafts in 26 minutes while 8 rated stories were held by the limits)


def trickle(st, waiting=0):
    return sum(1 for p in st['published'][-60:] if p.get('message_id') and p['t'] > time.time() - QUIET_S) + waiting < QUIET_MIN


REGION_WORDS = {'russia_ukraine': 'روسي|أوكراني|موسكو|كييف|بوتين|زيلينسكي|الكرملين', 'iran': 'إيران|طهران|هرمز|الحرس الثوري', 'lebanon': 'لبنان|بيروت|حزب الله',
                'israel_palestine': 'إسرائيل|نتنياهو|آيزنكوت|غزة|الضفة|القدس|حماس|فلسطين', 'yemen': 'اليمن|الحوثي|صنعاء|تعز|عدن', 'syria_iraq': 'سوريا|دمشق|العراق|بغداد',
                'gulf': 'السعودي|الإمارات|الفجيرة|قطر|الكويت|البحرين|عمان|هرمز', 'usa': 'أمريكي|واشنطن|ترامب|الولايات المتحدة', 'china': 'الصين|بكين|تايوان',
                'americas': 'كوبا|هافانا|فنزويلا|المكسيك|البرازيل'}


def quiet_fill(x, c, st, waiting):
    """In a quiet stretch a story rated 2 of 5 may go out, only politics, war, relief or economy from the first two coverage tiers."""
    return (c['importance'] == 2 and not c.get('hostile') and not c.get('claim') and x['src'] not in WEAK_SOURCES and x['src'] != 'SafaPs' and tier(c.get('region')) <= 2
            and c.get('category') in ('politics', 'military', 'humanitarian', 'economy') and budget_level() == 0 and trickle(st, waiting))


# Owner 2027-01-01, 10:25 PM «نمت؟؟ … نزل زوفار لنعرف ضربات في المنطقة», area «اسرائيل ومنطقة الخليج والأردن وإيران»: from about 6:30 PM every new missile wave was
# dropped as a repeat of the first one. An alert (sirens, launches, interceptions, blasts) in a place with no alert post in ALERT_GAP_S is a new event; until then the rest of that wave is one post.
ALERT_GAP_S = 20 * 60
ALERT = re.compile(r'صفارات|صافرات|صفّارات|(?:رصد|إطلاق|اطلاق).{0,40}(?:صواريخ|صاروخ|رشقة|مسي)|(?:تتصدى|يتصدى|التصدي|تصدي|تصدّي|اعتراض|تعترض).{0,60}(?:صواريخ|صاروخ|هجم|تهديد|مسي|أهداف)|(?:تدمير|دمرنا|دمرت|تعاملنا|التعامل|تعاملت).{0,25}(?:صواريخ|صاروخ|مسي)|الدفاعات الجوية|تهديد صاروخي|'
                   r'(?:دوي|سماع|أصوات|وقوع|صوت).{0,25}انفجار|انفجار(?:ات)? (?:جديدة |عنيفة |قوية )?(?:في|تهز)|\bsirens?\b|missile (?:alert|threat|warning|launch)|launch\w* .{0,30}missiles?|missiles? launch|intercept|air defen[cs]es?|'
                   r'explosions?|אזעק|צבע אדום|שיגור|יירוט|آژیر|پدافند|صدای (?:چند |مهیب )?انفجار', re.I)
NOT_ALERT = re.compile(r'(?:بعد|عقب|إثر) (?:دوي |إطلاق )?(?:صفارات|صافرات)|لا بلاغات|إصاب|جرح|قتل|قتيل|شهيد|شهداء|حصيلة|أمس|الماضي|انتهاء|إلغاء|رفع |يتوعد|تتوعد|سنرد|يهدد|تهدد|يحذر من|مناور|تدريب|تجريبي|مقطع|فيديو|مشاهد|لقطات|استهدفنا|لماذا|كيف|[?؟]|'
                       r'\b(?:drill|exercise|killed|wounded|injur\w+|yesterday|video|footage|analysis|why|how|toll|cancel\w*|destroyers?|tomahawks?)\b|פצוע|הרוג|נהרג|אתמול|תיעוד|תרגיל|הסתיים|ניתן לצאת|کشته|شهید|ویدئو|فیلم', re.I)
ALERT_AREAS = [(k, re.compile(v, re.I)) for k, v in {
    'israel': r'إسرائيل(?!ي)|اسرائيل(?!ي)|تل أبيب|حيفا|القدس|الجليل|النقب|إيلات|عسقلان|أشدود|بيسان|بئر السبع|ديمونا|مستوطنات|(?:الأراضي|فلسطين)[^،.]{0,14}المحتلة|\bIsrael\b|Tel Aviv|Haifa|Jerusalem|Galilee|Negev|Eilat|Beersheba|[א-ת]{3}',
    'jordan': r'الأردن|إربد|الزرقاء|الرمثا|العقبة|\bJordan\b|\bAmman\b|اردن', 'kuwait': r'الكويت|Kuwait|کویت', 'bahrain': r'البحرين|المنامة|Bahrain|Manama|بحرین',
    'qatar': r'قطر(?!ة)|الدوحة|العديد الجوية|Qatar|Doha', 'uae': r'الإمارات|دبي|أبو ?ظبي|الشارقة|الفجيرة|\bUAE\b|Emirat|Dubai|Abu Dhabi|Fujairah|امارات',
    'saudi': r'السعودية|الرياض|الخرج|الظهران|الدمام|ينبع|الجبيل|Saudi|Riyadh|Kharj|Dhahran|عربستان', 'oman': r'سلطنة عمان|مسقط|صلالة|\bOman\b|Muscat|Salalah',
    'iran tehran': r'طهران|Teh?ran|تهران|טהרן', 'iran isfahan': r'أصفهان|Isfahan|اصفهان', 'iran mashhad': r'(?:مدينة |في )مشهد(?! (?:سياسي|أمني|عام))|Mashhad', 'iran tabriz': r'تبريز|Tabriz|تبریز', 'iran shiraz': r'شيراز|Shiraz|شیراز',
    'iran bandar abbas': r'بندر ?عباس|Bandar Abbas', 'iran bushehr': r'بوشهر|Bushehr', 'iran karaj': r'كرج|Karaj|کرج', 'iran qom': r'(?:مدينة |في )قم\b|\bQom\b', 'iran natanz': r'نطنز|Natanz', 'iran fordow': r'فوردو|فردو|Fordow',
    'iran ahvaz': r'الأهواز|Ahvaz|اهواز', 'iran kermanshah': r'كرمانشاه|Kermanshah|کرمانشاه', 'iran kharg': r'جزيرة خرج|خارك|Kharg', 'iran': r'إيران(?!ي)|\bin Iran\b'}.items()]
FIRED_FROM = re.compile(r'(?:من|from) (?:إيران|ايران|Iran|اليمن|Yemen|لبنان|Lebanon|العراق|Iraq)|מאיראן', re.I)


def alert_area(title):
    """Where a live alert sounds («israel», «kuwait», «iran tehran» …), or ''. The place under attack comes before the side that fires."""
    t = re.sub('[\u064b-\u0652\u200e\u200f]', '', title or '')
    if not ALERT.search(t) or NOT_ALERT.search(t) or len(t.split()) > 26:
        return ''
    t = FIRED_FROM.sub('', t)
    at = next((k for k, rx in ALERT_AREAS if rx.search(t)), '')
    return 'israel' if not at and re.search(r'(?:الجيش|الجبهة الداخلية) الإسرائيلي', t) else at


def mark_alerts(fresh, st, now=None):
    """The first report of a new alert in each place gets x['alert'] and skips the repeat checks; no AI."""
    now, last, got = now or time.time(), st.setdefault('alerts', {}), {}
    for x in fresh:
        x.pop('alert', None)
        a = alert_area(x['title']) if x['src'] not in ARTICLE_ONLY and x['src'] not in ANALYSIS_SOURCES and now - x['date'].timestamp() < 12 * 60 else ''
        if a and a not in got and now - last.get(a, 0) > ALERT_GAP_S:
            got[a] = x
            x['alert'] = a
            log('new alert', a, x['src'], '|', x['title'][:80])
    return list(got.values())


# 2027-01-01, 11:38 PM: no time line on alert posts (owner «ليه بتضل تحطلي الساعة»)
MOURNS = re.compile(r'(?<!\w)(?:[تي]نعى|نعى|نعت|[تي]ؤكد (?:رسميا )?(?:مقتل|استشهاد|اغتيال)|[تي]علن (?:رسميا )?(?:مقتل|استشهاد))(?!\w)')


def first_confirmation(title, st):
    """2027-01-01: Iran's foreign minister mourning Jalili was held as told before, although the earlier post had no official source."""
    t = re.sub('[\u064b-\u0652]', '', title or '')
    if not MOURNS.search(t):
        return False
    name = {w for w in re.findall(r'\w{4,}', MOURNS.split(t)[-1])}
    same = [h for h in (re.sub(r'<[^>]+>|[\u064b-\u0652]', '', p['text'].split('\n')[0]) for p in st.get('published', []) + st.get('channel_posts', []) if p.get('text') and p['t'] > time.time() - 86400)
            if re.search('مقتل|اغتيال|استشهاد|نعى', h) and len(name & set(re.findall(r'\w{4,}', h))) >= 2]
    return bool(same) and not any(MOURNS.search(h) for h in same)


def told_already(x, st, c=None):
    """2026-12-28 (owner: keep the $5 cap): a third of the posts were written by the costly writer and then thrown away as
    repeats. The cheap model compares the source item with today's headlines first; anything it is not sure of is written."""
    heads = [re.sub(r'<[^>]+>', '', p['text'].split('\n')[0]).replace('🔴 عاجل | ', '')[:160]
             for p in st.get('published', []) + st.get('channel_posts', []) if p.get('text') and p['t'] > time.time() - 6 * 3600][-120:]
    # 2026-12-30 (owner: no repeats of the same news): what went out 6 to 24 hours ago, at night too, about the same region
    rx = REGION_WORDS.get((c or {}).get('region'))
    if rx:
        older = [re.sub(r'<[^>]+>', '', p['text'].split('\n')[0]).replace('🔴 عاجل | ', '')[:160] for p in st.get('published', []) + st.get('channel_posts', [])
                 if p.get('text') and time.time() - 86400 < p['t'] <= time.time() - 6 * 3600 and re.search(rx, p['text'].split('\n')[0])]
        heads = older[-60:] + heads
    if not heads or x.get('update_of'):
        return False
    sys_ = ('You compare a news item (any language) with Arabic headlines already published in the last hours. Answer SAME only if one of the '
            'headlines already tells this very fact: the same statement by the same person, the same strike, incident, decision or figure. '
            'Answer NEW if the item has a different place, a different speaker, another statement by the same speaker, a new decision, a new '
            'figure or a new step, even within the same big story. If you are not sure, answer NEW. Reply with one word: SAME or NEW.')
    try:
        r = claude(sys_, 'PUBLISHED:\n' + '\n'.join(heads) + '\n\nITEM: ' + x['title'] + '\n' + (x.get('text') or '')[:400], 5, tag='repeat')
    except Exception as e:
        log('early repeat check failed', type(e).__name__)
        return False
    return (r or '').strip().upper().startswith('SAME')


MEDIA_SEEN_FILE = 'state/media_seen.json'


def stock_photo(data):
    """Owner 2026-12-27 («ازا مافي صورة الها علاقة بالخبر ما بدي صورة القناة»): a channel's logo or stock picture is posted
    again and again, a news photo only once. A photo already seen before is not sent; the header card goes instead."""
    try:
        seen = json.load(open(MEDIA_SEEN_FILE))
    except Exception:
        seen = {}
    k = hashlib.md5(data).hexdigest()
    again = k in seen
    seen[k] = time.time()
    if len(seen) > 4000:
        seen = dict(sorted(seen.items(), key=lambda kv: kv[1])[-3000:])
    try:
        json.dump(seen, open(MEDIA_SEEN_FILE, 'w'))
    except Exception:
        pass
    return again


MEDIA_POOL = {}   # link -> (time, word set, message): recent Telegram posts that carry a photo or video


def _norm_words(s):
    out = set()
    s = re.sub('[أإآ]', 'ا', str(s)).replace('ة', 'ه').replace('ى', 'ي')
    for w in re.sub(r'<[^>]+>|[^\w\s]', ' ', s.lower()).split():
        w = re.sub(r'^(وال|بال|فال|لل|ال|و)(?=\w{3})', '', w)
        if len(w) >= 3 and not w.isdigit():
            out.add(w)
    return out


def pool_media(m, text):
    link = f'{getattr(m, "chat_id", "")}/{m.id}'
    if link not in MEDIA_POOL:
        MEDIA_POOL[link] = (time.time(), _norm_words(text[:600]), m)
    for k in [k for k, v in MEDIA_POOL.items() if v[0] < time.time() - 3600]:
        del MEDIA_POOL[k]


def borrow_media(x, text):
    """Owner 2026-12-26 («الheader ما بيغني عن الصور»): a story from a text-only source takes the photo/video
    another channel published for the same story in the last hour; the header card is the last resort."""
    mine = _norm_words(x.get('title', '')) | _norm_words(x.get('text', '')[:600]) | _norm_words(text[:500])
    cands = []
    for t, words, m in MEDIA_POOL.values():
        shared = len(mine & words)
        sc = shared / max(1, min(len(mine), len(words)))
        if shared >= 4 and sc >= 0.3 and t > time.time() - 1800:
            cands.append((sc, m))
    for sc, m in sorted(cands, key=lambda c: -c[0])[:2]:
        # owner 2026-12-26 («الخبر ما خصه بالفيديو»): a cheap check that the photo/video really shows THIS event
        cap = (getattr(m, 'message', '') or '')[:400]
        try:
            ans = claude('You decide whether a photo/video caption belongs to a news item. Answer YES only if the caption describes '
                         'the very same specific event (same incident, place and people); a related story, the same war or the same '
                         'country is NO. Answer one word: YES or NO.',
                         f'NEWS: {re.sub(r"<[^>]+>", "", text)[:500]}\n\nCAPTION: {cap}', 5)
        except Exception:
            return None
        if ans and ans.strip().upper().startswith('YES'):
            return m
    return None


LATE_VIDEO_S = 30 * 60      # a video may join a draft this long after the draft went out
LATE = {'task': None, 'tried': {}, 'same': {}, 'edits': {}}   # running job; (video, draft) pairs already compared; videos of items held as repeats; the owner's own wording


def same_story_video(m, note):
    """An item was held as a repeat of a post (in any language): its video may belong to that post."""
    if m is not None and getattr(m, 'video', None) is not None and str(note).startswith('duplicate'):
        LATE['same'][f'{getattr(m, "chat_id", "")}/{m.id}'] = time.time()


def open_drafts(st):
    """Drafts still waiting for the owner, untouched, one story each and without a video."""
    ed = str((st.get('editing') or {}).get('mid'))
    return [w for w in st.get('waves', []) if time.time() - w['first'] < LATE_VIDEO_S and not w.get('video') and not w.get('lines')
            and len(w['html']) <= 1024 and str(w['mid']) not in st.get('approved', {}) and str(w['mid']) not in st.get('rejected', {}) and str(w['mid']) != ed]


def late_pairs(st):
    """(video message, its possible drafts), newest video first. Free: shared words, or the item was held as a repeat."""
    now, out = time.time(), []
    LATE['tried'] = {k: t for k, t in LATE['tried'].items() if t > now - 2 * 3600}
    LATE['same'] = {k: t for k, t in LATE['same'].items() if t > now - 3600}
    drafts = open_drafts(st)
    for link, (t, words, m) in sorted(MEDIA_POOL.items(), key=lambda i: -i[1][0]) if drafts else []:
        if getattr(m, 'video', None) is None or t < now - LATE_VIDEO_S or getattr(getattr(m, 'chat', None), 'username', '') in NO_PHOTO_FROM:
            continue
        size = getattr(getattr(m, 'file', None), 'size', 0) or 0
        if not 0 < size <= MAX_MEDIA_BYTES:
            continue
        near = []
        for w in drafts:
            mine = _norm_words(w['html'].split(FOOT_MARK)[0])
            shared = len(mine & words)
            if (link, w['mid']) not in LATE['tried'] and (link in LATE['same'] or shared >= 4 and shared / max(1, min(len(mine), len(words))) >= 0.3):
                near.append(w)
        if near:
            out.append((link, m, near[-15:]))
    return out


async def late_video(client, st):
    """Owner 2026-12-31 «ازا الخبر معاه ڤيديو نزله»: the draft goes out at once, and a video of the same story published after it joins
    the draft while it still waits for Approve. A post already on the channel is never changed."""
    for link, m, near in late_pairs(st)[:3]:
        for w in near:
            LATE['tried'][(link, w['mid'])] = time.time()
        plain = lambda t: re.sub(r'<[^>]+>', '', t).split(FOOT_MARK)[0].strip()
        ans = await asyncio.to_thread(claude, 'A video caption (any language) and numbered Arabic news posts are given. Answer with the number of the post that reports the very same '
                                      'specific event as the caption (same incident, place, people and occasion), so that the video shows this event. A related story, the same war, '
                                      'the same country or another speech by the same person does not count. If none, or if unsure, answer 0. Reply with the number only.',
                                      f'CAPTION: {(getattr(m, "message", "") or "")[:500]}\n\nPOSTS:\n' + '\n'.join(f'{n}. {plain(w["html"])[:250]}' for n, w in enumerate(near, 1)), 5, None, None, 'check')
        n = re.match(r'\s*(\d+)', ans or '')
        if not n or not 0 < int(n[1]) <= len(near):
            continue
        w = near[int(n[1]) - 1]
        try:
            frame = await client.download_media(m, file=bytes, thumb=-1)
        except Exception:
            frame = None
        if frame and not await asyncio.to_thread(photo_fits, frame, w['html']):
            log('late video does not match the story', link, '|', plain(w['html'])[:60]); continue
        data = await client.download_media(m, file=bytes)
        if not data or w not in open_drafts(st):      # decided, edited or changed while the video was on its way
            continue
        mid, chat, cap = str(w['mid']), w.get('chat') or post_chat(), w['html']
        media = json.dumps({'type': 'video', 'media': 'attach://video', 'caption': cap, 'parse_mode': 'HTML', 'supports_streaming': True})
        r = await asyncio.to_thread(lambda: requests.post(f'https://api.telegram.org/bot{bot_token()}/editMessageMedia', timeout=180, files={'video': ('video.mp4', data)},
                                    data={'chat_id': chat, 'message_id': w['mid'], 'media': media, 'reply_markup': KEYBOARD}))
        if not (r.status_code == 200 and r.json().get('ok')):
            log('late video refused', r.status_code); continue
        w['video'] = True
        log('video added to a waiting draft', link, '->', mid, '|', plain(cap)[:60])
        # the owner may have tapped or edited during the upload: her decision and her wording stay
        keys = PUBLISHED_KEYS if mid in st.get('approved', {}) else json.dumps({'inline_keyboard': [[{'text': '❌ Rejected', 'callback_data': 'done'}]]}) if mid in st.get('rejected', {}) else None
        new = LATE['edits'].get(mid) or (w['html'] if w['html'] != cap else None)
        if new:
            await asyncio.to_thread(lambda: sure_api('editMessageCaption', chat_id=chat, message_id=w['mid'], caption=new, parse_mode='HTML', reply_markup=keys or KEYBOARD))
        elif keys:
            await asyncio.to_thread(lambda: sure_api('editMessageReplyMarkup', chat_id=chat, message_id=w['mid'], reply_markup=keys))


def start_late_video(client, st):
    """Runs beside the desk, one at a time, so an upload never holds up the news."""
    t = LATE['task']
    if t is not None:
        if not t.done():
            return
        if not t.cancelled() and t.exception():
            log('late video failed', type(t.exception()).__name__)
        LATE['task'] = None
    if BUTTONS and not budget_level() and late_pairs(st):
        LATE['task'] = asyncio.create_task(asyncio.wait_for(late_video(client, st), 420))


NO_PHOTO_FROM = {'SafaPs'}   # owner 2026-12-29: no images with the Safa logo


def photo_fits(data, text):
    """Owner 2026-12-28 («الصورة ما خصها بالخبر»: a Syrian minister's story went out with an Iranian official's photo):
    Haiku looks at a small copy of the photo and says whether it fits the story. Any doubt or error keeps the photo."""
    try:
        import io, base64
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert('RGB')
        im.thumbnail((1024, 1024))   # large enough to read a corner logo
        buf = io.BytesIO(); im.save(buf, 'JPEG', quality=80)
        img = base64.b64encode(buf.getvalue()).decode()
        ans = claude('You check whether a news photo fits its story. Answer NO only when the photo clearly belongs to something else: '
                     'it shows a different identifiable person than the one the story is about (e.g. an official with another '
                     "country's flag or insignia), a different country, or an unrelated scene. A generic or file photo of the right "
                     'person, place or subject is YES. When unsure, YES. '
                     # owner 2026-12-29: «DONT POST IMAGE THAT HAS Safa logo on it»
                     'Two cases are always NO: the logo, name or watermark of the Safa news agency («صفا», «وكالة صفا», «وكالة الصحافة الفلسطينية», SAFA, safa.ps) '
                     'appears anywhere on the image, even small in a corner; or the image is mainly the logo or ready-made title card of a news outlet or channel '
                     'rather than a photo. A small corner mark of another outlet on a real photo is fine. Answer one word: YES or NO.',
                     [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': img}},
                      {'type': 'text', 'text': 'STORY: ' + re.sub(r'<[^>]+>', '', text)[:500]}], 5, tag='check')
        return not (ans or '').strip().upper().startswith('NO')
    except Exception:
        return True


# «بيانات … تظهر» (flight data, polls, documents) announces figures, not footage (2026-12-28: a flight-data story was held)
FOOTAGE = re.compile(r'^(?!.*(?<!\w)(?:ال)?(?:بيانات|استطلاع|وثائق|دراسة|إحصاءات)(?!\w).*(?:يُظهر|يظهر|تظهر)).*?(?<!\w)(?:مشاهد|فيديو|بالفيديو|بالصور|يُظهر|يظهر|تظهر|توثّق|توثق|شاهدوا|لحظة|لقطات|مقطع مصو|مقاطع مصو|(?<!في )(?<!من )(?<!إلى )جانب من(?!\w))')   # 2026-12-28 (owner «وين الجانب»): «جانب من…» promises footage too


async def send_with_media(client, x, text):
    """Owner 2026-12-12: attach the original photo/video (as published, untouched) when the post has one."""
    m = x.get('msg')
    if m is not None and x.get('src') in NO_PHOTO_FROM and getattr(m, 'video', None) is None:
        m = None   # its photos carry its logo: another channel's photo of the story, or the header card
    if m is None or m.media is None or (getattr(m, 'video', None) is None and getattr(m, 'photo', None) is None):
        b = borrow_media(x, text)
        if b is not None:
            log('media borrowed', getattr(b, 'chat_id', ''), b.id, 'for', x.get('src'))
            m = b
    kind = None
    if m is not None and m.media is not None:
        if getattr(m, 'video', None) is not None:
            kind = 'video'
        elif getattr(m, 'photo', None) is not None:
            kind = 'photo'
    # owner 2026-12-27 «ازا خبر في مشاهد ومافي ڤيديو لا تنشره»: a post that announces footage goes out only with the video
    head = re.sub(r'<[^>]+>', '', text.split('\n')[0])
    if kind != 'video' and FOOTAGE.search(head):
        log('no video for a footage post — not sent', x.get('src'), head[:60])
        return 'no_video'
    footage = bool(FOOTAGE.search(head))   # such a post never falls back to the header card
    if kind and len(text) <= 1024:
        try:
            size = getattr(m.file, 'size', 0) or 0
            if size and size <= MAX_MEDIA_BYTES:
                data = await client.download_media(m, file=bytes)
                if kind == 'photo' and stock_photo(data):
                    log('photo is a repeated stock/logo image — header instead')
                    return send_card(text, x)
                if kind == 'photo' and not photo_fits(data, text):
                    log('photo does not match the story — header instead', x.get('src'))
                    return send_card(text, x)
                tok, chat = bot_token(), post_chat()
                method, field, fname = ('sendVideo', 'video', 'video.mp4') if kind == 'video' else ('sendPhoto', 'photo', 'photo.jpg')
                payload = {'chat_id': chat, 'caption': text, 'parse_mode': 'HTML', **({'reply_markup': KEYBOARD} if BUTTONS else {})}
                if kind == 'video':
                    payload['supports_streaming'] = 'true'
                r = requests.post(f'https://api.telegram.org/bot{tok}/{method}', data=payload,
                                  files={field: (fname, data)}, timeout=180)
                if r.status_code == 200 and r.json().get('ok'):
                    x['had_video'] = kind == 'video'
                    log(kind, 'attached', x.get('src'))
                    x['sent_media'] = (kind, data)   # the X draft reuses the same checked photo/video
                    return r.json()['result']['message_id']
                if r.status_code >= 500:
                    return 'uncertain'
                log('media send refused', r.status_code, 'falling back to text')
            else:
                log('media too large or of unknown size', size, x.get('src'))
        except Exception as e:
            log('media failed', type(e).__name__, 'falling back to text')
    if footage:
        log('video could not be attached to a footage post — not sent', x.get('src'), head[:60])
        return 'no_video'
    return send_card(text, x)


def under_card(text):
    """Owner 2026-12-30 «اما بطاقة اما خبر», «يا بنرجع للقبل او بطاقات»: the news stands on the card, and under it only the channel and the hashtags.
    An article keeps its text under the card."""
    if '🟠' in text.split('\n')[0] or FOOT_MARK not in text:
        return text.partition('\n')[2].strip()
    return text[text.rfind(FOOT_MARK):].strip()


def body_of(text):
    """What stands between the headline and the channel's name (a second line, grouped 🔹 lines); it goes on the card. Empty for an article."""
    if '🟠' in text.split('\n')[0] or FOOT_MARK not in text:
        return ''
    return re.sub(r'\n{2,}', '\n', text[:text.rfind(FOOT_MARK)].partition('\n')[2].strip())


UN_NEWS = re.compile(r'(?:(?:نائب\w* |مساعد\w* )?(?:ال?أمين العام|المتحدث باسم|المتحدثة باسم|مفوض\w*|خبراء|بعثة|مقرر\w*|منسق\w*|مبعوث\w*|وكالات|قوات|تقرير|مسؤول\w*)(?: في)? )?(?:الأمم المتحدة|للأمم المتحدة)'
                     r'|مجلس الأمن(?: الدولي|(?= ي)|(?=:))|(?:الجمعية العامة|مجلس حقوق الإنسان)(?! \w*(?:الإيراني|المصري|الوطني|العراقي))|(?:بعثة|خبراء|تقرير|مسؤول\w*|لجنة) (?:تحقيق )?(?:أممي|الأممي)|غوتيريش'
                     r'|(?:قائد |قوة |قوات |المتحدث باسم )?[«"]?ال?يونيفيل|(?:مدير\w* )?[«"]?(?:ال?يونيسف|ال?أونروا|ال?يونسكو)|(?:منظمة )?الصحة العالمية|برنامج الأغذية العالمي')
OIL = re.compile(r'(?<!\w)(?:[وبل]?ال|لل|[وبل])?(?:نفط|برنت|أوبك|خام برنت|برميل)(?!\w*ية)')
MONEY = {'الين': '¥', 'اليوان': '¥', 'اليورو': '€', 'الإسترليني': '£', 'الاسترليني': '£', 'الشيكل': '₪', 'الشيقل': '₪', 'الدولار': '$', 'الروبل': '₽',
         'الليرة التركية': '₺', 'الروبية الهندية': '₹', 'الوون': '₩', 'بيتكوين': '₿', 'البيتكوين': '₿'}      # with «ال»: the currency itself, not a price in it
RISE = re.compile(r'(?<!\w)[وبل]?(?:ارتفا|[يت]?رتفع|ارتفع|صعود|[يت]صعد|صعد|مكاسب|[يت]قفز|قفز|زيادة|[يت]زيد|نمو|[يت]نمو|انتعاش|[يت]نتعش)')
FALL = re.compile(r'(?<!\w)[وبل]?(?:تراجع|[يت]تراجع|انخفا|[يت]نخفض|انخفض|هبوط|[يت]هبط|هبط|خسائر|خسارة|[يت]خسر|خسر|انكماش|[يت]نكمش|[يت]هوي|هوى|انهيار|[يت]نهار|تباطؤ|[يت]تباطأ)')


# Owner 2027-01-01, 10:31 PM «وين العلمان مع الخبر»: the country came only from the writer, so posts copied from Arabic sources had no flag. Read from the headline, no AI;
# when it names exactly two countries, both stand on the header.
NATIONS = [(cc, re.compile(r'(?<!\w)(?:و|ب|ل|ف|ك)?(?:' + w + r')(?!\w)')) for cc, w in {
    'IR': r'إيران|ايران|لإيران|(?:ال|لل)?[إا]يراني(?:ة|ين|ون)?|طهران|(?:ال|لل)?حرس الثوري|عراقجي|خامنئي|أصفهان|تبريز|شيراز|بندر عباس|نطنز|فوردو|بوشهر|قاليباف|بزشكيان',
    'US': r'(?:ال|لل)?ولايات المتحدة|(?:ال|لل)?[أا]م[ير]{2}كي(?:ة|ين|ون)?|[أا]م[ير]{2}كا|واشنطن|ترامب|ترمب|(?:ال|لل)?بيت الأبيض|(?:ال|لل)?بنتاغون|هيغسيث|فانس|روبيو|سنتكوم',
    'IL': r'[إا]سرائيل|(?:ال|لل)?[إا]سرائيلي(?:ة|ين|ون)?|تل أبيب|آيزنكوت|نتنياهو', 'PS': r'(?:ال|لل)?فلسطيني(?:ة|ين|ون)?|فلسطين|غزة|(?:ال|لل)?ضفة الغربية|حماس|رام الله|نابلس|جنين|الخليل|خان يونس|رفح',
    'LB': r'لبنان|(?:ال|لل)?لبناني(?:ة|ين|ون)?|بيروت|حزب الله', 'SY': r'سوريا|سورية|(?:ال|لل)?سوري(?:ة|ين|ون)?|دمشق', 'IQ': r'(?:ال|لل)?عراق|(?:ال|لل)?عراقي(?:ة|ين|ون)?|بغداد',
    'YE': r'(?:ال|لل)?يمن|(?:ال|لل)?يمني(?:ة|ين|ون)?|صنعاء|(?:ال|لل)?حوثي(?:ون|ين|ة)?', 'JO': r'(?:ال|لل)?أردن|(?:ال|لل)?أردني(?:ة|ين|ون)?', 'KW': r'(?:ال|لل)?كويت|(?:ال|لل)?كويتي(?:ة|ين|ون)?',
    'BH': r'(?:ال|لل)?بحرين|(?:ال|لل)?بحريني(?:ة|ين|ون)?', 'QA': r'قطر|(?:ال|لل)?قطري(?:ة|ين|ون)?|الدوحة', 'AE': r'(?:ال|لل)?إمارات|(?:ال|لل)?إماراتي(?:ة|ين|ون)?|دبي|أبو ?ظبي',
    'SA': r'(?:ال|لل)?سعودية|(?:ال|لل)?سعودي(?:ة|ين|ون|تان|تين)?|الرياض', 'OM': r'سلطنة عمان|مسقط|(?:ال|لل)?عماني(?:ة|ين|ون)?', 'EG': r'مصر|(?:ال|لل)?مصري(?:ة|ين|ون)?|القاهرة', 'TR': r'تركيا|(?:ال|لل)?تركي(?:ة|ين)?|أنقرة|أردوغان',
    'RU': r'روسيا|(?:ال|لل)?روسي(?:ة|ين|ون)?|موسكو|(?:ال|لل)?كرملين|بوتين', 'UA': r'أوكرانيا|(?:ال|لل)?أوكراني(?:ة|ين|ون)?|كييف|زيلينسكي', 'CN': r'(?:ال|لل)?صين|(?:ال|لل)?صيني(?:ة|ين|ون)?|بكين',
    'CU': r'كوبا|(?:ال|لل)?كوبي(?:ة|ين|ون)?|هافانا', 'VE': r'فنزويلا|(?:ال|لل)?فنزويلي(?:ة|ين|ون)?', 'SD': r'(?:ال|لل)?سودان|(?:ال|لل)?سوداني(?:ة|ين|ون)?', 'LY': r'ليبيا|(?:ال|لل)?ليبي(?:ة|ين|ون)?', 'FR': r'فرنسا|(?:ال|لل)?فرنسي(?:ة|ين|ون)?|باريس|ماكرون',
    'GB': r'بريطانيا|(?:ال|لل)?بريطاني(?:ة|ين|ون)?|لندن', 'DE': r'ألمانيا|(?:ال|لل)?ألماني(?:ة|ين|ون)?|برلين', 'PK': r'باكستان|(?:ال|لل)?باكستاني(?:ة|ين|ون)?', 'IN': r'(?:ال|لل)?هند|(?:ال|لل)?هندي(?:ة|ين|ون)?', 'TW': r'تايوان|(?:ال|لل)?تايواني(?:ة|ين|ون)?'}.items()]


def nations_in(head):
    """Country codes named in a headline, in order of appearance."""
    t = re.sub('[\u064b-\u0652]', '', head)
    return [cc for _, cc in sorted((m.start(), cc) for cc, rx in NATIONS for m in [rx.search(t)] if m)]


def flags_for(head, x):
    """«IR», «US+IR» or ''. The writer's country stays first choice when the headline names none, or more than two."""
    got, one = nations_in(head), x.get('country', '')
    if len(got) == 2 and (not one or one in got):
        return '+'.join(got)
    return one or (got[0] if got else '')


def sign_for(text, x):
    """What stands on the header. Owner 2026-12-30: the UN flag on UN news («الأمم المتحدة 🇺🇳 حط علمها»), and on economy news a modern chart
    that points up, down («وازا نازل؟») or neither, beside the country's flag. Local rules, no AI."""
    head = re.sub(r'^[\W_]*(?:عاجل\s*\|\s*)?', '', html.unescape(re.sub(r'<[^>]+>', '', text.split('\n')[0])))
    if '🟠 مقال' in text:
        return x.get('country', '')
    if UN_NEWS.match(head):
        return 'UN'
    if x.get('category') != 'economy':
        return flags_for(head, x)
    main = re.split(r'\s(?:مع|بعد|رغم|وسط|عقب|بسبب|بفعل|نتيجة|قبيل)\s', head)[0]     # «تراجع النفط مع ارتفاع المخزونات» is a fall
    up, down = bool(RISE.search(main)), bool(FALL.search(main))
    way = 'UP' if up and not down else 'DOWN' if down and not up else 'FLAT'
    if OIL.search(head):                 # owner 2026-12-30 «النفط برميل»: the barrel, with the chart when the price moves
        return '🛢' if way == 'FLAT' else way + ':🛢'
    money = re.search(r'(?<!\w)[وب]?(' + '|'.join(sorted(MONEY, key=len, reverse=True)) + r')(?!\w)', main) or re.search(r'(?<!\w)لل(دولار|ين|يورو|يوان|شيكل|روبل)(?!\w)', main)
    if money:                            # currency news: a coin with that currency's sign
        sign = MONEY.get(money.group(1)) or MONEY['ال' + money.group(1)]
        return sign if way == 'FLAT' else way + ':' + sign
    return way + ':' + flags_for(head, x).split('+')[0]


FLASH = False    # owner 2027-01-01, 9:24 PM «flashing please», then 11:28 PM «خليها ثابته لكان بدون GIF» (Telegram puts a GIF mark on moving headers): still headers


# owner 2027-01-01 «البوستات اللي فيها صواريخ او صافرات انذار فيها صواريخ متحركة متل خلفية خفيفة»; not on talks or plans about missile programmes
MISSILE_NEWS = re.compile(r'صاروخ|صواريخ|باليستي|صفارات|صافرات|رشقة|توماهوك')
MISSILE_TALK = re.compile(r'برنامج\w* الصاروخي|الصواريخ الباليستية (?:ضمن|في) (?:المفاوضات|الاتفاق)|مفاوضات|صفقة|محادثات|معاهدة')


def send_card(text, x):
    """Owner 2026-12-26: posts without their own photo/video go out under a slim coloured header with the
    category only (red عاجل, blue خبر, orange مقال), like DAPHNE's cards. Falls back to plain text."""
    if len(text) <= 1024:
        try:
            import card
            kind = 'article' if '🟠 مقال' in text else 'urgent' if text.startswith('<b>🔴') else 'news'
            head, flag = text.split('\n')[0], sign_for(text, x)
            png = None
            try:
                png = card.square(kind, head, flag, body_of(text)) if SQUARE else None   # owner 2026-12-30: the square globe card with the headline on it
            except Exception as e:
                log('square card failed', type(e).__name__)
            on_card = bool(png)
            png = png or card.render(kind, flag=flag)   # owner 2026-12-26: the country's flag on the header
            if png:
                tok, chat = bot_token(), post_chat()
                payload = {'chat_id': chat, 'caption': under_card(text) if on_card else text, 'parse_mode': 'HTML', **({'reply_markup': KEYBOARD} if BUTTONS else {})}
                missiles = not on_card and kind in ('urgent', 'news') and bool(MISSILE_NEWS.search(head)) and not MISSILE_TALK.search(head)
                if missiles and not FLASH:
                    try:
                        png = card.missile_header(kind, flag=flag) or png
                    except Exception as e:
                        log('missile header failed', type(e).__name__)
                moving = None
                if FLASH and not on_card and kind in ('urgent', 'news'):
                    try:
                        moving = card.flash(kind, flag=flag, missiles=missiles)
                    except Exception as e:
                        log('flashing header failed', type(e).__name__)
                r = requests.post(f'https://api.telegram.org/bot{tok}/sendAnimation', data={**payload, 'width': card.W, 'height': card.H, 'duration': 2},
                                  files={'animation': ('header.mp4', moving, 'video/mp4')}, timeout=60) if moving else None
                if r is None or 400 <= r.status_code < 500:      # the still header, as before
                    r = requests.post(f'https://api.telegram.org/bot{tok}/sendPhoto', data=payload,
                                      files={'photo': ('card.jpg' if on_card else 'header.png', png)}, timeout=60)
                if r.status_code == 200 and r.json().get('ok'):
                    if on_card:
                        CARDS[str(r.json()['result']['message_id'])] = {'kind': kind, 'flag': flag, 'head': head, 'body': body_of(text), 'bare': True, 't': time.time()}
                    return r.json()['result']['message_id']
                if r.status_code >= 500:
                    return 'uncertain'
                log('header send refused', r.status_code, 'falling back to text')
        except Exception as e:
            log('header failed', type(e).__name__, 'falling back to text')
    return send(text)



def send_day(text):
    """«حدث في مثل هذا اليوم» as a card, with the channel and the hashtag under it; Edit draws the card again. Plain text if the card cannot be drawn or is refused."""
    head, body = text.split('\n')[0], body_of(text)
    try:
        import card
        img = card.day(head, body)
    except Exception as e:
        log('day card failed', type(e).__name__); img = None
    if img:
        r = requests.post(f'https://api.telegram.org/bot{bot_token()}/sendPhoto', files={'photo': ('card.jpg', img)}, timeout=60,
                          data={'chat_id': post_chat(), 'caption': under_card(text), 'parse_mode': 'HTML', 'reply_markup': KEYBOARD})
        if r.status_code == 200 and r.json().get('ok'):
            mid = r.json()['result']['message_id']
            CARDS[str(mid)] = {'kind': 'day', 'flag': '', 'head': head, 'body': body, 'bare': True, 't': time.time()}
            return mid
        if r.status_code >= 500:
            return 'uncertain'
        log('day card refused', r.status_code)
    return send(text)


def redraw_card(chat, mid, new, markup, ch=None):
    """An edited headline is drawn on the picture again, on the draft and on the channel's copy. None when the picture can stay as it is."""
    c, head = CARDS.get(str(mid)), new.split('\n')[0]
    if not c or c['head'] == head and c.get('body') == body_of(new) or len(new) > 1024:
        return None
    try:
        import card
        kind = 'article' if '🟠' in head else 'urgent' if '🔴' in head else 'news' if '🌐' in head else c['kind']
        img = card.square(kind, head, c['flag'], body_of(new))
        bare = bool(img)
        img = img or card.render(kind, flag=c['flag'])     # a headline too long for the card: the slim header, with the headline in the text
        if not img:
            return None
        cap = under_card(new) if bare else new
        url = f'https://api.telegram.org/bot{getattr(TL, "tok", None) or bot_token()}/editMessageMedia'
        media = lambda ref: json.dumps({'type': 'photo', 'media': ref, 'caption': cap, 'parse_mode': 'HTML'})
        r = requests.post(url, data={'chat_id': chat, 'message_id': mid, 'media': media('attach://photo'), 'reply_markup': markup},
                          files={'photo': ('card.jpg', img)}, timeout=60)
        j = r.json()
        if not j.get('ok'):
            log('card not redrawn', r.status_code, str(j.get('description'))[:80])
            return None
        c.update(kind=kind, head=head, body=body_of(new), bare=bare)
        if ch:
            fid = ((j.get('result') or {}).get('photo') or [{}])[-1].get('file_id')
            r2 = requests.post(url, data={'chat_id': CHANNEL, 'message_id': ch, 'media': media(fid)}, timeout=60).json() if fid else {}
            if not r2.get('ok'):
                log('channel card not redrawn', str(r2.get('description'))[:80])
                bot_api('editMessageCaption', chat_id=CHANNEL, message_id=ch, parse_mode='HTML', caption=new)     # the old headline is still on that picture: the text carries the new one
        return j
    except Exception as e:
        log('card not redrawn', type(e).__name__)
        return None


TL = threading.local()   # the bot whose button/reply is being handled in this thread


def bot_api(method, _tok=None, _files=None, **data):
    tok = _tok or getattr(TL, 'tok', None) or bot_token()
    r = requests.post(f'https://api.telegram.org/bot{tok}/{method}', data=data, files=_files, timeout=40)
    try:
        return r.status_code, r.json()
    except Exception:
        return r.status_code, {}


def sure_api(method, **data):
    """Button labels and pop-ups only (never a post, which could go out twice): tried again when the connection drops.
    2026-12-30: a dropped connection left «Approve» on three posts that were already in the channel."""
    for n in range(3):
        try:
            return bot_api(method, **data)
        except requests.RequestException as e:
            log('button label, try', n + 1, type(e).__name__)
            time.sleep(1 + n)
    return 0, {}


def handle_click(q, st):
    """One tap on Approve or Reject. Only the owner's own taps, in the owner's own chat, count."""
    owner = os.environ['TELEGRAM_CHAT_ID'].strip()
    m = q.get('message') or {}
    chat = str((m.get('chat') or {}).get('id'))
    if str((q.get('from') or {}).get('id')) != owner or chat not in (owner, str(TARGET['id'])):
        log('button tap ignored: not from the owner chat', str(q.get('data'))[:10])
        sure_api('answerCallbackQuery', callback_query_id=q['id']); return
    log('button tap', str(q.get('data'))[:10], m.get('message_id'))
    mid, what = m.get('message_id'), q.get('data')
    if str(what).startswith('poll_'):      # the audience polls have their own buttons (polls.py)
        import polls
        return polls.click(q, st, bot_api, sure_api, bot_token(), CHANNEL, log)
    if str(what).startswith('tt_'):        # so do the TikTok cards (tiktok.py)
        import tiktok
        return tiktok.click(q, st, bot_api, sure_api, log)
    mk = ('z:' if getattr(TL, 'tok', None) and TL.tok == os.environ.get('ZETEO_BOT_TOKEN', '').strip() else '') + str(mid)   # the two bots number their messages separately
    done = st.setdefault('approved', {})
    if what == 'ok':
        if mk in done:
            sure_api('editMessageReplyMarkup', chat_id=chat, message_id=mid,
                     reply_markup=PUBLISHED_KEYS)
            sure_api('answerCallbackQuery', callback_query_id=q['id'], text='Already published'); return
        add, ch = st.get('merge', {}).get(mk), None
        if add:      # more words by the same person: the post on the channel is corrected, no second post
            f = 'text' if 'text' in m else 'caption'
            code, j = bot_api('editMessageText' if f == 'text' else 'editMessageCaption', chat_id=CHANNEL, message_id=add['ch'],
                              **{f: m.get(f) or '', 'entities' if f == 'text' else 'caption_entities': json.dumps(m.get('entities' if f == 'text' else 'caption_entities') or [])})
            why = str(j.get('description') or '').lower()
            if j.get('ok') or 'not modified' in why:
                j, ch = {'ok': True}, add['ch']
            elif 'not found' in why:      # the post is no longer on the channel
                add = None
        if not add:
            code, j = bot_api('copyMessage', chat_id=CHANNEL, from_chat_id=chat, message_id=mid,
                              reply_markup=json.dumps({'inline_keyboard': []}))
        if j.get('ok'):
            done[mk] = time.time()
            st.setdefault('chan_ids', {})[mk] = ch or (j.get('result') or {}).get('message_id')
            sure_api('editMessageReplyMarkup', chat_id=chat, message_id=mid,
                    reply_markup=PUBLISHED_KEYS)
            sure_api('answerCallbackQuery', callback_query_id=q['id'], text='Published ✅')
            log('approved -> channel', mid)
        else:
            why = (j.get('description') or str(code))[:120]
            log('approve failed', code, why)
            sure_api('answerCallbackQuery', callback_query_id=q['id'], show_alert='true',
                    text='Not published: ' + why + ' (is the bot an admin of the channel with "Post messages"?)')
    elif what == 'ed':   # owner 2026-12-17: edit a post before (or after) publishing
        old = m.get('text') or m.get('caption') or ''
        c = CARDS.get(str(mid)) if not mk.startswith('z:') else None
        if c and c.get('bare'):      # the headline is on the card only: the text to edit shows it again
            old = html.unescape(re.sub(r'<[^>]+>', '', c['head'] + '\n\n' + (c['body'] + '\n\n' if c.get('body') else ''))) + old
        code, j = bot_api('sendMessage', chat_id=chat, text='✏️ Send the corrected post as a reply to this message. '
                          'The first line becomes the bold headline; **text** makes bold. Current text:\n\n' + old,
                          reply_markup=json.dumps({'force_reply': True, 'input_field_placeholder': 'Corrected post'}))
        if (st.get('editing') or {}).get('prompt'):   # a second tap on Edit: remove the older prompt
            bot_api('deleteMessage', chat_id=chat, message_id=st['editing']['prompt'])
        st['editing'] = {'chat': chat, 'mid': mid, 'kind': 'caption' if 'caption' in m or 'text' not in m else 'text',
                         'prompt': (j.get('result') or {}).get('message_id')}
        sure_api('answerCallbackQuery', callback_query_id=q['id'], text='Send the corrected text')
    elif what == 'no':
        if not mk.startswith('z:'):
            st.setdefault('rejected', {})[str(mid)] = time.time()
        add = st.get('merge', {}).pop(mk, None)
        if add:      # only the added words are refused: the post on the channel stays, and later words may still join it
            for v in same_draft(st, mid):
                v.update({k: add['prev'][k] for k in ('mid', 'html', 'lines')})
            sure_api('editMessageReplyMarkup', chat_id=chat, message_id=add['old'], reply_markup=PUBLISHED_KEYS)
        # a line added later would bring a rejected draft back with its buttons
        st['waves'] = [w for w in st.get('waves', []) if str(w['mid']) != str(mid)]
        for box in ('live', 'groups'):
            st[box] = {k: v for k, v in st.get(box, {}).items() if str(v['mid']) != str(mid)}
        sure_api('editMessageReplyMarkup', chat_id=chat, message_id=mid,
                reply_markup=json.dumps({'inline_keyboard': [[{'text': '❌ Rejected', 'callback_data': 'done'}]]}))
        sure_api('answerCallbackQuery', callback_query_id=q['id'], text='Rejected')
    elif what == 'done' and any(a['old'] == mk for a in st.get('merge', {}).values()):
        sure_api('answerCallbackQuery', callback_query_id=q['id'], text='The newer version is below: approve or edit it there')
    elif what == 'done' and mk in done:      # posts published before Edit stayed: a tap on «Published» brings it back
        sure_api('editMessageReplyMarkup', chat_id=chat, message_id=mid, reply_markup=PUBLISHED_KEYS)
        sure_api('answerCallbackQuery', callback_query_id=q['id'], text='Tap ✏️ Edit to correct it, here and on the channel')
    else:
        sure_api('answerCallbackQuery', callback_query_id=q['id'])


def handle_reply(msg, st):
    """The owner's corrected text for the post being edited."""
    owner = os.environ['TELEGRAM_CHAT_ID'].strip()
    ed = st.get('editing')
    log('owner message', 'editing ' + str((ed or {}).get('mid')), 'reply_to ' + str((msg.get('reply_to_message') or {}).get('message_id')),
        'from_owner' if str((msg.get('from') or {}).get('id')) == owner else 'other')
    if not ed and str((msg.get('from') or {}).get('id')) == owner and (msg.get('text') or '').strip():
        bot_api('sendMessage', chat_id=str(msg['chat']['id']), text='To change a post, tap ✏️ Edit under it first, then send the new text.')
        return
    if not ed or str((msg.get('from') or {}).get('id')) != owner or str((msg.get('chat') or {}).get('id')) != str(ed.get('chat', owner)):
        return
    chat = str(ed.get('chat', owner))
    reply_to = (msg.get('reply_to_message') or {}).get('message_id')
    # any text the owner sends while an edit is open is the new post (tapping Edit twice made two prompts)
    raw = (msg.get('text') or '').strip()
    if not raw:
        return
    esc = lambda t: html.escape(t, quote=False)
    bold = lambda t: re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', esc(t))
    keep = [l for l in raw.split('\n') if not re.match(r'\s*(@GlobeWireNews|t\.me/GlobeWireNews|' + FOOT_MARK + ')', l)]
    tags = ' '.join(t for l in keep if re.fullmatch(r'\s*(#\S+\s*)+', l) for t in l.split())
    raw = '\n'.join(l for l in keep if not re.fullmatch(r'\s*(#\S+\s*)+', l)).strip()
    head, _, body = raw.partition('\n')
    new = '<b>' + esc(head.strip().replace('**', '')) + '</b>' + ('\n\n' + bold(body.strip()) if body.strip() else '') + '\n\n' + SIGN + ('\n' + esc(tags) if tags else '')
    approved = str(ed['mid']) in st.get('approved', {})
    mk = PUBLISHED_KEYS if approved else keys_for(st, ed['mid'])
    method, field = ('editMessageCaption', 'caption') if ed['kind'] == 'caption' else ('editMessageText', 'text')
    zeteo = bool(getattr(TL, 'tok', None)) and TL.tok == os.environ.get('ZETEO_BOT_TOKEN', '').strip()
    ch = st.get('chan_ids', {}).get(('z:' if zeteo else '') + str(ed['mid']))
    j = redraw_card(chat, ed['mid'], new, mk, ch if approved else None) if not zeteo and ed['kind'] == 'caption' else None
    redrawn = bool(j)
    c = CARDS.get(str(ed['mid'])) if not zeteo else None
    if not redrawn and c and c.get('bare'):
        if c['head'] == new.split('\n')[0] and c.get('body') == body_of(new):
            new = under_card(new)
        else:                      # the picture could not be drawn again: the corrected headline goes in the text
            c['bare'] = False
    if not redrawn:
        code, j = bot_api(method, chat_id=chat, message_id=ed['mid'], parse_mode='HTML', reply_markup=mk, **{field: new})
    if j.get('ok') and approved and ch and not redrawn:
        bot_api(method, chat_id=CHANNEL, message_id=ch, parse_mode='HTML', **{field: new})
    for x in (ed.get('prompt'), msg.get('message_id')):
        if x:
            bot_api('deleteMessage', chat_id=chat, message_id=x)
    if j.get('ok'):
        LATE['edits'][str(ed['mid'])] = new
        log('post edited', ed['mid'], 'and channel copy' if approved and ch else '')
        if not zeteo:
            try:
                import tiktok
                tiktok.edited(st, ed['mid'], new, bot_api, chat)
            except Exception as e:
                log('tiktok card not corrected:', type(e).__name__)
        # her wording stays: no other story is added to a post she edited
        for w in st.get('groups', {}).values():
            if str(w['mid']) == str(ed['mid']):
                w['closed'] = True
        st['waves'] = [w for w in st.get('waves', []) if str(w['mid']) != str(ed['mid'])]
        for v in st.get('live', {}).values():      # 2026-12-31: one post per person, so later words go under her corrected text
            if str(v['mid']) == str(ed['mid']):
                v['html'] = new
    else:
        log('edit failed', ed['mid'], str(j.get('description'))[:80])
        bot_api('sendMessage', chat_id=chat, text='Edit failed: ' + str(j.get('description'))[:150])
    st.pop('editing', None)


async def button_listener(st, stop_at, which='naya'):
    """Owner 2026-12-27 «الapproval bottom مش شغالة»: the listener could die on one network error during start-up and
    the buttons stayed dead for the whole run. It is now restarted whenever it fails."""
    while time.time() < stop_at:
        try:
            await _button_listener(st, stop_at, which)
            if not BUTTONS:
                return
        except Exception as e:
            log('button listener restarted after', type(e).__name__)
        await asyncio.sleep(5)


async def _button_listener(st, stop_at, which='naya'):
    """Long-polls one bot for button taps, so Approve publishes within seconds."""
    global BUTTONS
    tok = bot_token(which)
    api = lambda m, **d: bot_api(m, _tok=tok, **d)
    okey = 'tg_offset' if which == 'naya' else 'tg_offset_zeteo'

    def run(fn, *a):
        TL.tok = tok
        try:
            return fn(*a)
        finally:
            TL.tok = None
    code, j = await asyncio.to_thread(api, 'getWebhookInfo')
    if (j.get('result') or {}).get('url'):
        if which == 'naya':
            BUTTONS = False
        log('buttons off for', which, ': the bot has a webhook set elsewhere'); return
    if which != 'naya':
        c, status = {}, None
    elif not COMMUNITY:
        c = {}
    else:
        code, c = await asyncio.to_thread(bot_api, 'getChat', chat_id=COMMUNITY)
    if which == 'naya':
        me = (await asyncio.to_thread(api, 'getMe'))[1].get('result', {}).get('id')
        code2, mem = await asyncio.to_thread(api, 'getChatMember', chat_id=COMMUNITY, user_id=me)
        status = (mem.get('result') or {}).get('status')
    if which != 'naya':
        pass
    elif c.get('ok') and status in ('administrator', 'creator', 'member'):
        TARGET['chat'], TARGET['id'] = COMMUNITY, (c.get('result') or {}).get('id')
        log('posting to community', COMMUNITY, (c.get('result') or {}).get('title'), status)
    else:
        log('community not reachable, posting to owner chat', COMMUNITY, str(c.get('description'))[:60], status)
    log('button listener ready', which)
    while time.time() < stop_at:
        try:
            code, j = await asyncio.to_thread(api, 'getUpdates', offset=st.get(okey, 0), timeout=25,
                                              allowed_updates=json.dumps(['callback_query', 'message']))
            if code == 409:   # previous job's poll still open, or another program reads this bot's updates
                log('button listener: conflict (409), retrying in 30 s')
                await asyncio.sleep(30); continue
            for u in j.get('result', []):
                st[okey] = u['update_id'] + 1
                if u.get('callback_query'):
                    await asyncio.to_thread(run, handle_click, u['callback_query'], st)
                elif u.get('message'):
                    await asyncio.to_thread(run, handle_reply, u['message'], st)
        except Exception as e:
            log('button listener', type(e).__name__)
            await asyncio.sleep(5)


# ---------- drafts for X ----------
# Owner 2026-12-28 («لا ل X», «عندي @TeleXBridge_bot»): news for X reaches the owner on a separate bot, as a short version
# without the header card, with its own Approve / Edit / Reject. This code never writes to the Telegram channel.
# Only the owner's Approve tap posts to X, through her IFTTT applet (event naya_x: Value1 -> post on X, text only for now).
# Without the IFTTT_KEY secret an approval is only recorded, and says so.
X_LIMIT = 280
X_MIN_IMPORTANCE = 4   # owner 2026-12-30 «ابعت اخبار وانا بختار»: every urgent (🔴) post is offered on the X bot and she picks; nothing reaches X without her tap
X_PER_DAY = 60          # drafts offered a day: a safety limit only (about 50 urgent posts on 2026-12-29)
X_KEYBOARD = json.dumps({'inline_keyboard': [[{'text': '✅ Approve', 'callback_data': 'xok'}, {'text': '✏️ Edit', 'callback_data': 'xed'}, {'text': '❌ Reject', 'callback_data': 'xno'}]]})
X_BOT = {'ok': True, 'buttons': True}   # set by the listener: token refused / buttons unusable
X_TASKS = set()
X_ORDER = asyncio.Lock()                # drafts go out one at a time, in the order of the Telegram posts


def x_token():
    return os.environ.get('X_BOT_TOKEN', '').strip()


def x_len(t):
    """Length as X counts it: Arabic, Latin and common punctuation 1 each, emoji and the rest 2."""
    return sum(1 if ord(c) <= 4351 or 8192 <= ord(c) <= 8205 or 8208 <= ord(c) <= 8223 or 8242 <= ord(c) <= 8247 else 2 for c in t)


X_TAGS = ('#عاجل', '#خبر')


def x_tag(text, sp=''):
    """The one hashtag of an X post (owner 2027-01-01 «الأفضل بوستات X يحملو #خبر أما #عاجل»), by the same rule as the label on the video cards."""
    return X_TAGS[0] if re.sub(r'<[^>]+>', '', text).lstrip().startswith('🔴') and not sp else X_TAGS[1]


def x_tagged(text, rec, st):
    """Her own wording, or a draft from before the hashtag rule, with its hashtag. Nothing is cut: without room for it the text stays as it is."""
    if any(t in text.split() for t in X_TAGS):
        return text
    head = text.split('\n')[0].strip()
    kind = next((r['kind'] for r in st.get('tiktok', {}).values() if r.get('text', '').split('\n')[0].strip() == head), '')
    out = text + '\n\n' + (rec.get('tag') or (X_TAGS[1] if kind == 'statement' else x_tag(text)))
    return out if x_len(out) <= X_LIMIT else text


def x_text(text, sp=''):
    """The Telegram post as an X post: plain text, no channel name, whole sentences only, then one hashtag (x_tag), at most 280 characters in all."""
    tag = '\n\n' + x_tag(text, sp)
    room = X_LIMIT - x_len(tag)
    lines = html.unescape(re.sub(r'<[^>]+>', '', text)).split('\n')
    lines = [l for l in lines if l.strip() != SIGN and not re.fullmatch(r'\s*(#\S+\s*)+', l)]
    head, body = re.sub(r'^([^\w#]*)(?:خبر\s+)?عاجل\s*[|:：\-–—]+\s*', r'\1', lines[0].strip()), '\n'.join(lines[1:]).strip()
    if x_len(head) > room:
        while x_len(head) > room - x_len('…'):
            head = head.rsplit(None, 1)[0] if ' ' in head else head[:-1]
        return head + '…' + tag
    out = head
    for i, part in enumerate(re.split(r'(?<=[.؟!؛])\s+|\n+', body) if body else []):
        cand = out + ('\n\n' if i == 0 else ' ') + part
        if x_len(cand) > room:
            break
        out = cand
    return out.rstrip('؛ ') + tag


def send_x(text, media):
    """Sends one draft to the owner's chat with the X bot. Returns (message id, kind) or None."""
    data = {'chat_id': os.environ['TELEGRAM_CHAT_ID'].strip(), **({'reply_markup': X_KEYBOARD} if X_BOT['buttons'] else {})}
    ways = [('sendMessage', {**data, 'text': text, 'disable_web_page_preview': 'true'}, None)]
    if media:
        kind, blob = media
        ways.insert(0, ('sendVideo', {**data, 'caption': text, 'supports_streaming': 'true'}, {'video': ('video.mp4', blob)}) if kind == 'video'
                    else ('sendPhoto', {**data, 'caption': text}, {'photo': ('photo.jpg', blob)}))
        if kind == 'video' and FOOTAGE.search(text.split('\n')[0]):
            ways.pop()   # a footage post never goes out without its video
    for method, payload, files in ways:
        for _ in range(2):
            r = requests.post(f'https://api.telegram.org/bot{x_token()}/{method}', data=payload, files=files, timeout=180)
            if r.status_code == 429:
                time.sleep(int((r.json().get('parameters') or {}).get('retry_after', 5)) + 1)
                continue
            break
        if r.status_code == 200 and r.json().get('ok'):
            return r.json()['result']['message_id'], 'caption' if files else 'text'
        if r.status_code >= 500:
            return None      # delivery uncertain: never retried, to avoid duplicates
        log('x draft refused', method, r.status_code)
    return None


def x_places(st):
    """How many more drafts X may get today (New York)."""
    day0 = dt.datetime.now(NY).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return X_PER_DAY - sum(1 for v in st['x'].values() if v.get('pick') and v['t'] >= day0)


def queue_x(x, text, st, sp=''):
    """Runs beside the desk, so a slow or failing X bot never delays or stops the Telegram drafts."""
    media = x.pop('sent_media', None)
    if not x_token() or not X_BOT['ok']:
        return
    if media is None and FOOTAGE.search(re.sub(r'<[^>]+>', '', text.split('\n')[0])):
        return

    async def go():
        try:
            async with X_ORDER:
                t = x_text(text, sp)
                if x_places(st) <= 0:
                    return
                sent = await asyncio.to_thread(send_x, t, media)
            if sent:
                st['x'][str(sent[0])] = {'t': time.time(), 'text': t, 'status': 'waiting', 'pick': 1, 'tag': x_tag(text, sp)}
                log('X draft', sent[0], '|', t.split('\n')[0][:70])
        except Exception as e:
            log('x draft failed', type(e).__name__)
    task = asyncio.create_task(go())
    X_TASKS.add(task)
    task.add_done_callback(X_TASKS.discard)


IFTTT_EVENT = 'naya_x'
X_HANDLE = 'LilyZ008'      # X posts go to this account through Buffer Free once it is connected there (owner 2026-12-31 «خلينا على buffer»). Empty = always IFTTT
X_LIMIT_24H = 30           # posts on X in 24 hours through Buffer (owner 2026-12-31 «بدي ارفع العدد عن 15»). The most Buffer Free can carry beside TikTok: see tiktok.LOOKS_24H


def ifttt_key():
    return os.environ.get('IFTTT_KEY', '').strip().rstrip('/').split('/')[-1]   # the bare key, or the whole maker.ifttt.com/use/... address


def post_to_x(text):
    """Hands one approved text to IFTTT. 'sent', 'refused' (nothing was posted) or 'uncertain' (never retried, to avoid a double post)."""
    try:
        r = requests.post(f'https://maker.ifttt.com/trigger/{IFTTT_EVENT}/with/key/{ifttt_key()}', json={'value1': text}, timeout=30)
    except requests.exceptions.ConnectTimeout:
        return 'refused'
    except Exception as e:
        log('ifttt', type(e).__name__)   # the type only: the address holds the key
        return 'uncertain'
    log('ifttt answered', r.status_code)
    return 'sent' if r.status_code == 200 else 'uncertain' if r.status_code >= 500 else 'refused'


def x_by_buffer(st):
    """True once the X account has been seen in Buffer, and for good from then on: a later problem is reported to her and never sends a post
    back through IFTTT, where it could go out twice. Until then every post goes through IFTTT, as before."""
    if not X_HANDLE or st.get('x_buffer') == X_HANDLE:
        return bool(X_HANDLE)
    import tiktok
    if not tiktok.buffer_key() or time.time() < st.get('x_buffer_look', 0):
        return False
    st['x_buffer_look'] = time.time() + 900
    try:
        tiktok.known_channel(st, 'twitter', X_HANDLE)
    except Exception as e:
        log('x stays on ifttt:', type(e).__name__)
        return False
    st['x_buffer'] = X_HANDLE
    log('x now goes through buffer')
    return True


def x_follow(st):
    """Tells her under each X draft whether X published it. The answers come from tiktok.fates, in the same request as the TikTok cards."""
    import tiktok
    for mid, r in list(st['x'].items()):
        p = r.pop('fate', None) or {}
        if p.get('status') not in ('sent', 'error', 'unknown'):
            continue
        r['status'], label = {'sent': ('sent', '✅ On X'), 'error': ('failed', '⚠️ X did not take it'), 'unknown': ('uncertain', '⚠️ Check X: not confirmed')}[p['status']]
        log('x', mid, r['status'])
        owner = os.environ['TELEGRAM_CHAT_ID'].strip()
        if r['status'] == 'failed':
            bot_api('sendMessage', _tok=x_token(), chat_id=owner, reply_to_message_id=mid, text='X did not take this post: ' + str((p.get('error') or {}).get('message'))[:300])
        bot_api('editMessageReplyMarkup', _tok=x_token(), chat_id=owner, message_id=mid, reply_markup=tiktok.live(label, p.get('externalLink') if r['status'] == 'sent' else None, 'xdone'))


def x_status(st, mid, status, text=None):
    rec = st['x'].get(str(mid))
    if rec:
        rec['status'] = status
        if text:
            rec['text'] = text


def handle_x_click(q, st):
    """A tap under a draft for X. Only the owner's own taps count, and only Approve posts."""
    api = lambda m, **d: bot_api(m, _tok=x_token(), **d)
    owner = os.environ['TELEGRAM_CHAT_ID'].strip()
    m = q.get('message') or {}
    chat, mid, what = str((m.get('chat') or {}).get('id')), m.get('message_id'), q.get('data')
    if str((q.get('from') or {}).get('id')) != owner or chat != owner:
        api('answerCallbackQuery', callback_query_id=q['id']); return
    log('x button tap', str(what)[:10], mid)
    label = lambda t: json.dumps({'inline_keyboard': [[{'text': t, 'callback_data': 'xdone'}]]})
    if what == 'xok' and (X_HANDLE or ifttt_key()):
        text = (m.get('text') or m.get('caption') or '').strip()
        say = lambda t: api('answerCallbackQuery', callback_query_id=q['id'], show_alert='true', text=t)
        if (st['x'].get(str(mid)) or {}).get('status') in ('sending', 'sent', 'uncertain'):
            say('Already sent to X.'); return
        if text:
            text = x_tagged(text, st['x'].get(str(mid)) or {}, st)
        if not text or x_len(text) > X_LIMIT:
            say('Not posted: the text is empty or too long for X.'); return
        if FOOTAGE.search(text.split('\n')[0]):   # posts are text only for now, and a footage post needs its video
            say('Not posted: this post announces footage and video is not supported on X yet. Edit the headline first.'); return
        if x_by_buffer(st):      # IFTTT is never tried as well, so nothing goes out twice
            import tiktok
            free = tiktok.next_place(st['x'].values(), X_LIMIT_24H)
            if free:
                say(f'Not posted: {X_LIMIT_24H} posts went to X in the last 24 hours. The next place opens {free:%a} at {free:%I:%M %p} New York time.'); return
            rec = st['x'].setdefault(str(mid), {'t': time.time(), 'text': text})
            rec['status'], rec['posted'] = 'sending', time.time()
            try:
                res, info = tiktok.post_x(st, X_HANDLE, text)
            except Exception as e:
                res, info = 'uncertain', ''
                log('x post', type(e).__name__)
            log('x post', mid, res)
            if res == 'refused':   # the buttons stay, so she can try again
                rec['status'] = 'waiting'
                say(('Not posted to X: ' + info)[:190]); return
            if res == 'uncertain':
                rec['status'] = res
            else:
                rec['post'], rec['look'], rec['looks'] = info, time.time() + tiktok.LOOKS[0], 0
            api('editMessageReplyMarkup', chat_id=chat, message_id=mid, reply_markup=label('⏳ On its way to X' if res == 'sending' else '⚠️ Check X: not confirmed'))
            api('answerCallbackQuery', callback_query_id=q['id'], text='Sending to X…' if res == 'sending' else 'Check X before posting it again'); return
        x_status(st, mid, 'sending')
        res = post_to_x(text)
        x_status(st, mid, 'waiting' if res == 'refused' else res)
        if res == 'refused':   # the buttons stay, so she can try again
            say('Not posted: IFTTT refused it. Check the IFTTT_KEY secret.'); return
        api('editMessageReplyMarkup', chat_id=chat, message_id=mid,
            reply_markup=label('✅ Sent to X' if res == 'sent' else '⚠️ Check X: delivery not confirmed'))
        if res == 'sent':
            api('answerCallbackQuery', callback_query_id=q['id'], text='Sent to X ✅')
        else:
            say('IFTTT did not confirm. Check your X account before posting it again.')
    elif what == 'xok':
        x_status(st, mid, 'approved')
        api('editMessageReplyMarkup', chat_id=chat, message_id=mid, reply_markup=label('✅ Approved (not posted: X not connected)'))
        api('answerCallbackQuery', callback_query_id=q['id'], show_alert='true',
            text='Approved. Nothing was posted: X is not connected yet (waiting for IFTTT).')
    elif what == 'xno':
        x_status(st, mid, 'rejected')
        api('editMessageReplyMarkup', chat_id=chat, message_id=mid, reply_markup=label('❌ Rejected'))
        api('answerCallbackQuery', callback_query_id=q['id'], text='Rejected')
    elif what == 'xed':
        old = m.get('text') or m.get('caption') or ''
        code, j = api('sendMessage', chat_id=chat, text=f'✏️ Send the corrected post (max {X_LIMIT} characters). Current text:\n\n' + old,
                      reply_markup=json.dumps({'force_reply': True, 'input_field_placeholder': 'Corrected post'}))
        if st.get('x_edit'):   # an older edit is still open: remove its prompt
            api('deleteMessage', chat_id=chat, message_id=st['x_edit']['prompt'])
        st['x_edit'] = {'mid': mid, 'kind': 'text' if 'text' in m else 'caption', 'prompt': (j.get('result') or {}).get('message_id')}
        api('answerCallbackQuery', callback_query_id=q['id'], text='Send the corrected text')
    else:
        api('answerCallbackQuery', callback_query_id=q['id'])


def handle_x_reply(msg, st):
    """The owner's corrected text for the X draft being edited."""
    api = lambda m, **d: bot_api(m, _tok=x_token(), **d)
    owner = os.environ['TELEGRAM_CHAT_ID'].strip()
    raw = (msg.get('text') or '').strip()
    if str((msg.get('from') or {}).get('id')) != owner or str((msg.get('chat') or {}).get('id')) != owner or not raw or raw.startswith('/start'):
        return
    ed = st.get('x_edit')
    if not ed:
        api('sendMessage', chat_id=owner, text='To change a post, tap ✏️ Edit under it first, then send the new text.')
        return
    if x_len(raw) > X_LIMIT:
        api('sendMessage', chat_id=owner, text=f'Too long for X by {x_len(raw) - X_LIMIT} characters. Send a shorter version.')
        return
    raw = x_tagged(raw, st['x'].get(str(ed['mid'])) or {}, st)
    method, field = ('editMessageCaption', 'caption') if ed['kind'] == 'caption' else ('editMessageText', 'text')
    code, j = api(method, chat_id=owner, message_id=ed['mid'], reply_markup=X_KEYBOARD, **{field: raw})
    if not j.get('ok'):
        log('x edit failed', ed['mid'], str(j.get('description'))[:80])
        api('sendMessage', chat_id=owner, text='Edit failed: ' + str(j.get('description'))[:150])
        return
    for i in (ed.get('prompt'), msg.get('message_id')):
        if i:
            api('deleteMessage', chat_id=owner, message_id=i)
    x_status(st, ed['mid'], 'waiting', raw)
    st['x_edit'] = None
    log('x draft edited', ed['mid'])


async def x_listener(st, stop_at):
    """Long-polls the X bot for button taps, apart from NAYA's own listener. Restarts after any network error."""
    if not x_token():
        log('x bot: X_BOT_TOKEN is missing, no drafts for X'); return
    api = lambda m, **d: bot_api(m, _tok=x_token(), **d)
    ready = False
    while time.time() < stop_at:
        try:
            if not ready:
                code, me = await asyncio.to_thread(api, 'getMe')
                if code in (401, 404):
                    X_BOT['ok'] = False
                    log('x bot: Telegram refused X_BOT_TOKEN, no drafts for X'); return
                code, wh = await asyncio.to_thread(api, 'getWebhookInfo')
                if (wh.get('result') or {}).get('url'):   # another program receives this bot's taps: never take it over
                    X_BOT['buttons'] = False
                    log('x bot: a webhook is set elsewhere, drafts go out without buttons'); return
                ready = True
                log('x bot ready', (me.get('result') or {}).get('username'))
            code, j = await asyncio.to_thread(api, 'getUpdates', offset=st['tg_offset_x'], timeout=25,
                                              allowed_updates=json.dumps(['callback_query', 'message']))
            if code == 409:
                log('x bot: conflict (409), retrying in 30 s')
                await asyncio.sleep(30); continue
            if not j.get('ok'):
                await asyncio.sleep(5); continue
            for u in j.get('result', []):
                st['tg_offset_x'] = u['update_id'] + 1
                if u.get('callback_query'):
                    await asyncio.to_thread(handle_x_click, u['callback_query'], st)
                elif u.get('message'):
                    await asyncio.to_thread(handle_x_reply, u['message'], st)
        except Exception as e:
            log('x listener', type(e).__name__)
            await asyncio.sleep(5)


DAYS_AR = ['الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت', 'الأحد']
LIVE_WINDOW_S = 3600   # owner 2026-12-20: an official's later lines are added to the same post (fast AND one post); 2026-12-31: up to an hour after the last line


def speaker_id(sp):
    sp = re.sub(r'[^a-z ]', ' ', str(sp or '').lower()).split()
    return sp[-1] if sp else ''


PLACE = re.compile(r'^(?:ال)?(?:عراق|لبنان|سوريا|يمن|أردن|سعودية|كويت|بحرين|مغرب|جزائر|سودان|صين|يابان|هند|إيران|إسرائيل|فلسطين|غزة|قطر|مصر|تركيا|روسيا|أوكرانيا|فرنسا|بريطانيا|ألمانيا|كوبا|فنزويلا|ليبيا|تونس|عُمان|الإمارات|الولايات المتحدة|واشنطن)\s*:\s*(?=[^:]{2,40}:)')


def said_by(t):
    """A headline of the form «name: words» as (name, words); name is '' when it is not one. A country in front of the name is left out."""
    head = html.unescape(re.sub(r'<[^>]+>', '', t)).split('\n')[0].replace('🔴 عاجل | ', '').strip()
    head = PLACE.sub('', re.sub(r'^[^\w«"]+', '', head))
    who, colon, words = head.partition(':')
    return (who.strip(), words.strip()) if colon and len(who) <= 110 else ('', head)


def spoken(t):
    return ' '.join(re.findall(r'\w+', re.sub('[\u064B-\u0652]', '', said_by(t)[0])))


def live_post(st, sp, ar):
    """The post that already carries this person's words from the last hour, found by the sorter's name or by the Arabic name itself."""
    box = {k: v for k, v in st.setdefault('live', {}).items() if time.time() - v['t'] < LIVE_WINDOW_S}
    if sp in box:
        return box[sp]
    a = spoken(ar)
    for v in box.values():
        b = spoken(v['html'])
        if a and b:
            short, long_ = sorted((a, b), key=len)
            if short == long_ or long_.endswith(' ' + short) and not short.split()[-1].startswith('ال'):
                return v
    return None


def said_in(live, ar):
    """The post already has this sentence, in the same or nearly the same words."""
    words = lambda t: _stems(t.split(':', 1)[-1])
    new = words(ar.split('\n')[0].replace('🔴 عاجل | ', ''))
    return bool(new) and any(len(new & old) >= .75 * min(len(new), len(old)) for l in re.sub(r'<[^>]+>', '', live['html']).split(FOOT_MARK)[0].split('\n')
                             if len(old := words(l)) >= 3)


def same_talk(live, ar):
    """2026-12-28 (owner «وشو وجه الشبه»: a Trump line on Cuba was added under a post on Somalia): the same speaker is not
    enough. Any doubt or error means a post of its own.
    2026-12-31 (owner «ما بدي بوستات لتصريحات لنفس الشخص مين ما كان»): two statements («name: words») always share one post,
    whatever the subject or source; only a report about the person (a decision, a visit) is still asked about."""
    if _stems(spoken(live['html'])) & _stems(spoken(ar)):
        return True
    plain = lambda t: html.unescape(re.sub(r'<[^>]+>', '', t)).split(FOOT_MARK)[0].strip()
    sys_ = ('An Arabic news post may get one more line under it. Answer YES if the post and the new line are both words said or written by the same '
            'person or by the spokesperson of the same body, whatever the subject, or if the new line is about the same subject as the post. '
            'Answer NO if either one only reports about that person (a decision signed, a meeting, a visit, what an outlet says about them, '
            'reactions to them) and the subjects differ. If in doubt, NO. '
            'Reply with one word: YES or NO.')
    try:
        ans = claude(sys_, 'POST:\n' + plain(live['html'])[:900] + '\n\nNEW LINE: ' + plain(ar.split('\n')[0]).replace('🔴 عاجل | ', ''), 5, tag='repeat')
    except Exception as e:
        log('speech line check failed', type(e).__name__)
        return False
    return (ans or '').strip().upper().startswith('YES')


WAVE_PUBLIC_S = 3 * 3600   # owner 2026-12-31 «مكرر» on the second half of one tariff order: further points of a post already on the channel update that post
WAVE_S = 1800        # owner 2026-12-29 «جمع نفس المحتوى ببوست واحد»: reports of one wave join the draft while it waits for approval


def wave_draft(st, ar, c):
    """The waiting draft that already tells the same operation, attack wave or announcement as this new report, or None."""
    head = _stems(ar.split('\n')[0])
    best, score = None, 0
    for w in st.get('waves', []):
        public = str(w['mid']) in st.get('approved', {})
        if (time.time() - w['first'] > (WAVE_PUBLIC_S if public else 3600) or not public and time.time() - w['t'] > WAVE_S
                or w['lines'] >= 5 or c['importance'] > w['imp'] or str((st.get('editing') or {}).get('mid')) == str(w['mid'])):
            continue
        n = len(head & _stems(w['html']))
        if n > score and (n >= 3 or not public):
            best, score = w, n
    if not best or score < 2:
        return None
    plain = lambda t: html.unescape(re.sub(r'<[^>]+>', '', t)).split(FOOT_MARK)[0].replace('🔴 عاجل | ', '').strip()
    sys_ = ('Two Arabic news items came within an hour. One post should carry both when they belong to the SAME wave: the same side attacking the same country or area '
            'in one operation (other targets or towns of that operation included), several points of one statement, order or announcement (also when one report tells its other half), or several details of one incident. '
            'Answer NO when the attacking side or the attacked country differs, when it is another matter by the same person or state, a reaction by a third party, '
            'or only the same topic. If in doubt, NO. Reply with one word: YES or NO.')
    try:
        ans = claude(sys_, 'POST:\n' + plain(best['html'])[:900] + '\n\nNEW ITEM: ' + plain(ar)[:400], 5, tag='repeat')
    except Exception as e:
        log('wave check failed', type(e).__name__)
        return None
    return best if (ans or '').strip().upper().startswith('YES') else None


# owner 2026-12-30 «قطع الطرق ببيروت حطها بخبر واحد، المداهمات كمان جمعها بخبر واحد»: one post each, further places join it as lines.
# Decided by fixed words, no model call. Deadly or otherwise urgent ones (4 of 5 and up) keep a post of their own.
GROUP_S, GROUP_QUIET_S = 6 * 3600, 3 * 3600
ROADS = re.compile(r'(?:قطع|يقطع|تقطع|قطعوا|إغلاق|يغلق|إقفال|يقفل)\w*\s(?:\S+\s){0,3}?(?:ال|لل|ل)?(?:طريق|طرق|طرقات|طرقا|أوتوستراد|اوتوستراد|جسر)')
ROADS_AT = re.compile(r'لبنان|بيروت|الضاحية|الرينغ|السراي|خلدة|المطار|طرابلس|صيدا|صور|البقاع|زحلة|شتورا|جونية|حزب الله')
FOOTAGE_LEAD = re.compile(r'^\s*(?:(?:بال)?فيديو\s*[:|]\s*|(?:جانب|مشاهد|لقطات|صور) من\s+)')


def group_topic(ar, c):
    if c['importance'] >= 4:
        return None
    h = re.sub('[\u064B-\u0652]', '', re.sub(r'<[^>]+>', '', ar).split('\n')[0].replace('🔴 عاجل | ', ''))
    if ROADS.search(h) and (c.get('region') == 'lebanon' or ROADS_AT.search(h)) and not RAID.search(h) \
            and not re.search(r'وزير|رئيس|نائب|[تي]دين|مرفوض|تعليق|رحلات', h):   # statements and airport news are stories of their own
        return 'roads'
    if RAID.search(h) and c.get('region') in (None, '', 'israel_palestine') and re.search(r'إسرائيلي|الاحتلال', h):
        return 'raids'
    return None


def group_join(st, topic, ar):
    """'joined' (a line on the waiting draft), 'quiet' (its post went out lately: nothing new is sent), or None (start a new post)."""
    w = st.setdefault('groups', {}).get(topic)
    if not w or time.time() - w['first'] > GROUP_S:
        return None
    head = FOOTAGE_LEAD.sub('', ar.split('\n')[0].replace('🔴 عاجل | ', ''))
    if str(w['mid']) not in st.get('approved', {}) and not w.get('closed') and str((st.get('editing') or {}).get('mid')) != str(w['mid']):
        if append_line(st, w, head, True):
            return 'joined'
    # people hurt is always news, even when the grouped post is already out
    return 'quiet' if time.time() - w['first'] < GROUP_QUIET_S and not RAID_SERIOUS.search(head) else None


def with_line(live, ar, wave=False):
    """The post's text with one more line, or None when it is full or already has it."""
    head = ar.split('\n')[0].replace('🔴 عاجل | ', '').strip()
    line = head
    if wave and ':' in head[:60]:   # the name in front goes only when the post already opens with the same side
        first = re.sub(r'<[^>]+>', '', live['html']).split('\n')[0]
        same = ':' in first and _stems(head.split(':', 1)[0]) & _stems(first.split(':', 1)[0])
        line = head.split(':', 1)[1].strip() if same else head
    elif not wave and _stems(spoken(ar)) & _stems(re.sub(r'<[^>]+>', '', live['html']).split('\n')[0]):   # the post opens with the same person; any other name stays
        line = said_by(ar)[1]
    if line != head and ':' in head[:60] and not re.match(r'(?!نتنياهو)[«"]?(?:س?[نأ]\w{2,}نا?\b|سن\w+|سأ\w+|(?:لن|لم|قد) [نأ]\w+|نحن|(?:ليس )?لدينا|ن[ؤرطدحعقت]\w{2,})', line):      # 2027-01-01: «إيران تخطط لهجمات…» stood as a fact under Hegseth's post. A claim keeps its speaker, by the last name where there is one
        who = head.split(':', 1)[0].strip()
        last = who.split()[-1]
        line = (who if last.startswith('ال') or last.endswith(('ي', 'ية')) else last) + ': ' + line
    if not line or line in live['html'] or live['lines'] >= 8:
        return None
    esc = lambda t: html.escape(t, quote=False)
    k = live['html'].find('\n\n' + FOOT_MARK)
    base, sig = (live['html'][:k], live['html'][k:]) if k >= 0 else (live['html'], '\n\n' + SIGN)
    sep = '\n' if live['lines'] else '\n\n'
    mark = '🔹' if '🔹' in base else '📌'      # owner 2027-01-01 «خلي ال 🔹 هول 📌», for new posts; a post that began with 🔹 keeps one sign
    new = base + sep + mark + ' ' + esc(line) + sig
    return new if len(new) <= 1000 else None


def keys_for(st, mid):
    return ADD_KEYS if str(mid) in st.get('merge', {}) else KEYBOARD


def same_draft(st, mid, *more):
    """Every record that points to one draft (it may be a speaker's post, a wave and a group at once)."""
    recs = list(more) + st.get('waves', []) + list(st.get('live', {}).values()) + list(st.get('groups', {}).values())
    return list({id(x): x for x in recs if str(x['mid']) == str(mid)}.values())


def add_to_public(st, live, ar, wave=False):
    """More words from someone whose post is already on the channel: a draft with the whole post and the new line. Her Approve on it
    corrects the post on the channel instead of publishing a second one; until then the channel stays as it is."""
    old, ch = str(live['mid']), st.get('chan_ids', {}).get(str(live['mid']))
    new = with_line(live, ar, wave)
    if not new or not ch or str((st.get('editing') or {}).get('mid')) == old:
        return False
    chat = str(live.get('chat') or os.environ['TELEGRAM_CHAT_ID'].strip())
    code, j = bot_api('editMessageReplyMarkup', chat_id=chat, message_id=old, reply_markup=MORE_KEYS)
    m = j.get('result') if isinstance(j.get('result'), dict) else {}
    if not m:
        log('addition not possible', old, str(j.get('description'))[:80]); return False
    same = dict(chat_id=chat, parse_mode='HTML', reply_markup=ADD_KEYS, reply_parameters=json.dumps({'message_id': int(old), 'allow_sending_without_reply': True}))
    if 'text' in m:
        code, j = bot_api('sendMessage', text=new, disable_web_page_preview='true', **same)
    else:
        code, j = bot_api('copyMessage', from_chat_id=chat, message_id=old, caption=new, **same)
    mid = (j.get('result') or {}).get('message_id')
    if not mid:
        log('addition not sent', old, str(j.get('description'))[:80])
        sure_api('editMessageReplyMarkup', chat_id=chat, message_id=old, reply_markup=PUBLISHED_KEYS)
        return False
    st.setdefault('merge', {})[str(mid)] = {'ch': ch, 'old': old, 'prev': {**live}, 't': time.time()}
    n = live['lines'] + 1
    for rec in same_draft(st, old, live):
        rec.update(mid=mid, html=new, lines=n, t=time.time())
    return True


def append_line(st, live, ar, wave=False):
    """Add one new statement as a ▪️ line to the speaker's existing draft (never to an approved post)."""
    new = with_line(live, ar, wave)
    if not new:
        return False
    chat = str(live.get('chat') or os.environ['TELEGRAM_CHAT_ID'].strip())
    if str(live['mid']) in st.get('approved', {}):   # already public: nothing is added without the owner's approval
        return False
    mk = keys_for(st, live['mid'])
    code, j = bot_api('editMessageText', chat_id=chat, message_id=live['mid'], text=new, parse_mode='HTML', reply_markup=mk,
                      disable_web_page_preview='true')
    method = 'editMessageText'
    if not j.get('ok') and 'no text' in str(j.get('description', '')).lower():
        method = 'editMessageCaption'
        j = redraw_card(chat, live['mid'], new, mk)      # on a card the new line is drawn on the card; too many lines: the slim header and the whole text
        if not j:
            (CARDS.get(str(live['mid'])) or {}).update(bare=False)
            code, j = bot_api(method, chat_id=chat, message_id=live['mid'], caption=new, parse_mode='HTML', reply_markup=mk)
    if not j.get('ok'):
        log('speech line not added', str(j.get('description'))[:80]); return False
    n = live['lines'] + 1
    for rec in [live] + st.get('waves', []) + list(st.get('live', {}).values()) + list(st.get('groups', {}).values()):   # the same draft may be on both lists
        if rec['mid'] == live['mid']:
            rec['html'], rec['lines'], rec['t'] = new, n, time.time()
    return True


GROUP_STATEMENTS = False    # 2026-12-20: replaced by LIVE speech posts (first line posted at once, later lines added to the same post)
GROUP_HOLD_S = 180          # wait up to 3 min for more lines from the same speaker
PENDING = {}                # speaker -> {'first': ts, 'items': [...], 'imp': max importance, 'key': event key}
PENDING_IDS = set()


async def post_essay(st, labels, md):
    """One analysis post an hour at most, ARTICLES_PER_DAY a day: the best rated of those waiting, the chosen outlets first."""
    wait = st['essays'] = [e for e in st.get('essays', []) if time.time() - e['t'] < (ANALYSIS_AGE_MIN if e['src'] in ANALYSIS_SOURCES else 4 * 60) * 60]
    arts = [t for t in st.setdefault('articles', []) if t > time.time() - 86400]
    if md != 'ON' or not wait or budget_level() or len(arts) >= ARTICLES_PER_DAY or (arts and time.time() - max(arts) <= ARTICLE_GAP_S):
        return
    x = None
    # 2026-12-30: an outlet that already had an article today goes behind the others, and every second article is an Arabic one when there is one
    used = [o for t, o in st.get('article_srcs', []) if t > time.time() - 86400]
    turn = not st.get('article_ar')
    # owner 2027-01-01 «رأي ورأي معاكس»: An-Nahar once a day at most; after an article from one camp, the other camp goes first
    wait_now = [e for e in wait if not (e['src'] == 'Annahar' and 'Annahar' in used)]
    last = next((ARTICLE_CAMP[o] for t, o in sorted(st.get('article_srcs', []), reverse=True) if o in ARTICLE_CAMP), '')
    answers = lambda e: 0 if not turn or not last or e['src'] not in ARTICLE_CAMP else 1 if ARTICLE_CAMP[e['src']] != last else -1
    arabic = lambda e: bool(re.search('[ء-ي]', e['title'])) and e['src'] not in RELAYS
    for e in sorted(wait_now, key=lambda e: (turn and arabic(e) and answers(e) >= 0, answers(e), e['score'] - used.count(e['src']), e['src'] in ANALYSIS_SOURCES, e['t']), reverse=True)[:3]:
        wait.remove(e)
        if ARABIYA_ONLY.search(e['title'] + ' ' + (e.get('text') or '')):   # owner 2026-12-28: no Al Arabiya or Al Hadath exclusives, relayed ones included
            log('article skipped: rests on Al Arabiya or Al Hadath', e['src'], e['title'][:60]); continue
        if await asyncio.to_thread(with_full_text, e):
            x = e
            break
        log('article skipped: only a summary is readable', e['src'], e['title'][:60])
    if not x:
        return
    art = await asyncio.to_thread(write_article, x, labels.get(x['src'], x['src']))
    mid = await asyncio.to_thread(send_card, art, x) if art else None
    if mid:
        st['articles'] = arts + [time.time()]
        st['article_srcs'] = [r for r in st.get('article_srcs', []) if r[0] > time.time() - 86400] + [[time.time(), x['src']]]
        st['article_ar'] = arabic(x)
        log('ARTICLE', x['src'], len(re.sub(r'<[^>]+>', '', art).split()), 'words |', re.sub(r'<[^>]+>', '', art).split('\n')[-1][:50], '|', x['title'][:70])
    else:
        log('article held', x['src'], x['title'][:70])


# owner 2026-12-29 «بلاها الإقتحامات إلا ازا مهمة جدا»: routine West Bank raids are skipped before any model call.
# Dead, wounded, shooting or a large operation still goes to the classifier.
RAID = re.compile(r'اقتحم|[تي]قتحم|اقتحام|[تي]?داهم|مداهم')
RAID_BY = re.compile(r'الاحتلال|العدو الإسرائيلي|إسرائيلي|الجيش الإسرائيلي')
RAID_SERIOUS = re.compile(r'شهيد|شهداء|شهيدين|استشه|قتيل|قتلى|مقتل|قتل|إصاب|اصاب|أصيب|مصاب|جريح|جرحى|جراح|رصاص|إطلاق نار|النار|قصف|غارة|مسي[\u0651]?رة|اغتيال|اشتباك|تفجير|هدم|نسف|'
                          r'عملية (?:عسكرية|واسعة|أمنية)|حملة|واسع|الأقصى|البراق|مسجد|كنيسة|مستشفى|مستوطن|عشرات|\b\d{2,}\b|غزة|لبنان|سوريا|القنيطرة|درعا|حظر|وفاة|الأمم المتحدة|أونروا|نزوح|تهجير|إخلاء')
WB_AREAS = ['جنين', 'نابلس', 'طولكرم', 'قلقيلية', 'طوباس', 'سلفيت', 'رام الله', 'البيرة', 'القدس', 'أريحا', 'بيت لحم', 'الخليل']
RAID_KEY = re.compile(r'\b(?:raids?|storms?|stormed|storming|incursion)\b')
RAID_KEY_AT = re.compile(r'west bank|jenin|nablus|tulkarm|qalqil|tubas|salfit|ramallah|jericho|bethlehem|hebron|jerusalem')
RAID_KEY_SERIOUS = re.compile(r'kill|dead|death|wound|injur|shot|shoot|fire|clash|aqsa|settler|demoli|operation|hospital|mosque')


# owner 2026-12-29 (screenshot, 5:33 PM): settler attacks without dead, wounded or serious damage are treated like routine raids
SETTLERS = re.compile(r'مستوطن(?:ون|ين|و)|[Ss]ettlers?')
SETTLER_ACT = re.compile(r'[تي]?هاجم|هجوم|عتد|عتداء|اقتحم|[تي]قتحم|اقتحام|[تي]?رشق|attack|storm|raid|assault')
SETTLER_SERIOUS = re.compile(RAID_SERIOUS.pattern.replace('مستوطن|', '') + r'|حرق|إحراق|يحرق|أضرم|إضرام|حريق|دهس|طعن|kill|dead|death|wound|injur|shot|shoot|fire|burn|torch|mosque|aqsa')


def routine_settlers(t):
    return bool(SETTLERS.search(t) and SETTLER_ACT.search(t)) and not SETTLER_SERIOUS.search(t.replace('الضفة الغربية', ''))


def routine_raid(x, c=None):
    if routine_settlers(x['title']) and (not c or c['importance'] < 4):
        return True
    if c:
        k = (c.get('key') or '').lower()
        if c['importance'] < 4 and RAID_KEY.search(k) and RAID_KEY_AT.search(k) and not RAID_KEY_SERIOUS.search(k):
            return not RAID_SERIOUS.search(x['title'])
    t = x['title']
    return bool(RAID.search(t) and RAID_BY.search(t) and not RAID_SERIOUS.search(t.replace('الضفة الغربية', ''))
                and ('الضفة' in t or any(a in t for a in WB_AREAS)))


# owner 2026-12-29 «فتحوا شارع شو بدي فيه»: streets reopening, traffic and similar local service items are skipped too
ROAD = re.compile(r'(?:إعادة فتح|اعادة فتح|[أا]?عاد\w* فتح|[تي]?عيدان? فتح|فتح|فتحوا|فتحها|تعود إلى حركة السير|حركة السير|زحمة سير|ازدحام مروري)')
ROAD_WHAT = re.compile(r'\b(?:ال|لل|ب)?(?:شارع|شوارع|طريق|طرق|طرقات|أوتوستراد|اوتوستراد|جسر|السير)\b')
ROAD_BIG = re.compile(r'معبر|مضيق|حدود|مطار|ميناء|ممر|إنساني|مساعدات|قتيل|قتلى|مقتل|شهيد|إصاب|جرحى|قصف|غارة|إطلاق نار|اشتباك|انفجار|دولي|هرمز|تحقيق|فتح النار')


def local_roads(x):
    t = x['title']
    return bool(ROAD.search(t) and ROAD_WHAT.search(t) and not ROAD_BIG.search(t))


async def flush_groups(st, labels, md, client, force=False):
    sent = 0
    for sp in list(PENDING):
        g = PENDING[sp]
        if not force and time.time() - g['first'] < GROUP_HOLD_S and len(g['items']) < 6:
            continue
        del PENDING[sp]
        items = sorted(g['items'], key=lambda i: i['date'])
        for i in items:
            st['seen'][i['h']] = time.time(); PENDING_IDS.discard(i['h'])
        if len(items) == 1:
            x = items[0]; label = labels.get(x['src'], '')
            ar = write(x)
            if not ar or validate(x, ar, label):
                log('hold', x['src'], 'single statement'); continue
            ok, note = check(x, ar)
        else:
            ar, x = write_group(items)
            if not ar or validate(x, ar, ''):
                log('hold group', sp, len(items)); continue
            ok, note = check(x, ar)
        if not ok:
            log('hold group', sp, note[:100]); continue
        ar, why = ownlines.settle(ar, g['imp'] >= 4)
        if why:
            log('hold group', sp, why); continue
        text = to_html(ar, g['imp'], 'politics')
        tt = tokens(items[0]['title'])
        rec = {'t': time.time(), 'key': g['key'], 'tok': sorted(tt), 'src': items[0]['src'], 'link': items[0]['link'], 'text': text}
        if md == 'ON':
            withm = next((i for i in items if i.get('msg') is not None and (getattr(i['msg'], 'photo', None) is not None or getattr(i['msg'], 'video', None) is not None)), items[0])
            mid = await send_with_media(client, withm, text)
            if mid in ('refused', 'uncertain', 'no_video'):
                log('group not sent', sp, mid); continue
            rec['message_id'] = mid
        st['published'].append(rec)
        st.setdefault('mix', []).append([time.time(), 'statements', items[0]['src']])
        log_published(items[0], rec)
        sent += 1
        log('SENT group' if md == 'ON' else 'DRAFT group', sp, len(items), '|', ar.split('\n')[0][:80])
    return sent


AHED_TEXT = {}       # Al-Ahed article pages already opened in this job
FIRST_SEEN = {}      # item hash -> first time this desk saw it (latency measurement)
KEY_SOURCES = {}     # event key -> {outlet: last seen time}; used to corroborate headline-only items


def corroborated(key, outlet):
    now = time.time()
    seen = {o: t for o, t in KEY_SOURCES.get(key, {}).items() if now - t < 3600}
    return any(o != outlet for o in seen)


def log_published(x, rec):
    """Public record of what was posted: original link, source publication time, access level (headline-only or summary)."""
    try:
        logp = json.load(open('state/published_log.json', encoding='utf-8'))
    except Exception:
        logp = []
    logp.append({'by': 'rules' if x.get('direct') else WRITER_MODEL, 'posted': dt.datetime.now(NY).strftime('%Y-%m-%d %H:%M:%S'), 'source': x.get('outlet') or x['src'],
                 'source_published_utc': x['date'].strftime('%Y-%m-%d %H:%M:%S'),
                 'detect_latency_s': round(x.get('detected', time.time()) - x['date'].timestamp()),
                 'publish_latency_s': round(time.time() - x['date'].timestamp()), 'access': x.get('access', 'telegram' if x.get('msg') is not None or str(x.get('link', '')).startswith('https://t.me/') else 'summary'),
                 'link': x.get('link', ''), 'headline': re.sub('<[^>]+>', '', rec['text']).split('\n')[0]})
    save_json('state/published_log.json', logp[-300:])


# ---------- one story, many sources (owner 2026-12-29): the original publisher first, @Zeteobot only as a supplement ----------
RELAYS = ('Zeteobot',)      # gathers other outlets' posts: useful to discover stories, never preferred over the publisher itself
DELIVERED = []              # items of the last 2 h: {t, src, stems, nums, link, imp, story}
STATS_FILE = 'state/source_stats.json'
SOURCE_STATS = {}           # source -> {day: counters}; the last 7 days
CASUALTY = re.compile(r'شهيد|شهداء|استشه|قتيل|قتلي|مقتل|جريح|جرحي|اصاب|مصاب|حصيله')
ORDINAL = re.compile(r'(?:الاولي|الثانيه|الثالثه|الرابعه|الخامسه|الاول|الثاني|الثالث|الرابع)')


def story_marks(x):
    t = re.sub(r'^[^\w]*(?:عاجل[^\w]*)+', '', x['title'])
    st_ = _stems(t)
    plain = re.sub('[\u064b-\u0652\u0640]', '', t).translate(str.maketrans('أإآىة', 'ااايه'))
    return {w for w in st_ if not w.isdigit()}, set(re.findall(r'\d+', t)) | set(ORDINAL.findall(plain)) | {'casualties' for _ in CASUALTY.findall(plain)}


def same_copy(a, b):
    """The same news in the words of two outlets, decided without AI. Strict: other numbers or another «first/second operation» is other news."""
    (wa, na), (wb, nb) = a, b
    n = len(wa & wb)
    return n >= 5 and na == nb and n / min(len(wa), len(wb)) >= 0.8 and n / max(len(wa), len(wb)) >= 0.6


def source_day(src):
    d = SOURCE_STATS.setdefault(src, {}).setdefault(dt.datetime.now(NY).strftime('%Y-%m-%d'), {})
    for k in ('items', 'first', 'late_copies', 'late_min', 'posted'):
        d.setdefault(k, 0)
    d.setdefault('delays_s', [])
    return d


# silent YouTube test (owner 2026-12-30): when each headline reached NAYA, kept in Lily's free Cloudflare storage, only to compare speeds.
# It changes nothing in what is chosen or sent, and any failure is ignored. Off when the secrets or the test storage do not exist.
HEARD = []
HEARD_AT = [time.time()]
HEARD_NS = [None]


def save_heard(rows):
    try:
        acc, tok = os.environ.get('CLOUDFLARE_ACCOUNT_ID', '').strip(), os.environ.get('CLOUDFLARE_API_TOKEN', '').strip()
        if not tok:
            return
        h = {'Authorization': 'Bearer ' + tok}
        if not acc:      # the one account the key can open
            acc = os.environ['CLOUDFLARE_ACCOUNT_ID'] = requests.get('https://api.cloudflare.com/client/v4/accounts', headers=h, timeout=15).json()['result'][0]['id']
        url = f'https://api.cloudflare.com/client/v4/accounts/{acc}/storage/kv/namespaces'
        if HEARD_NS[0] is None:
            r = requests.get(url, params={'per_page': 100}, headers=h, timeout=15)
            HEARD_NS[0] = next((n['id'] for n in r.json().get('result') or [] if n['title'] == 'naya-youtube'), '')
        if HEARD_NS[0]:
            requests.put(f'{url}/{HEARD_NS[0]}/values/h:{int(time.time())}', params={'expiration_ttl': 29 * 86400}, headers=h, timeout=15,
                         data=json.dumps(rows, ensure_ascii=False).encode())
    except Exception:
        pass


def note_heard(fresh):
    for x in fresh:
        if not x.get('heard'):
            x['heard'] = True
            HEARD.append([round(x['detected']), round(x['date'].timestamp()), x.get('outlet') or x['src'], x.get('kind') or 'telegram', x['title'][:200]])
    if HEARD and time.time() - HEARD_AT[0] >= 600:      # one write in 10 minutes, far below the free limit
        HEARD_AT[0] = time.time()
        rows, HEARD[:] = HEARD[:], []
        threading.Thread(target=save_heard, args=(rows,), daemon=True).start()


def drop_copies(fresh, st):
    """Counts every source, and drops copies of a story another outlet already brought. A copy is only dropped when the first one was
    posted or rated unimportant; when the first one failed, the copy gets its chance. Returns (items to sort, {original h: [copies]})."""
    now = time.time()
    DELIVERED[:] = [e for e in DELIVERED if e['t'] > now - 2 * 3600]
    posted = {p.get('link') for p in st['published'][-200:]}
    kept, copies = [], {}
    for x in sorted(fresh, key=lambda x: x['src'] in RELAYS):   # publishers first, so a relay in the same batch is the copy
        marks = story_marks(x)
        src = x.get('outlet') or x['src']
        same = [e for e in DELIVERED if e['src'] != src and same_copy(marks, e['marks'])]
        if not x.get('counted'):
            x['counted'] = True
            d = source_day(src)
            d['items'] += 1
            d['delays_s'] = (d['delays_s'] + [max(0, round(x['detected'] - x['date'].timestamp()))])[-100:]
            if same:
                d['late_copies'] += 1
                d['late_min'] = round(d['late_min'] + max(0, x['detected'] - min(e['t'] for e in same)) / 60, 1)
            else:
                d['first'] += 1
        live = next((e for e in same if e['h'] in {y['h'] for y in kept}), None)
        if live:
            log('copy of', live['src'], 'skipped before AI:', x['src'], '|', x['title'][:70])
            copies.setdefault(live['h'], []).append(x)
            st['seen'][x['h']] = now; continue
        if any(e['link'] in posted or e.get('imp', 9) < 3 for e in same):
            log('copy of an earlier report skipped before AI:', x['src'], '|', x['title'][:70])
            st['seen'][x['h']] = now; continue
        if not any(e['h'] == x['h'] for e in DELIVERED):
            DELIVERED.append({'t': x['detected'], 'src': src, 'marks': marks, 'link': x.get('link'), 'h': x['h']})
        kept.append(x)
    order = {x['h']: i for i, x in enumerate(fresh)}
    return sorted(kept, key=lambda x: order[x['h']]), copies


def save_source_stats():
    """state/source_stats.json: per source and day, how many items, how many it brought first, late copies, delay after publication, posts."""
    cut = (dt.datetime.now(NY) - dt.timedelta(days=7)).strftime('%Y-%m-%d')
    for src in list(SOURCE_STATS):
        SOURCE_STATS[src] = {d: v for d, v in SOURCE_STATS[src].items() if d >= cut}
        for v in SOURCE_STATS[src].values():
            if v['delays_s']:
                v['median_delay_s'] = sorted(v['delays_s'])[len(v['delays_s']) // 2]
                v['average_delay_s'] = round(sum(v['delays_s']) / len(v['delays_s']))
        if not SOURCE_STATS[src]:
            del SOURCE_STATS[src]
    save_json(STATS_FILE, SOURCE_STATS)


# owner 2026-12-29 «هل هذا مهم» (a report on an organ-donation group in New Jersey): US health, school, court and state matters are skipped
US_LOCAL = re.compile(r'\b(?:organ (?:procurement|transplant|donation)|transplants?|nursing homes?|hospitals?|patients?|medicaid|medicare|health ?care|school (?:board|district)s?|'
                      r'school|teachers?|college|university|campus|police chief|sheriff|county|mayor|city council|zoning|housing|landlords?|jury|lawsuit)\b', re.I)
US_BIG = re.compile(r'\b(?:trump|white house|supreme court|president|senate|shutdown|killed|dead|shooting|attack|war|israel\w*|gaza|palestin\w*|iran\w*|leban\w*|'
                    r'muslims?|immigra\w*|ICE|tariffs?|outbreak|pandemic|emergency|protest\w*|federal|congress\w*|nationwide|cdc|fda|measles|listeria)\b', re.I)   # last six: 2026-12-30, she approved such posts
US_OUTLETS = ('NPR', 'CBS News', 'NBC News', 'ABC News', 'NYT', 'The Hill', 'Politico', 'Washington Post', 'Axios', 'Politico Congress')


# owner 2026-12-30 «الأخبار الداخلية الأمريكية المهم كمان»: national US news has places of its own, so stories on US wars and diplomacy do not use them up
US_HOME = re.compile(r'\b(?:congress\w*|senate|senators?|house (?:speaker|republicans|democrats|votes?|passes|panel)|speaker johnson|supreme court|federal (?:judge|court|appeals|agents?|workers|employees|government)|'
                     r'appeals court|judge (?:rules|blocks|orders)|unconstitutional|constitution\w*|indict\w*|impeach\w*|shutdown|fbi|justice department|doj|attorney general|homeland security|'
                     r'immigra\w*|deport\w*|ice (?:agents?|raids?|arrests?|detention)|national guard|executive order|midterms?|primary|governor|presidential race|2028|republicans|democrats|gop|'
                     r'mass shooting|shooting|faa|fda|cdc|wildfires?|hurricane|nor.?easter|tornado\w*|power grid|coal plants?|obamacare|social security|abortion|cabinet)\b'
                     r'|الكونغرس|مجلس الشيوخ الأمريكي|مجلس النواب الأمريكي|المحكمة العليا الأمريكية|قاض\w* (?:أمريكي|فيدرالي|اتحادي)|وزارة العدل الأمريكية|مكتب التحقيقات الفيدرالي|الحرس الوطني|الجمهوريين|الديمقراطيين|'
                     r'الهجرة والجمارك|ترحيل المهاجرين|الإغلاق الحكومي|انتخابات التجديد', re.I)
US_HOME_CAP = 3
# owner 2026-12-30 «مافي تعقبات وتحركات»: aircraft, ship and troop movements get places of their own when their region or source is full
MOVEMENT_CAP = 4
MOVER = re.compile(r'aircraft|\bjets?\b|\bplanes?\b|bombers?\b|\bb-(?:1|2|52)\w?\b|\b(?:kc|rc|mq|rq|ep|ea|p|f|c)-\d+\w*|\ba400m|airlift|refuel|tankers?\b|awacs|drones?\b|warships?|carrier|destroyer|frigate|submarine|vessels?\b|fleet|convoy|troops|battalion|brigade|airspace|'
                   r'طائر|مقاتل(?:ة|ات)\b|قاذف|مسي[\u0651]?ر|تزو[\u0651]?د بالوقود|ناقل(?:ة|ات)\b|حامل(?:ة|ات) (?:ال)?طائرات|سفين|سفن|مدم[\u0651]?ر|فرقاط|غواص|أسطول|بارج|قوات|جنود|لواء|المجال الجوي|أصول عسكرية', re.I)
MOVES = re.compile(r'deploy|redeploy|head(?:s|ed|ing) (?:to|toward|for)|en route|patrol|circling|orbit|tracked|tracking|spotted|flying|flew|sortie|arriv|depart|return(?:s|ed|ing) (?:to|from)|transit|reposition|buildup|build-up|surveillance|reconnaissance|flight ?radar|closed? (?:its |the )?airspace|airspace clos|'
                   r'انتشار|نشر (?:قوات|طائرات|سفن|جنود)|تنشر|إعادة تموضع|تتجه|يتجه|متجه|في طريق|دوريات|دورية|تحل[\u0651]?ق|تحليق|رصد|تتب[\u0651]?ع|تعق[\u0651]?ب|وصول|وصلت|غادر|عودة|عبرت|عبور|استطلاع|تعزيزات|تحركات|إغلاق المجال|فلايت ?رادار', re.I)
MOVES_ONLY = {'MenchOsint'}   # a one-sided account that also tracks flights: only its tracking news is used


def movement(x):
    t = x['title'] + ' ' + (x.get('text') or '')[:300]
    return bool(MOVER.search(t) and MOVES.search(t))


def us_home(x, c):
    t = x['title']
    return c.get('region') == 'usa' and bool(US_HOME.search(t)) and not (HOT_WORDS.search(t) or CUBA.search(t))


# owner 2027-01-01 «الله لا يردهم» on «التوأمان الإسرائيليان … يقضيان ليلتهما الأولى تحت وابل الصواريخ»: a soft feature is not news, whichever side it is on
SOFT = re.compile(r'توأم|ليلته(?:م|ما|ا)? الأولى|قصة (?:حب|إنسانية|مؤثرة)|حفل زفاف|عروس(?:ان|ين)|أصغر (?:طفل|متطوع)|\b(?:newborn|twins?|wedding|heartwarming|love story)\b|תאומים|חתונה', re.I)
HARMED = re.compile(r'مقتل|قتل|استشهاد|شهيد|شهداء|إصابة|جرح|خطف|kill|dead|died|wound|injur|נהרג|הרוג|פצוע', re.I)


def soft_feature(x):
    return bool(SOFT.search(x['title'])) and not HARMED.search(x['title'])


def us_local(x, c=None):
    t = x['title'] + ' ' + (c or {}).get('key', '')
    return (x['src'] in US_OUTLETS or bool(c and c.get('region') == 'usa' and c['importance'] < 4)) and bool(US_LOCAL.search(t)) and not US_BIG.search(t)


# owner 2026-12-30 «كتير تكرر، يعني ممكن مش برأس السنة بس المحتوى»: two posts in 16 minutes, each a judge refusing to stop a Trump plan.
# Different cases, the same news to a reader: one ruling of a lower US court in three hours, unless it is rated 5 or comes from the Supreme Court
RULING = re.compile(r"\bjudges?\b|\bappeals? court|\bfederal court|\bdistrict court|\bcourt (?:rules?|blocks?|rejects?|denies|allows?|orders?|upholds?|halts?)|قاضٍ|قاضي|قاضية|محكمة|القضاء (?:ال[أا]مريكي|الفي?درالي)", re.I)
RULING_US = re.compile(r'أمريكي|أميركي|في?درالي|اتحادي|واشنطن|ترامب|الولايات المتحدة')
RULING_TOP = re.compile(r'supreme court|\bscotus\b|المحكمة العليا', re.I)
RULING_GAP_S = 3 * 3600


def another_ruling(x, c, st, chosen=()):
    if c.get('region') != 'usa' or c['importance'] >= 5 or not RULING.search(x['title']) or RULING_TOP.search(x['title']):
        return False
    heads = (re.sub(r'<[^>]+>', '', p['text']).split('\n')[0] for p in st['published'][-200:] if p.get('text') and p['t'] > time.time() - RULING_GAP_S)
    return any(RULING.search(t) and RULING_US.search(t) and not RULING_TOP.search(t) for t in heads) \
        or any(o[1].get('region') == 'usa' and RULING.search(o[0]['title']) and not RULING_TOP.search(o[0]['title']) for o in chosen)


# ---------- fresh news first (owner 2026-12-29) ----------
# «Prioritize news under 20 minutes old, retain important stories up to 30 minutes, and allow exceptional major developments and
# exclusive reports up to 60 minutes if NAYA has not already covered them. Reject old news before making any paid AI calls.»
FRESH_MIN, IMPORTANT_MIN = 20, 30
MAJOR = re.compile(
    r'\b(?:killed|kills?|dead|deaths?|assassinat\w*|air ?strikes?|strikes?|struck|attack\w*|invasion|invades?|missiles?|drones?|bomb\w*|explosion|blast|ceasefire|truce|'
    r'war|coup|resign\w*|sworn in|elected|earthquake|crash\w*|hijack\w*|hostages?|evacuat\w*|sanctions?|nuclear|emergency|tanker|shot down|'
    r'muert[oe]s?|ataques?|bombarde\w*|misil\w*|tregua|alto el fuego|dimite|terremoto|guerra)\b'
    r'|مقتل|قتيل|قتلى|شهيد|شهداء|استشهاد|اغتيال|غارة|غارات|قصف|هجوم|صاروخ|صواريخ|مسيّرة|مسيرة|مسيّرات|انفجار|تفجير|هدنة|وقف إطلاق النار|انقلاب|استقال|زلزال|تحطم|إسقاط|'
    r'أسرى|رهائن|إخلاء|عقوبات|طوارئ|ناقلة|نووي|حرب'
    r'|נהרג|הרוגים|תקיפה|תקף|מתקפ|טיל|טילים|כטב|פיצוץ|חיסול|חוסל|הפסקת אש|מלחמה|התפטר|חטופים|פיגוע'
    r'|убит|погиб|удар|атак|ракет|беспилотник|дрон|взрыв|перемири|войн|отставк|землетрясен|теракт|санкци'
    r'|کشته|حمله|موشک|پهپاد|انفجار|آتش.?بس|ترور|استعفا|زلزله|جنگ|تحریم', re.I)
EXCLUSIVE = re.compile(r'\b(?:exclusive|scoop|exclusiv[ao]|EXCL)\b|حصري|خاص[ :]|בלעדי|эксклюзив|اختصاصی', re.I)


def age_min(x):
    return (dt.datetime.now(dt.timezone.utc) - x['date']).total_seconds() / 60


def stale_unsorted(x):
    """Before any AI call: past 30 minutes only what reads like a major development or an exclusive is still sorted."""
    return x['src'] not in ANALYSIS_SOURCES and age_min(x) > IMPORTANT_MIN and not (MAJOR.search(x['title']) or EXCLUSIVE.search(x['title']))


def stale_sorted(x, c):
    """Once rated: 20 to 30 minutes needs 4 of 5, 30 to 60 needs 5 of 5, or 4 for an exclusive."""
    a = age_min(x)
    if x['src'] in ANALYSIS_SOURCES or a <= FRESH_MIN:
        return False
    need = 4 if a <= IMPORTANT_MIN or EXCLUSIVE.search(x['title']) else 5
    return c['importance'] < need


# owner 2026-12-30 «تصريحات المسؤولين للميادين لا تنقلها كلها انقل اهم تصريح فقط»: an interview comes as many one-line posts
TALK = re.compile(r'^(.{4,110}?)(?:،|,)?\s+(?:في (?:مقابلة|حديث|حوار|تصريح)\S* )?(?:مع |إلى |لـ?\s?)(?:قناة |شبكة )?[«"“]?\s?(?:ال|ل)?ميادين[»"”]?\s*[:،]')
TALK_WAIT_S = 180         # its lines wait this long, then only the most important one goes on
TALK_QUIET_S = 3 * 3600   # and later lines of the same person pass only if they are urgent and outrank it
TALKS = {}


def talk_key(x):
    m = TALK.match(re.sub('[\u064B-\u0652]', '', x['title']).strip())
    if not m or re.search(r'مصادر|مصدر|مراسل|موفد', m.group(1)):
        return ''
    return ' '.join(re.findall(r'\w+', m.group(1))[-6:])


def best_line(items):
    if len(items) == 1:
        return items[0]
    try:
        ans = claude('These are lines from one interview. Reply with only the number of the line with the most newsworthy statement: a decision, a new fact, '
                     'a denial, a threat or a clear new position comes before general opinions.', '\n'.join(f"{i}. {x['title'][:300]}" for i, x in enumerate(items, 1)), 5, tag='repeat')
        n = int(re.search(r'\d+', ans or '').group())
        return items[n - 1] if 1 <= n <= len(items) else items[0]
    except Exception as e:
        log('interview pick failed', type(e).__name__)
        return items[0]


def one_per_talk(fresh, st):
    """Hold the lines of an Al Mayadeen interview for three minutes, then let only the most important one through."""
    now, out = time.time(), []
    done = st['talks'] = {k: v for k, v in st.get('talks', {}).items() if now - v['t'] < TALK_QUIET_S}
    for x in fresh:
        k = talk_key(x)
        if not k or k in done or MAJOR.search(x['title']):
            x['talk'] = k if k in done else ''
            out.append(x); continue
        TALKS.setdefault(k, {'first': now, 'items': []})['items'].append(x)
        PENDING_IDS.add(x['h'])
    for k in [k for k, g in TALKS.items() if now - g['first'] >= TALK_WAIT_S]:
        items = TALKS.pop(k)['items']
        best = best_line(items)
        for x in items:
            PENDING_IDS.discard(x['h'])
            if x is not best:
                st['seen'][x['h']] = now
                log('interview: a more important line was chosen |', x['title'][:80])
        done[k] = {'t': now, 'h': best['h'], 'imp': 0}
        best['talk'] = k
        out.append(best)
    return out


def told_copy(x, posts):
    """Before any AI call: an Arabic item in nearly the same words as something posted in the last 24 hours, night posts included."""
    if not own_arabic(x):
        return False
    m = story_marks(x)
    return len(m[0]) >= 5 and any(same_copy(m, o) for o in posts)


def posted_marks(st):
    return [story_marks({'title': re.sub(r'<[^>]+>', '', p['text']).split('\n')[0].replace('🔴 عاجل | ', '')})
            for p in st.get('published', []) + st.get('channel_posts', []) if p.get('text') and p['t'] > time.time() - 86400]


# ---------- one loop ----------
async def process(raw_items, st, labels, md, client):
    now = dt.datetime.now(dt.timezone.utc)
    fresh = []
    for x in raw_items:
        k = h(x['link'] or (x['src'] + x['title']))
        age = (now - x['date']).total_seconds() / 60
        if k in st['seen'] or k in PENDING_IDS or age > age_limit(x) or age < -60:
            continue
        if x['src'] in ARTICLE_PATHS and (not re.search(ARTICLE_PATHS[x['src']], x['link'] or '') or not re.search(r'[^\W\d]{2}', x['title'])):   # «30/12» is a cover page
            st['seen'][k] = time.time(); continue
        x['h'] = k
        if barred_outlet(x['title'], x.get('text'), x.get('link')):
            log('skipped: Al Arabiya / Al Hadath report', x['src'], '|', x['title'][:70])
            st['seen'][k] = time.time(); continue
        if routine_raid(x) or local_roads(x) or us_local(x) or soft_feature(x):
            log('skipped: routine raid, local roads, US local matter or soft feature', x['src'], '|', x['title'][:70])
            st['seen'][k] = time.time(); continue
        if SKIP_SECTIONS.search(x.get('link') or ''):   # owner 2026-12-26 «cheaper»: sport/lifestyle/etc. sections never reach the AI
            st['seen'][k] = time.time()
            continue
        x.setdefault('detected', FIRST_SEEN.setdefault(k, time.time()))
        if stale_unsorted(x):
            log('too old, before AI:', x['src'], f'{age_min(x):.0f} min |', x['title'][:70])
            st['seen'][k] = time.time(); continue
        fresh.append(x)
    note_heard(fresh)
    alerts = mark_alerts(fresh, st)
    told = posted_marks(st) if fresh else []
    for x in [x for x in fresh if not x.get('alert') and told_copy(x, told)]:
        log('already posted, before AI:', x['src'], '|', x['title'][:70])
        st['seen'][x['h']] = time.time(); fresh.remove(x)
    fresh = one_per_talk(fresh, st)
    fresh.sort(key=lambda x: x['date'], reverse=True)
    # owner 2026-12-26 «same quality, cheaper»: the same story from another outlet minutes later is not sent to the AI again
    cut = time.time() - 2 * 3600
    CLASSIFIED[:] = [(t, tt) for t, tt in CLASSIFIED if t > cut]
    kept = []
    for x in fresh:
        if x.get('alert'):
            continue
        tt = tokens(x['title'])
        if len(tt) >= 4 and any(jaccard(tt, o) >= 0.7 for _, o in CLASSIFIED):
            st['seen'][x['h']] = time.time()
            continue
        kept.append(x)
    fresh, copies = drop_copies(kept, st)   # copies in other words, from other outlets: no AI call for them
    fresh.sort(key=lambda x: x['src'] in ARTICLE_ONLY)   # news is sorted first, articles can wait a round
    fresh = (alerts + fresh)[:25]
    # owner 2026-12-27 «full flow, cut cost elsewhere»: a small handful of new items waits up to 15 s so they are sorted
    # together in one call instead of one call each; priority sources are never held back
    if fresh and not alerts and len(fresh) < 4 and not any(x['src'] in PRIORITY_SOURCES for x in fresh) \
            and max(time.time() - x['detected'] for x in fresh) < BATCH_WAIT_S:
        return 0
    if not fresh:
        return 0
    log(f'collected {len(raw_items)} | fresh & unseen {len(fresh)}')
    recent = [p for p in st['published'] if p['t'] > time.time() - RECENT_H * 3600]
    keys = [p['key'] for p in recent if p.get('key')]
    titles = [set(p['tok']) for p in recent]
    published_keys, published_titles = set(keys), list(titles)
    spare = {}   # chosen item -> other reports of the same story in this batch, used if the first one cannot be published
    for x in [x for x in fresh if x['src'] == 'AlAhed' and not x.get('text')][:3]:   # its page lists bare titles; the sorter saw no text, and the first two articles were not queued (2027-01-01)
        if x['h'] not in AHED_TEXT:
            AHED_TEXT[x['h']] = page_article(x['link'])
        x['full'] = AHED_TEXT[x['h']]
        x['text'] = x['full'][:900]
    try:
        heads = [f"{p.get('key','')} | {re.sub('<[^>]+>', '', p['text']).split(chr(10))[0][:140]}" for p in recent][-60:]
        cls = classify(fresh, keys, heads)
    except Exception as e:
        log('classify failed:', type(e).__name__, str(e)[:80])
        return 0   # items stay unseen: retried next loop
    CLASSIFIED.extend((time.time(), tokens(x['title'])) for x in fresh)   # only once sorted, or a failed call would drop them
    for x in fresh:
        x['sorted'] = True
    for i, x in enumerate(fresh):
        if x.get('alert'):      # an alert is urgent by rule, also when the sorter calls it a repeat and leaves it out
            c = cls.setdefault(i, {'key': '', 'category': 'military'})
            c.update(key=f"alert {x['alert']} {int(time.time() // 600)}", importance=max(4, c.get('importance') or 0), speaker='', update=False, claim=False, article=0,
                     region={'israel': 'israel_palestine', 'jordan': 'israel_palestine'}.get(x['alert'], 'iran' if x['alert'].startswith('iran') else 'gulf'))
    log(f'classified {len(cls)}/{len(fresh)} | importance: ' + ','.join(str(int(c["importance"])) for c in cls.values()))
    for i, x in enumerate(fresh):   # items the classifier left out were rated 1: never sent to it again
        if i not in cls:
            st['seen'][x['h']] = time.time()
    for i, c in cls.items():
        for e in DELIVERED:
            if e['h'] == fresh[i]['h']:
                e['imp'] = c['importance']
    for i, c in cls.items():   # remember which outlets reported which event (for corroboration)
        if c['key']:
            KEY_SOURCES.setdefault(c['key'], {})[fresh[i].get('outlet') or fresh[i]['src']] = time.time()
            st['events'].setdefault(c['key'], time.time())
    ranked = sorted([(fresh[i], c) for i, c in cls.items()], key=lambda p: (not focus(*p), -p[1]['importance'], tier(p[1].get('region')), p[1].get('region') not in HOT_REGIONS, p[0]['src'] in RELAYS, p[0]['src'] not in PRIORITY_SOURCES))
    # 1) choose what to write (dedupe in order of importance)
    chosen = []
    lvl = budget_level()
    pace = over_pace()
    for x, c in ranked:
        tt = tokens(x['title'])
        if routine_raid(x, c) or us_local(x, c):
            log('skipped: routine raid or US local matter', x['src'], c['key'][:50])
            st['seen'][x['h']] = time.time(); continue
        if another_ruling(x, c, st, chosen):
            log('skipped: another US court ruling within three hours', x['src'], c['key'][:50])
            st['seen'][x['h']] = time.time(); continue
        tk = st.get('talks', {}).get(x.get('talk') or '')
        if tk and tk['h'] == x['h']:
            tk['imp'] = c['importance']
        elif tk and c['importance'] < max(4, tk['imp'] + 1):
            log('interview: one statement is enough', x['src'], '|', x['title'][:80])
            st['seen'][x['h']] = time.time(); continue
        if lvl >= 1 and c['importance'] < 4:          # near the daily budget: urgent news only
            continue
        if pace and c['importance'] < 3 and x['src'] not in PRIORITY_SOURCES and c.get('region') not in HOT_REGIONS:
            continue
        if re.search(r'writers|opinion|/views?/|columnists?|/analysis/', x.get('link') or '', re.I):
            x['is_opinion'] = True
        if (c.get('article', 0) >= 4 or (c.get('article', 0) >= 3 and c.get('region') in TOP_REGIONS)) and not c.get('hostile') \
                and len(x.get('text') or '') >= (0 if x['src'] == 'AlAhed' else 30 if x['src'] in ANALYSIS_SOURCES else 100):
            st['seen'][x['h']] = time.time()
            st.setdefault('essays', []).append({**{k: x[k] for k in ('src', 'title', 'text', 'full', 'author', 'link', 'h') if x.get(k)}, 'score': c['article'], 't': x['date'].timestamp()})     # the best one is written once an hour, not the first to arrive
            continue
        if x['src'] in ARTICLE_ONLY or x['src'] in ANALYSIS_SOURCES and (dt.datetime.now(dt.timezone.utc) - x['date']).total_seconds() > MAX_AGE_MIN * 60:
            st['seen'][x['h']] = time.time(); continue
        if x.get('is_opinion') or c.get('article', 0) >= 3:   # owner 2026-12-27 «متى هالخبر»: opinion pieces are never mined for «news» (old facts inside them)
            continue
        if x['src'] == 'SafaPs' and c['importance'] < 3:      # owner 2026-12-26: from Safa only the important Gaza/West Bank news
            continue
        if in_gaza(x['title']):
            c['region'] = 'israel_palestine'
        fill = quiet_fill(x, c, st, len(chosen))
        if not fill and too_minor(x, c):
            continue
        if c.get('region') in LOW_REGIONS and c['importance'] < LOW_REGIONS[c['region']] and x['src'] not in PRIORITY_SOURCES:
            continue
        if shift() == 'zeteo' and (c['importance'] < (2 if x['src'] in PRIORITY_SOURCES else 3)
                                   or (c.get('category') not in ('politics', 'military', 'humanitarian') and c['importance'] < 4)):
            continue   # owner 2026-12-27: @Zeteobot (midnight-11 AM) posts the efficient political news only, nothing extra
        if not fill and c['importance'] < 3 or (not fill and c['importance'] < 3 and (c.get('category') == 'other' or x.get('access') == 'headline')):   # owner 2026-12-18: no filler, no minor headline-only items   # owner 2026-12-18: no filler
            st['seen'][x['h']] = time.time(); continue
        if md == 'CARDS' and c['importance'] < MIN_IMPORTANCE:      # it could not become a card, so no AI is spent on writing it
            st['seen'][x['h']] = time.time(); continue
        if stale_sorted(x, c):
            log('too old for its importance', int(c['importance']), x['src'], f'{age_min(x):.0f} min |', x['title'][:70])
            st['seen'][x['h']] = time.time(); continue
        hot = focus(x, c) and c['importance'] >= 4   # 2027-01-01, 5:52 PM: one key held every new fact of the strikes; the headline comparison (told_already) decides instead
        if not hot and c['key'] and not c.get('update') and time.time() - st['events'].get(c['key'], time.time()) > 2 * 3600:   # owner 2026-12-20: no story hours late, whatever its importance (keys carry the stage; real new facts come as updates)   # major news is never blocked as old (owner 2026-12-17: veto case)
            log('old event (first reported over 2 h ago)', x['src'], c['key'][:50])
            st['seen'][x['h']] = time.time(); continue
        if c.get('hostile'):   # owner 2026-12-17: no Islamophobic or anti-Iran / anti-resistance propaganda
            log('skipped: hostile wording', x['src'], c['key'][:40])
            st['seen'][x['h']] = time.time(); continue
        lv = st.get('live', {}).get(speaker_id(c.get('speaker')))
        is_live = bool(c.get('speaker') and lv and time.time() - lv['t'] < LIVE_WINDOW_S)   # more lines from an official already posted
        # owner 2026-12-17: variety. Below 5/5, at most REGION_CAP posts per region and SOURCE_CAP per source in the last hour.
        recent = [r for r in st.setdefault('mix', []) if r[0] > time.time() - 3600]
        in_mix = lambda b: sum(1 for r in recent if r[1] == b) + sum(1 for y, d, *_ in chosen if d['bucket'] == b)
        c['bucket'] = 'cuba' if CUBA.search(x['title']) and c.get('region') in ('americas', 'usa', 'global') else c.get('region', 'global')
        if c['importance'] >= 3 and us_home(x, c):
            c['bucket'] = 'usa_home'
        full = in_mix(c['bucket']) >= (US_HOME_CAP if c['bucket'] == 'usa_home' else REGION_CAPS.get(c['bucket'], REGION_CAP))
        if c['importance'] < 4 and not is_live:
            full = full or in_mix(c['bucket']) >= ROUTINE_CAPS.get(c['bucket'], REGION_CAP)
            if c.get('category') == 'technology':   # one technology story an hour, for variety
                c['bucket'] = 'technology'
                full = in_mix('technology') >= 1
        if full and c.get('category') == 'economy' and in_mix('economy') < ECON_CAP:
            c['bucket'], full = 'economy', False   # economy news has places of its own when its region is full
        if full and c['importance'] >= 3 and c['bucket'] == 'usa' and HOT_WORDS.search(x['title']) and in_mix('usa_hot') < 4:
            c['bucket'], full = 'usa_hot', False   # owner 2026-12-29: a US story about Israel, Lebanon or Palestine never waits behind US news
        moves = c['importance'] >= 3 and movement(x)
        if x['src'] in MOVES_ONLY and not moves and not (focus(x, c) and c['importance'] >= 4):
            log('skipped: only tracking news from this account', x['src'], '|', x['title'][:70])
            st['seen'][x['h']] = time.time(); continue
        if c['importance'] < 4 and not is_live and CUBA.search(x['title']):
            hour = [p for p in st['published'] if p['t'] > time.time() - 3600 and re.search('كوبا|هافانا', p.get('text') or '')]
            full = full or len(hour) + sum(1 for y, *_ in chosen if CUBA.search(y['title'])) >= CUBA_CAP
        src_full = x['src'] not in PRIORITY_SOURCES and sum(1 for r in recent if r[2] == x['src']) + sum(1 for y, d, *_ in chosen if y['src'] == x['src']) >= SOURCE_CAPS.get(x['src'], SOURCE_CAP)
        if (full or src_full) and moves and in_mix('movement') < MOVEMENT_CAP:
            c['bucket'], full, src_full = 'movement', False, False
        if focus(x, c) or x.get('alert'):
            full = src_full = False
        slow = c['importance'] >= 3 and not c.get('hostile') and trickle(st, len(chosen))
        if full and slow and not is_live:
            log('limits open, few drafts in ten minutes', x['src'], '|', x['title'][:70])
            full = False
        if not is_live and c['importance'] < 5 and full:
            log('variety: region full this hour', c.get('region'), x['src'], '|', x['title'][:70])
            st['seen'][x['h']] = time.time(); continue
        if not slow and not is_live and c['importance'] < 5 and src_full:
            log('variety: source full this hour', x['src'], '|', x['title'][:70])
            st['seen'][x['h']] = time.time(); continue
        if x.get('alert'):
            pass   # a new wave, not a repeat of the last one
        elif GROUP_STATEMENTS and c.get('speaker') and c['speaker'] in PENDING:
            pass   # same official still talking: goes into the pending group below
        elif is_live and not any(jaccard(tt, t) >= 0.7 for t in titles):
            pass   # same official, new line: added to the existing post (repeats are dropped in append_line)
        elif c.get('update') and c['importance'] >= 3 and x['src'] != 'Zeteobot' and c['key'] not in [k for k, *_ in [(y.get('upd_key'),) for y, d, *_ in chosen]] \
                and sum(1 for p in st['published'] if p.get('key') == c['key'] and p['t'] > time.time() - 6 * 3600) < (10 if focus(x, c) else 3) \
                and not any(jaccard(tt, t) >= 0.6 for t in titles):
            # owner 2026-12-20: hot developing story, important new facts get their own post (max 2 updates in 6 h since 2026-12-30)
            prev = [p for p in st['published'] if p.get('key') == c['key']]
            x['upd_key'] = c['key']
            x['update_of'] = re.sub(r'<[^>]+>', '', prev[-1]['text']).split('\n')[0][:160] if prev else ''
            log('update allowed', x['src'], c['key'][:50])
        elif (c['key'] and c['key'] in keys and not (hot and c['key'] not in [d['key'] for y, d, *_ in chosen])) or any(jaccard(tt, t) >= 0.5 for t in titles):
            log('duplicate', x['src'], int(c['importance']), c['key'][:50])
            if c['key'] not in published_keys and not any(jaccard(tt, t) >= 0.5 for t in published_titles) \
                    and x.get('access') != 'headline' and x['src'] not in CORROBORATE:
                first = next((y for y, d, t in chosen if (c['key'] and d['key'] == c['key']) or jaccard(tt, t) >= 0.5), None)
                if first and len(spare.setdefault(first['h'], [])) < 2:
                    spare[first['h']].append((x, c, tt))
            st['seen'][x['h']] = time.time(); continue
        if (x.get('access') == 'headline' or x['src'] in CORROBORATE) and not corroborated(c['key'], x.get('outlet') or x['src']):
            log('uncorroborated headline-only', x['src'], c['key'][:40])
            st['seen'][x['h']] = time.time(); continue
        if c.get('claim') and not corroborated(c['key'], x.get('outlet') or x['src']):   # owner 2026-12-28: only once a second outlet reports it
            log('unsourced accusation, waiting for a second outlet', x['src'], '|', x['title'][:70])
            st['seen'][x['h']] = time.time(); continue
        if GROUP_STATEMENTS and c.get('speaker'):   # statement by an official: collect lines for one combined post
            g = PENDING.setdefault(c['speaker'], {'first': time.time(), 'items': [], 'imp': 0, 'key': c['key']})
            g['items'].append(x); g['imp'] = max(g['imp'], c['importance']); PENDING_IDS.add(x['h'])
            continue
        if len(chosen) >= MAX_PER_LOOP:
            continue   # not marked seen: considered next loop
        st['seen'][x['h']] = time.time()
        keys.append(c['key']); titles.append(tt)
        chosen.append((x, c, tt))
        for y in copies.get(x['h'], [])[:2]:   # used only if the first report cannot be published
            spare.setdefault(x['h'], []).append((y, dict(c), tokens(y['title'])))

    # owner 2026-12-27 «بدون تكرار هاد اهم شي»: @Zeteobot may put the same story on the channel at the same moment,
    # so the channel is re-read right before its items are written
    if any(x['src'] == 'Zeteobot' for x, c, tt in chosen):
        try:
            await asyncio.wait_for(read_channel(client, st), 20)
        except Exception as e:
            log('channel re-read failed', type(e).__name__)
    # 2) write + check all chosen items at the same time (owner 2026-12-13: speed)
    def compose(x, c):
        label = labels.get(x['src'], '')
        # owner 2026-12-27 trial: routine 🌐 posts are written by Haiku (about 1/20 of the price); 🔴 urgent posts keep Sonnet
        wm = WRITER_MODEL if c['importance'] >= 4 else ROUTINE_WRITER   # owner 2026-12-27 «بدون التضحية بنوعية الخبر»: urgent posts keep Sonnet
        try:
            new = x.get('alert') or first_confirmation(x['title'], st)
            if not new and c['importance'] < 4 and same_event(c, st) and not (x.get('upd_key') and focus(x, c)):   # the next check still drops what was told
                return None, 'duplicate event, nothing urgent new'
            if not new and told_already(x, st, c):
                return None, 'duplicate, seen before writing'
            x['region'] = c.get('region')
            x['category'] = c.get('category')
            x['earlier'] = earlier_posts(st, c.get('key')) if HURT.search(x['title'] + ' ' + (x.get('text') or '')) else []
            ar = write(x, model=wm)
            if not ar:
                return None, 'writer declined'
            head = {'title': re.sub(r'<[^>]+>', '', ar).split('\n')[0]}
            if c['importance'] < 4 and routine_raid(head):   # the source worded it in a way the first filter missed
                return None, 'routine raid'
            verdict, old = ('NEW', None) if new else story_verdict(ar, st, x['src'])   # owner 2026-12-26: updates too — an «update» that repeats the post is a duplicate
            if verdict == 'SAME':
                return None, 'duplicate of a post in the last 3 h'
            if verdict == 'DATED' and old:
                # the day goes into the source text, so the writer uses it and the checker accepts it
                day = DAYS_AR[dt.datetime.fromtimestamp(old['t'], NY).weekday()]
                told = re.sub(r'<[^>]+>', '', old['text']).split('\n')[0].replace('🔴 عاجل | ', '')[:160]
                x['day'] = day
                x['text'] = (x.get('text') or '') + f'\n[BACKGROUND WE ALREADY PUBLISHED ON {day}: {told}]'
                ar = write(x, f'the incident was already published on {day}. Lead the headline with what is NEW and say in the headline or the body that '
                              f'the incident goes back to {day} (e.g. «غارة {day}»). If nothing is new, answer hold.', model=wm)
                if not ar:
                    return None, 'old news without a development'
            if not new and said_before(ar, st, c.get('speaker')):
                return None, 'duplicate of an earlier statement by the same person'
            bad = validate(x, ar, label)
            if bad:
                return None, 'validate: ' + str(bad)[:120]
            if x.get('direct'):   # the source's own words: there is no translation to check
                return ar, 'PASS (source text)'
            ok, note = check(x, ar)
            if not ok and note.startswith('FAIL'):
                ar2 = write(x, note[7:], model=wm)
                if ar2 and not validate(x, ar2, label):
                    ok2, note2 = check(x, ar2)
                    if ok2:
                        return ar2, note2 + ' (after rewrite)'
            return (ar, note) if ok else (None, note)
        except Exception as e:
            return None, 'error ' + type(e).__name__
    def compose_any(x, c, tt):
        """2026-12-28 (owner: a lot of news never came): when the first report of a story is declined or fails the check,
        the next report of it in the same batch is written instead of losing the story."""
        ar, note = compose(x, c)
        for x2, c2, tt2 in spare.get(x['h'], []):
            if ar or str(note).startswith('duplicate'):
                break
            log('hold', x['src'], str(note)[:120], '| trying', x2['src'])
            x, c, tt = x2, c2, tt2
            ar, note = compose(x, c)
        if not ar:
            same_story_video(x.get('msg'), note)
        return x, c, tt, ar, note
    jobs = [asyncio.create_task(asyncio.to_thread(compose_any, x, c, tt)) for x, c, tt in chosen]

    # 3) send in order of importance, each as soon as it is ready (an urgent post does not wait for the routine ones)
    sent = 0
    for job in jobs:
        x, c, tt, ar, note = await job
        if not ar:
            log('hold', x['src'], str(note)[:120], '|', x['title'][:70])
            if c['key'] in keys: keys.remove(c['key'])
            continue
        said, (ar, why) = ar, ownlines.settle(ar, c['importance'] >= 4)
        if ar != said:
            log("source's own line removed", x['src'], '|', said.split('\n')[0][:140])
        if why:
            log('dropped:', why, '|', x['src'], '|', ar.split('\n')[0][:80])
            st['dropped'] = st.get('dropped', [])[-299:] + [{'t': time.time(), 'why': why, 'src': x['src'], 'link': x['link'], 'text': ar[:300]}]
            if c['key'] in keys: keys.remove(c['key'])
            continue
        # owner 2026-12-27 «مكرررر»: the final text (after any rewrite) is checked again, also against posts sent
        # moments ago in this same round
        sp = speaker_id(c.get('speaker'))
        new = x.get('alert') or first_confirmation(x['title'], st)
        live = None if new else live_post(st, sp, ar)
        joins = bool(live and md == 'ON' and await asyncio.to_thread(same_talk, live, ar))
        if joins and said_in(live, ar):
            log('hold', x['src'], 'the post already has these words', '|', ar.split('\n')[0][:70])
            continue
        if not joins and not new and await asyncio.to_thread(same_story, ar, st, x['src'], words_only=True):
            log('hold', x['src'], 'repeat found in the final text')
            continue
        if joins:
            # an approved post is already public: the new words wait for her Approve on a draft of the whole post
            if await asyncio.to_thread(append_line, st, live, line_source(ar, x)) or (
                    str(live['mid']) in st.get('approved', {}) and await asyncio.to_thread(add_to_public, st, live, line_source(ar, x))):
                log('speech line added', sp, live['mid'], '|', ar.split('\n')[0][:70])
                st['published'].append({'t': time.time(), 'key': c['key'], 'tok': sorted(tt), 'src': x['src'], 'link': x['link'], 'text': ar, 'sp': sp})
                sent += 1
                continue
        topic = group_topic(ar, c) if md == 'ON' and not new else None
        how = await asyncio.to_thread(group_join, st, topic, ar) if topic else None
        if how:
            log('one post for', topic, how, '|', ar.split('\n')[0][:80])
            if how == 'joined':
                st['published'].append({'t': time.time(), 'key': c['key'], 'tok': sorted(tt), 'src': x['src'], 'link': x['link'], 'text': ar, 'sp': sp})
                sent += 1
            continue
        msg = x.get('msg')
        own_video = getattr(msg, 'video', None) is not None or FOOTAGE.search(ar.split('\n')[0])
        if md == 'ON' and not own_video and not new:
            wave = await asyncio.to_thread(wave_draft, st, ar, c)
            if wave and (await asyncio.to_thread(append_line, st, wave, line_source(ar, x), True) or (
                    str(wave['mid']) in st.get('approved', {}) and await asyncio.to_thread(add_to_public, st, wave, line_source(ar, x), True))):
                log('joined one post', wave['mid'], '|', ar.split('\n')[0][:80])
                st['published'].append({'t': time.time(), 'key': c['key'], 'tok': sorted(tt), 'src': x['src'], 'link': x['link'], 'text': ar, 'sp': sp})
                sent += 1
                continue
        text = with_source(to_html(ar, c['importance'], c.get('category', 'other'), x.get('tags')), x)   # owner 2026-12-18: red only for truly urgent items, statements included
        try:      # owner 2027-01-01 «الأخبار غير متقنة», «Quality is more important»: a teaser or a bare headline is dropped, urgent news never
            import tiktok
            why = tiktok.empty(html.unescape(re.sub(r'<[^>]+>', '', text))) if c['importance'] < 4 else ''
        except Exception as e:
            why = log('headline check failed:', type(e).__name__)
        if why:
            log('dropped:', why, '|', x['src'], '|', ar.split('\n')[0][:80])
            st['dropped'] = st.get('dropped', [])[-299:] + [{'t': time.time(), 'why': why, 'src': x['src'], 'link': x['link'], 'text': ar[:300]}]      # the list she can ask for
            continue
        rec = {'t': time.time(), 'key': c['key'], 'tok': sorted(tt), 'src': x['src'], 'link': x['link'], 'text': text, 'sp': sp}
        if md == 'ON':
            mid = await send_with_media(client, x, text)
            if mid == 'refused':   # bot token or chat id wrong: keep the item for later and stop sending this loop
                st['seen'].pop(x['h'], None)
                log('sending stopped: Telegram refused the bot token or chat id')
                break
            if mid == 'uncertain':
                log('delivery uncertain', x['src']); continue
            if mid == 'no_video':
                continue
            rec['message_id'] = mid
            if x.get('alert'):
                st.setdefault('alerts', {})[x['alert']] = time.time()
            if c['importance'] >= X_MIN_IMPORTANCE:
                queue_x(x, text, st, sp)
            try:      # owner 2026-12-31 «شو خص نايا»: the TikTok card goes out with the draft and does not wait for Approve here; no AI
                import tiktok
                tiktok.offer(st, mid, text, sp, FOOTAGE, c['key'], c['importance'], log)
            except Exception as e:
                log('tiktok offer failed:', type(e).__name__)
            x.pop('sent_media', None)
            if isinstance(mid, int):
                st['waves'] = [w for w in st.get('waves', []) if time.time() - w['first'] < WAVE_PUBLIC_S][-120:] + [
                    {'mid': mid, 'chat': post_chat(), 't': time.time(), 'first': time.time(), 'html': text, 'lines': 0, 'imp': c['importance'], 'video': bool(x.get('had_video'))}]
            if topic and isinstance(mid, int):
                st.setdefault('groups', {})[topic] = {'mid': mid, 'chat': post_chat(), 't': time.time(), 'first': time.time(), 'html': text, 'lines': 0}
            if sp and isinstance(mid, int):
                st['live'][sp] = {'mid': mid, 'chat': post_chat(), 't': time.time(), 'html': text, 'lines': 0}
        elif md == 'CARDS':      # after midnight: nothing goes to NAYA's chat or to the X bot
            try:
                import tiktok
                tiktok.offer(st, 'n' + x['h'][:12], text, sp, FOOTAGE, c['key'], c['importance'], log)
            except Exception as e:
                log('tiktok offer failed:', type(e).__name__)
        else:
            drafts = []
            try:
                drafts = json.load(open(DRAFTS, encoding='utf-8'))
            except Exception:
                pass
            drafts = ([{'time': dt.datetime.now(NY).strftime('%Y-%m-%d %H:%M'), 'source': x['src'], 'link': x['link'],
                        'importance': c['importance'], 'check': note, 'alert': text}] + drafts)[:60]
            save_json(DRAFTS, drafts)
        st['published'].append(rec)
        st.setdefault('mix', []).append([time.time(), c['bucket'], x['src']])
        st['mix'] = [r for r in st['mix'] if r[0] > time.time() - 7200]
        log_published(x, rec)
        source_day(x.get('outlet') or x['src'])['posted'] += 1
        sent += 1
        log(('SENT' if md == 'ON' else 'CARD' if md == 'CARDS' else 'DRAFT'), x['src'], '|', ar.split('\n')[0][:90])
    return sent


def only_new(items, sent, put):
    """2026-12-29 (owner: website news came a median of 19 minutes late): every check handed over all 50 stories of every feed again.
    The queue filled up, the desk took about one list per round, and new stories waited 9 minutes in the middle, up to 30.
    Now only stories not handed over before, and young enough to be used, go into the queue."""
    now = time.time()
    for k in [k for k, t in sent.items() if t < now - 26 * 3600]:
        del sent[k]
    new = []
    for i in items:
        k = i['link'] or i['src'] + i['title']
        if k in sent or (now - i['date'].timestamp()) / 60 > age_limit(i):
            continue
        sent[k] = now
        new.append(i)
    if new:
        put(new)


def drain(q, wait=0.05, most=400):
    """Everything waiting in the queue. A short wait, because the next list needs a moment to come through the pipe."""
    out = []
    for _ in range(most):
        try:
            out += q.get(timeout=wait)
        except queue.Empty:
            break
    return out


def web_process(rss, q):
    """Runs in its own process: reads the websites every few seconds and hands new items to the desk."""
    sent = {}   # story -> when it was handed over
    while True:
        try:
            if mode() != 'OFF' and (in_window() or cards_only()):
                read_rss(rss, emit=lambda items: only_new(items, sent, q.put))
        except Exception as e:
            print('website read failed', type(e).__name__, flush=True)
        time.sleep(3)


WEB_HOLD = {}   # website items and pushed Telegram posts handed over but not sorted yet


def keep_web(web, st):
    """2026-12-28: a feed that has not changed answers «304» and does not send its items again, so an item set aside for the
    next round (small batch, full batch, failed call) was lost — Investing.com and MarketWatch most often. It is kept here
    until it has been sorted or is too old."""
    now = dt.datetime.now(dt.timezone.utc)
    key = lambda i: h(i['link'] or (i['src'] + i['title']))
    WEB_HOLD.update({key(i): i for i in web if key(i) not in WEB_HOLD})
    for k in [k for k, i in WEB_HOLD.items() if k in st['seen'] or i.get('sorted') or (now - i['date']).total_seconds() / 60 > age_limit(i)]:
        del WEB_HOLD[k]
    return list(WEB_HOLD.values())


def waiting():
    """A small batch is waiting to be sorted: the next round starts sooner."""
    return any(time.time() - i['detected'] < BATCH_WAIT_S + 5 for i in WEB_HOLD.values() if i.get('detected') and not i.get('sorted'))


async def catch_up(st):
    """When night work is switched on after midnight: the stories already written as cards only also go to NAYA's chat and the X bot, once. No AI."""
    now = dt.datetime.now(NY)
    if not night(now) or st.get('night_caught') == now.strftime('%Y-%m-%d'):
        return
    st['night_caught'] = now.strftime('%Y-%m-%d')
    start = max(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp(), time.time() - 3 * 3600)
    for rec in [p for p in st['published'] if p['t'] >= start and not p.get('message_id') and str(p.get('text')).startswith('<b>')]:
        if FOOTAGE.search(re.sub(r'<[^>]+>', '', rec['text'].split('\n')[0])):
            continue      # its video is no longer at hand
        x = {'src': rec['src'], 'link': rec['link']}
        mid = await asyncio.to_thread(send_card, rec['text'], x)
        log('caught up', mid, '|', rec['text'].split('\n')[0][:80])
        if not isinstance(mid, int):
            continue
        rec['message_id'] = mid
        plain = html.unescape(re.sub(r'<[^>]+>', '', rec['text']))
        for c in [*st.get('tiktok', {}).values(), *st.get('tiktok_queue', [])]:
            if c.get('text') == plain:
                c['src'] = str(mid)      # her correction in NAYA reaches the card as well
        if plain.startswith('🔴'):
            queue_x(x, rec['text'], st, rec.get('sp', ''))


async def full_round(client, names, st):
    """Our own channel first (for the repeat check), then all source channels. Runs beside the desk: Telegram often makes this
    take 20 s, and nothing waits for it any more."""
    items = []
    if time.time() - LAST_CHAN[0] > 90:   # owner 2026-12-27: NAYA and @Zeteobot complete each other — no story twice on the channel
        LAST_CHAN[0] = time.time()
        try:
            await asyncio.wait_for(read_channel(client, st), 30)
        except Exception as e:
            log('channel read failed', type(e).__name__)
    try:
        items = await asyncio.wait_for(read_telegram(client, names), 90)   # owner 2026-12-23: a hung Telegram read froze the desk for 10 min
    except Exception as e:
        log('telegram read failed, carrying on:', type(e).__name__)
    if WAKE:
        WAKE.set()
    return items


LAST_CHAN = [0.0]


async def main():
    src = json.load(open('sources.json', encoding='utf-8'))
    names = [l.strip().lstrip('@') for l in open('channels.txt', encoding='utf-8') if l.strip() and not l.startswith('#')]
    labels = {r['short']: r['label'] for r in src['rss']}
    labels.update(src.get('telegram_labels', {}))
    sess = ''.join(os.environ['TG_SESSION'].split())
    a, b = os.environ['TG_API_ID'].strip(), os.environ['TG_API_HASH'].strip()
    if not a.isdigit() and b.isdigit():
        a, b = b, a
    mp = multiprocessing.get_context('fork')      # fork: the child must not re-run this script's top level
    webq = mp.Queue()
    poller = mp.Process(target=web_process, args=(src['rss'], webq), daemon=True)
    poller.start()
    client = TelegramClient(StringSession(sess), int(a), b)
    await client.connect()
    if not await client.is_user_authorized():
        raise SystemExit('Telegram session is not authorized')
    start = time.time()
    st = load_state()
    try:
        SPEND.update(json.load(open(SPEND_FILE, encoding='utf-8')))
    except Exception:
        pass
    try:
        SOURCE_STATS.update(json.load(open(STATS_FILE, encoding='utf-8')))
    except Exception:
        pass
    st['approved'] = {k: v for k, v in st.get('approved', {}).items() if v > time.time() - 7 * 86400}
    st['merge'] = {k: v for k, v in st.get('merge', {}).items() if v['t'] > time.time() - 7 * 86400}
    listener = asyncio.create_task(button_listener(st, start + RUN_MIN * 60))
    global WAKE
    WAKE = asyncio.Event()
    x_task = asyncio.create_task(x_listener(st, start + RUN_MIN * 60))
    import tiktok      # the TikTok cards have a bot of their own (owner 2026-12-31)
    tt_task = asyncio.create_task(tiktok.listener(st, start + RUN_MIN * 60, bot_api, sure_api, os.environ['TELEGRAM_CHAT_ID'].strip(), log))
    import ytbot       # and so do the YouTube cards (owner 2027-01-01)
    yt_task = asyncio.create_task(ytbot.listener(st, start + RUN_MIN * 60, bot_api, sure_api, os.environ['TELEGRAM_CHAT_ID'].strip(), log))
    client.add_event_handler(push_handler(names), events.NewMessage(incoming=True))
    await leave_removed(client, names, st)
    joiner = asyncio.create_task(ensure_joined(client, names, st))
    origins_job = asyncio.create_task(find_origins(client, st))
    try:                      # owner 2026-12-30: views in the channel and its forum, read once a run, no AI
        import audience
        async def count():
            await audience.audience(client, CHANNEL, log)
            await audience.videos(client, CHANNEL, names, log)
        counting = asyncio.create_task(asyncio.wait_for(count(), 900))
        counting.add_done_callback(lambda t: t.cancelled() or t.exception() and log('audience not read', type(t.exception()).__name__))
    except Exception as e:
        log('audience not read', type(e).__name__)
    # owner 2026-12-27: no listener on @Zeteobot — its own program reads its buttons

    reader = None      # the full round of all channels, running in the background
    while time.time() - start < RUN_MIN * 60:
        t0 = time.time()
        md = mode()
        pushed = []
        if WAKE.is_set():      # Telegram pushed new posts, or the background round has finished
            WAKE.clear()
            pushed, PUSH[:] = PUSH[:], []
            if pushed:
                log('pushed', len(pushed), 'from', ','.join(sorted({p['src'] for p in pushed}))[:80])
        items = []
        if reader and reader.done():
            items, reader = reader.result(), None
        if not reader and time.time() - LAST_FULL[0] >= FULL_EVERY_S:
            LAST_FULL[0] = time.time()
            reader = asyncio.create_task(full_round(client, names, st))
        t1 = time.time(); t2 = t1
        n = 0
        late = md == 'ON' and not in_window() and cards_only()
        if md != 'OFF' and (in_window() or late):
            web = await asyncio.to_thread(drain, webq)   # owner 2026-12-21: websites are read in a separate process, so a slow site never holds up Telegram
            skip = src.get('telegram_skip', [])
            held = keep_web(web + [i for i in pushed if i['src'] not in skip], st)
            links = {i['link'] for i in held if i['link']}
            items = [i for i in items if i['src'] not in skip and i['link'] not in links] + held
            t2 = time.time()
            if md == 'ON':
                try:
                    await catch_up(st)
                except Exception as e:
                    log('not caught up:', type(e).__name__)
            try:
                n = await process(items, st, labels, 'CARDS' if late else md, client)
            except Exception as e:      # owner 2026-12-22: one network hiccup must never stop the desk (a reset on sendMessage killed it for 2 h)
                log('loop error, carrying on:', type(e).__name__, str(e)[:120])
                n = 0
            if not late:
                n += await flush_groups(st, labels, md, client)
            if md == 'ON' and not late:
                start_late_video(client, st)
            try:
                if not late and not night():      # the night's money goes to news
                    await post_essay(st, labels, md)
            except Exception as e:
                log('analysis post failed:', type(e).__name__, str(e)[:100])
        save_json(STATE, st)
        save_source_stats()
        save_json(SPEND_FILE, _spend())            # today's API spend (owner 2026-12-26: daily budget)
        save_json('state/desk_log.json', LOGBUF)   # public run log (no secrets in it)
        try:
            await asyncio.to_thread(morning_post, st)
        except Exception as e:
            log('morning post failed:', type(e).__name__)
        try:      # owner 2026-12-31: anonymous polls, as drafts in her chat; no AI (a new question at midnight)
            import polls
            await asyncio.to_thread(polls.tick, st, bot_api, bot_token(), post_chat(), CHANNEL, md == 'ON' and polls.due() and BUTTONS, log)
        except Exception as e:
            log('polls failed:', type(e).__name__, str(e)[:80])
        try:      # owner 2026-12-31: TikTok cards, as drafts in her chat; nothing runs without BUFFER_KEY
            import tiktok
            await asyncio.to_thread(tiktok.tick, st, bot_api, bot_token(), post_chat(), md == 'ON' and (in_window() or cards_only()) and BUTTONS, log)
            if X_HANDLE:
                await asyncio.to_thread(x_follow, st)
        except Exception as e:
            log('tiktok failed:', type(e).__name__)
        try:      # the same cards for YouTube, in their own bot; nothing runs without YOUTUBE_BOT_TOKEN
            import ytbot
            await asyncio.to_thread(ytbot.tick, st, bot_api, post_chat(), md == 'ON' and (in_window() or cards_only()) and BUTTONS, log)
        except Exception as e:
            log('youtube failed:', type(e).__name__)
        try:      # owner 2026-12-31 «وفقرة حدث في مثل هذا اليوم»: one draft a day, no AI
            import onthisday
            now_ny = dt.datetime.now(NY)
            sent = onthisday.SENT.get(now_ny.strftime('%Y-%m-%d'))
            if sent and str(sent) not in CARDS:      # a card sent by hand: Edit draws it again like the others
                t = onthisday.text_for(now_ny, SIGN)
                CARDS[str(sent)] = {'kind': 'day', 'flag': '', 'head': t.split('\n')[0], 'body': body_of(t), 'bare': True, 't': time.time()}
            if md == 'ON' and in_window():
                await asyncio.to_thread(onthisday.tick, st, dt.datetime.now(NY), send_day, SIGN, log)
        except Exception as e:
            log('on this day failed:', type(e).__name__)
        saved = n or time.time() - LAST_PUSH[0] > 60
        if saved:      # owner 2026-12-21: pushing state every loop cost seconds; now once a minute (or when something was posted)
            try:
                git_save(f'desk: {md} {n} new')
            except Exception as e:
                log('state save failed, carrying on:', type(e).__name__)
            LAST_PUSH[0] = time.time()
            if BUTTONS and MARK_WAITING:
                try:
                    await asyncio.to_thread(mark_waiting, st)
                except Exception as e:
                    log('waiting drafts not marked:', type(e).__name__)
        if USAGE['calls'] and USAGE['calls'] % 50 == 0:
            log('api use', USAGE)
        if saved or time.time() - t0 >= 2:   # quiet rounds: one line a minute is enough
            log(f'loop done | mode {md} | window {in_window() or ("cards" if late else False)} | items {len(items)} | new alerts {n} | {int(time.time() - t0)}s (tg {t1 - t0:.0f} web {t2 - t1:.0f} edit {time.time() - t2:.0f})')
        try:   # wait for the next round, or less if Telegram pushes something
            await asyncio.wait_for(WAKE.wait(), max(1, (3 if waiting() else LOOP_S) - (time.time() - t0)))
        except asyncio.TimeoutError:
            pass
    try:
        await flush_groups(st, labels, mode(), client, force=True)
        save_json(STATE, st)
    except Exception as e:
        log('final flush failed', type(e).__name__)
    if X_TASKS:
        await asyncio.wait(set(X_TASKS), timeout=60)   # drafts for X still on their way
    if reader:
        reader.cancel()
    if LATE['task']:
        await asyncio.wait({LATE['task']}, timeout=60)
        LATE['task'].cancel()
    listener.cancel(); x_task.cancel(); tt_task.cancel(); yt_task.cancel()
    poller.terminate()
    save_json(STATE, st)
    save_json(SPEND_FILE, _spend())
    save_json('state/desk_log.json', LOGBUF)
    git_save('desk: end of run')
    await client.disconnect()
    start_next_job()
    if HEARD:      # the last minutes of the job count too in the YouTube comparison; the next job is already on its way
        save_heard(HEARD[:])


def start_next_job():
    """Chain the next 50-minute job right away, so coverage never waits for GitHub's (often late) schedule."""
    tok, repo = os.environ.get('GITHUB_TOKEN', ''), os.environ.get('GITHUB_REPOSITORY', '')
    if not tok or not repo:
        return
    try:
        r = requests.post(f'https://api.github.com/repos/{repo}/actions/workflows/desk.yml/dispatches', timeout=20,
                          headers={'Authorization': f'Bearer {tok}', 'Accept': 'application/vnd.github+json'}, json={'ref': 'main'})
        log('next job requested', r.status_code)
        try:
            hist = json.load(open('state/chain.json', encoding='utf-8'))
        except Exception:
            hist = []
        hist = (hist + [{'at': dt.datetime.now(NY).strftime('%m-%d %H:%M'), 'status': r.status_code, 'msg': r.text[:120]}])[-30:]
        save_json('state/chain.json', hist)
        git_save('desk: next job requested')
    except Exception as e:
        log('next job request failed', type(e).__name__)


try:
    asyncio.run(main())
except SystemExit as e:
    print(f'::error::{e}'); raise
except Exception as e:
    print(f'::error::{type(e).__name__}: {str(e)[:200]}'); raise
