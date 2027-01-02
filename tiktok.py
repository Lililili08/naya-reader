"""TikTok cards for @gwnchannel (owner 2026-12-31 «beddy auto», «ana awafe2 aw la2 mtl naya»). No AI.

Each new urgent (🔴) draft is also drawn on a vertical card and sent to her private chat at once, whatever she does with the draft in NAYA
(owner 2026-12-31 «شو خص نايا», «بدي تنزل على البوت اول بأول»).
Only her Approve there posts it to TikTok, through Buffer (free plan). Without the BUFFER_KEY secret nothing here runs.
The cards go to her chat with a bot of their own (owner 2026-12-31: @Tayyoun_bot, secret TIKTOK_BOT_TOKEN). When that secret is missing
or the bot cannot be used, they come to the NAYA chat instead.
Backgrounds: cards/tiktok/<colour>.jpg, 1080 x 1920. To change one, replace the file.
It is posted as a 10-second still video with music (owner 2027-01-01 «بدنا موسيقى للعاجل وشي تاني لغير العاجل»), because Buffer has no music
setting for pictures. Music: cards/tiktok/urgent.m4a and statement.m4a, written for GWN (the owner picked them 2026-12-31), played with MIT-licensed samples. To change one, replace the file."""
import asyncio
import base64
import datetime as dt
import html
import io
import json
import math
import os
import re
import subprocess
import tempfile
import time
from zoneinfo import ZoneInfo

import requests
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, features

import card

HERE = os.path.dirname(os.path.abspath(__file__))
HANDLE = 'gwnchannel'       # the only TikTok account this may post to
LINK = 't.me/GlobeWireNews'   # not @GlobeWireNews in the caption: on TikTok an @ can point to somebody else's account
LIMIT = 15                  # TikTok posts Buffer takes in 24 hours. The drafts themselves have no gap and no cap (owner 2026-12-31: «بدي تنزل على البوت اول بأول»)
FRESH_S = 2 * 3600          # older news is not offered any more
LOOKS = (180, 420, 960)      # seconds until the 1st, 2nd and 3rd look at a post's fate: each look is one request, for all cards at once
LOOKS_24H = 18                # Buffer Free: 2,000 requests in 30 days for two accounts, about 66 a day. 15 TikTok + 30 X posts + 18 looks = 63
RETRY_S = 600
HAND_NOW = ('t40', 't41', 't42')      # waiting cards she asked for as videos in her bot (2026-12-31 «send them to dephne»). Each is handed over once
W, H = 1080, 1920
# Clear of TikTok's own buttons on the right and its caption below. The profile grid shows only y 240 to 1680, with its photo icon over
# x 920 to 1030, y 290 to 400 and the view count from y 1530 (measured on the owner's first post, 2026-12-31).
LEFT, RIGHT, TOP, BOTTOM = 76, 890, 540, 1370
GLOBE = 1150       # the bright edge of the globe on both backgrounds starts about here
# word, background, and the label's text, box and glow colours. عاجل is always on red (owner 2026-12-31 «كلمة عاجل لازم خلفيتها حمرا»)
KINDS = {'urgent': ('عاجل', 'red', (255, 255, 255), (215, 15, 35), (255, 95, 95)), 'statement': ('خبر', 'green', (10, 110, 95), (255, 255, 255), (255, 255, 255))}
DAYS = ['الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة', 'السبت', 'الأحد']
MONTHS = ['يناير', 'فبراير', 'مارس', 'أبريل', 'مايو', 'يونيو', 'يوليو', 'أغسطس', 'سبتمبر', 'أكتوبر', 'نوفمبر', 'ديسمبر']
key = lambda *row: json.dumps({'inline_keyboard': [[{'text': t, 'callback_data': d} for t, d in row]]})
DRAFT_KEYS = key(('✅ Approve for TikTok', 'tt_ok'), ('❌ Reject', 'tt_no'))
one = lambda label: key((label, 'tt_done'))
HAND_KEYS = key(('📲 Post by hand (send files again)', 'tt_hand'))


def live(label, link, done):
    """A button that opens the published post, when Buffer gives its address."""
    b = {'url': link} if str(link or '').startswith('https://') else {'callback_data': done}
    return json.dumps({'inline_keyboard': [[{'text': label + (' (open)' if 'url' in b else ''), **b}]]})




def buffer_key():
    return os.environ.get('BUFFER_KEY', '').strip()


OWN = {'ok': None}          # the cards' own bot: None = not checked yet in this run, True = in use, False = unusable, the NAYA chat is used


def own_token():
    return os.environ.get('TIKTOK_BOT_TOKEN', '').strip()


def through(r, api):
    """The Telegram caller for the bot that sent this card."""
    return (lambda m, **d: api(m, _tok=own_token(), **d)) if r.get('own') else api


num = lambda k: int(str(k).lstrip('t'))      # the two bots number their messages separately: 't12' is message 12 of the cards' own bot


# ---------- text ----------
def parts(text):
    """A channel post as (headline, body, hashtags), plain text."""
    lines = html.unescape(re.sub(r'<[^>]+>', '', text or '')).split('\n')
    tags = [t for l in lines if re.fullmatch(r'\s*(#\S+\s*)+', l) for t in l.split()]
    lines = [l for l in lines if l.strip() != '@GlobeWireNews' and not re.fullmatch(r'\s*(#\S+\s*)+', l)]
    head = card.clean_headline(lines[0]) if lines else ''
    return head, '\n'.join(l.strip() for l in lines[1:] if l.strip()), tags


# TikTok does not link the names of some armed groups: #الحوثيون stayed plain text in a live post (owner 2026-12-31 «انتبه عالهاشتاغ»). The likely
# ones give way to the country, only in the TikTok hashtags; the news text and the Telegram tags keep their words. '' = left out.
SWAP = {'الحوثيون': 'اليمن', 'الحوثيين': 'اليمن', 'الحوثي': 'اليمن', 'أنصار_الله': 'اليمن', 'حزب_الله': 'لبنان', 'كتائب_حزب_الله': 'العراق',
        'حماس': 'فلسطين', 'حركة_حماس': 'فلسطين', 'كتائب_القسام': 'فلسطين', 'القسام': 'فلسطين', 'الجهاد_الإسلامي': 'فلسطين', 'سرايا_القدس': 'فلسطين',
        'الحرس_الثوري': 'إيران', 'الحرس_الثوري_الإيراني': 'إيران', 'فيلق_القدس': 'إيران', 'داعش': '', 'تنظيم_الدولة': '', 'القاعدة': '',
        'تنظيم_القاعدة': '', 'بوكو_حرام': '', 'حركة_الشباب': 'الصومال', 'طالبان': 'أفغانستان',
        # TikTok took #انفجار off a live post (the owner's screenshot, 2027-01-01). The other words of violence are left out as a precaution
        **dict.fromkeys('انفجار انفجارات تفجير تفجيرات مقتل قتل قتلى قتيل اغتيال اغتيالات إعدام إعدامات إرهاب مجزرة مجازر شهيد شهداء جثث ذبح سلاح أسلحة'.split(), '')}


# Owner 2027-01-01 «make sure that tiktok posts follow the rules», after TikTok removed «تأكد مقتل سعيد جليلي …». TikTok's Community Guidelines keep
# unverified claims about a crisis out of the For You feed, and do not allow misinformation that may cause panic, very gory content, or promotion of
# violent groups (talking about them is allowed). Such news gets no TikTok card; Telegram and YouTube are not touched. Fixed rules, no AI.
UNVERIFIED = re.compile(r'حساب(?:ات)? (?:رصد|«|مفتوحة)|رصد عسكري|أوسينت|OSINT|(?<!أخبار )غير مؤكد|أخبار غير مؤكدة (?=تفيد|تتحدث|عن مقتل)|(?<!وكالة )(?<!\w)أنباء (?:عن|غير|أولية|متضاربة)|تقارير (?:أولية|غير)|(?:أفادت|تفيد|تشير|تتحدث) (?:تقارير|أنباء)|'
                        r'متداول|(?:دون|بدون|بلا|ولا|لا) تأكيد|لم (?:يتم|يجر|يجري) (?:التحقق|التأكد|تأكيد)|لم يتسن|لم تؤكد|يُ?عتقد أن|شائعات', re.I)
KILLED = re.compile(r'(?<!محاولة )(?<!محاولات )(?<!مخطط )(?<!مخططات )(?<!ذكرى )(?<!\w)(?:مقتل|اغتيال|استشهاد|تصفية)(?!\w)')
LEADER = re.compile(r'(?<!\w)(?:ال)?(?:قائد|قادة|وزير|رئيس|مرشد|ممثل|نائب|مستشار|قيادي|أمين|مسؤول|جنرال|لواء|عميد|سفير)(?!\w)')
CONFIRMED = re.compile(r'(?<!\w)(?:الجيش|وزارة|الرئاسة|الحكومة|البيت الأبيض|البنتاغون|رسميا|رسميًا|رسمياً|بيان|[تي]?علن|أعلنت?|[تي]ؤكد|أكدت?|[تي]نعى|نعت?|[تي]نفي|نفت?)(?!\w)')
GORE = re.compile(r'(?<!\w)(?:ال)?(?:أشلاء|جثث|جثة|ذبح|ذبحا|مذبوح|قطع رأس|مقطوع الرأس|تقطيع|متفحمة|تمثيل بالجثث)(?!\w)')
GROUP_SAYS = re.compile(r'^(?:المتحدث باسم |الناطق باسم |المتحدث العسكري باسم )?(?:حركة |تنظيم |كتائب |جماعة )?(?:حماس|القسام|كتائب القسام|أبو عبيدة|الجهاد الإسلامي|سرايا القدس|حزب الله|كتائب حزب الله|الحوثيون|الحوثي|أنصار الله|'
                        r'يحيى سريع|داعش|القاعدة|تنظيم الدولة|طالبان)\s*(?::|(?:[تي]علن|أعلنت?|[تي]توعد|[تي]هدد|[تي]تبنى|تبنت?|نفذنا|[تي]ؤكد))')


def risky(text):
    """Why TikTok's rules make this story a bad fit for a card there, or ''."""
    head, body, _ = parts(text)
    all_ = re.sub('[\u064b-\u0650\u0652]', '', head + '\n' + body)
    head = re.sub('[\u064b-\u0652]', '', head)
    if UNVERIFIED.search(all_):
        return 'unconfirmed news'
    if KILLED.search(head) and LEADER.search(head) and not CONFIRMED.search(head):
        return 'a leader\'s killing, not confirmed'
    if GORE.search(all_):
        return 'graphic words'
    return 'an armed group\'s own statement' if GROUP_SAYS.search(head) else ''


# Owner 2026-12-31 «خمس هاشتاغ لكل بوست». A story with too few tags of its own gets the countries it names, then its region and subject, then
# general news tags. Only whole words count, and names with a second common meaning (قطر، عمان، مالي) are left out.
TAGS_PER_POST = 5
NAMED = {tag: set(names.split()) for tag, names in {
    'إيران': 'إيران إيراني إيرانية إيرانيين إيرانيون طهران عراقجي', 'إسرائيل': 'إسرائيل إسرائيلي إسرائيلية إسرائيليين إسرائيليون نتنياهو أبيب غولاني', 'لبنان': 'لبنان لبناني لبنانية بيروت قماطي',
    'سوريا': 'سوريا سوري سورية دمشق', 'العراق': 'العراق عراقي عراقية بغداد', 'اليمن': 'اليمن يمني يمنية صنعاء عدن تعز الحديدة العليمي', 'السعودية': 'السعودية سعودي سعودية الرياض',
    'فلسطين': 'فلسطين فلسطيني فلسطينية فلسطينيين فلسطينيون غزة', 'الأردن': 'الأردن أردني أردنية', 'مصر': 'مصر مصري مصرية القاهرة', 'السودان': 'السودان سوداني سودانية الخرطوم دارفور',
    'الإمارات': 'الإمارات إماراتي إماراتية أبوظبي', 'الكويت': 'الكويت كويتي كويتية', 'البحرين': 'البحرين بحريني بحرينية المنامة', 'قطر': 'قطري قطرية الدوحة',
    'تركيا': 'تركيا تركية أنقرة أردوغان', 'ليبيا': 'ليبيا ليبي ليبية', 'تونس': 'تونس تونسي تونسية', 'الجزائر': 'الجزائر جزائري جزائرية', 'المغرب': 'المغرب مغربي مغربية الرباط',
    'الولايات_المتحدة': 'أمريكا أمريكي أمريكية أميركا أميركي أميركية أمريكيين أمريكيون واشنطن ترامب البنتاغون', 'روسيا': 'روسيا روسي روسية موسكو بوتين الكرملين',
    'أوكرانيا': 'أوكرانيا أوكراني أوكرانية كييف زيلينسكي', 'الصين': 'الصين صيني صينية بكين', 'بريطانيا': 'بريطانيا بريطاني بريطانية لندن', 'فرنسا': 'فرنسا فرنسي فرنسية باريس',
    'ألمانيا': 'ألمانيا ألماني ألمانية برلين', 'كوبا': 'كوبا كوبي كوبية هافانا', 'فنزويلا': 'فنزويلا فنزويلي فنزويلية كاراكاس', 'كندا': 'كندا كندي كندية', 'الهند': 'الهند هندي هندية',
    'باكستان': 'باكستان باكستاني باكستانية', 'أفغانستان': 'أفغانستان أفغاني أفغانية كابول', 'اليابان': 'اليابان ياباني يابانية طوكيو', 'بولندا': 'بولندا بولندي بولندية وارسو',
    'إثيوبيا': 'إثيوبيا إثيوبي إثيوبية', 'فنلندا': 'فنلندا فنلندي فنلندية هلسنكي', 'الأمم_المتحدة': 'غوتيريش',
    'القدس': 'الأقصى', 'كوريا_الجنوبية': 'كوريا_الجنوبية', 'كاليفورنيا': 'كاليفورنيا',
    'عمان': 'سلطنة_عمان', 'أمريكا_الجنوبية': 'أمريكا_الجنوبية', 'أمريكا_اللاتينية': 'أمريكا_اللاتينية', 'زلزال': 'زلزال زلزالا'}.items()}
MIDEAST = {'إيران', 'إسرائيل', 'لبنان', 'سوريا', 'العراق', 'اليمن', 'السعودية', 'فلسطين', 'غزة', 'الأردن', 'مصر', 'الإمارات', 'الكويت', 'البحرين', 'قطر', 'عمان', 'مضيق_هرمز'}
MONEY = set('اقتصاد اقتصادي اقتصادية نفط النفط رسوم أسهم بورصة تضخم فائدة تجارة تجاري تجارية أسعار ذهب دولار أسواق سوق'.split())
POWER = set('رئيس رئاسة رئاسية رئاسي وزير وزيرة وزارة خارجية حكومة حكومي حكومية برلمان كونغرس مفاوضات انتخابات سفير دبلوماسي دبلوماسية بيت عقوبات اتفاق'.split())


def fill(tags, news):
    """At least TAGS_PER_POST fitting tags, the story's own first."""
    found = []
    news = re.sub('سلطنة (?=عمان)', 'سلطنة_', re.sub('[\u064b-\u0652]', '', news))       # two words, one place: Oman, not Amman
    news = re.sub('(?:ال)?كوري(?:ا|ة) (?:ال)?جنوبية', 'كوريا_الجنوبية', news)
    news, south = re.subn('أم[ري]{2}كا (?=الجنوبية|اللاتينية)', 'أمريكا_', news)            # and not the United States
    if south:
        tags = [t for t in tags if t not in ('أمريكا', 'أميركا')]
    for w in re.findall(r'\w+', news):
        found.append({w} | {w[n:] for n in (1, 2, 3) if len(w) - n > 2 and w[:n] in ('و', 'ب', 'ل', 'ف', 'ال', 'لل', 'وال', 'بال', 'فال', 'وب', 'ول')})
    has = lambda names: any(f & names for f in found)
    more = [tag for f in found for tag, names in NAMED.items() if f & names]
    if MIDEAST & set(tags + more):
        more.append('الشرق_الأوسط')
    more += ['اقتصاد'] * has(MONEY) + ['سياسة'] * has(POWER) + ['أخبار_العالم', 'أخبار', 'أخبار_اليوم', 'نشرة_الأخبار']
    return list(dict.fromkeys(tags + more))[:TAGS_PER_POST]


# Owner 2027-01-01 «Quality is more important», about «إنذار للسلطة: الشارع لن يهدأ»: a regular story becomes a card only when NAYA's own sorting
# gave it 3 or more and its headline says who or where. No AI. Urgent stories are never held here.
CARD_MIN = 3
VAGUE = {'عاجل', 'خبر', 'أخبار_العالم', 'أخبار', 'أخبار_اليوم', 'نشرة_الأخبار', 'سياسة', 'اقتصاد', 'الشرق_الأوسط', 'زلزال'}
TEASER = re.compile(r'[؟?…]|\.\.\.|^(قريبا|تفاصيل|لماذا|كيف|هل|ماذا|ما هي|ما هو|من هو|من هي|شاهد|شاهدوا|فيديو|بالفيديو|بالصور|إليك|إليكم|هذا ما|هذه هي|تحليل|رأي|مقال|كواليس)(?!\w)|'
                    r'اللحظة التي|يقلب الطاولة|القصة الكاملة|كل ما نعرفه|ما نعرفه عن')


def named(text):
    """The headline says who or where."""
    head, _, tags = parts(text)
    flat = re.sub(r'\W+', ' ', re.sub('[\u064b-\u0652]', '', head))
    own = [t[1:] for t in tags if t[1:] not in VAGUE and all(w.removeprefix('ال') in flat for w in t[1:].split('_'))]
    return bool(own or set(fill([], head)) - VAGUE or re.search('[A-Za-z]{4}', head))


def weak(text, score=None):
    """Why a regular story is not good enough for a card, or ''."""
    head = parts(text)[0]
    plain = re.sub('[\u064b-\u0652]', '', head)
    if score is not None and score < CARD_MIN:
        return 'minor'
    if TEASER.search(plain):
        return 'teaser or opinion'
    if len(plain.split()) < 6:
        return 'says too little'
    return '' if named(text) else 'names nobody and no place'


def empty(text):
    """Why a regular story should not reach the owner at all, or ''. Narrower than weak(): a teaser or opinion title, or a few words that name nobody
    and no place with nothing under them."""
    head, body, _ = parts(text)
    if not text.lstrip().startswith(('🌐', '🔵')):
        return ''
    if not re.match('فيديو|بالفيديو|بالصور|تحليل', head) and weak(text) == 'teaser or opinion':
        return 'teaser or opinion'
    return 'names nobody and no place' if not body and len(head.split()) <= 7 and not named(text) else ''


def words(text, kind):
    """(title, caption) for TikTok. The headline shows once (owner 2026-12-31 «ليه مكرر»): as the title when it fits its 90 characters, or else
    whole in the caption under a short title such as «عاجل | إيران»."""
    head, body, tags = parts(text)
    tags = [t for t in (SWAP.get(t[1:], t[1:]) for t in tags) if t]
    tags = fill(['عاجل' if kind == 'urgent' else 'خبر'] + tags, head + ' ' + body)
    title = head
    if len(head) > 90:
        title, body = KINDS[kind][0] + ' | ' + tags[1].replace('_', ' '), head + ('\n\n' + body if body else '')
    return title, '\n\n'.join(p for p in (body[:1500], 'التفاصيل على تيليغرام: ' + LINK, ' '.join('#' + t for t in tags)) if p)


def whole(text, kind):
    """The description of a video, which has no title of its own: the headline once, then the rest."""
    title, caption = words(text, kind)
    return caption if len(parts(text)[0]) > 90 else title + '\n\n' + caption


# ---------- card ----------
def font(size, weight='ExtraBold'):
    return ImageFont.truetype(os.path.join(HERE, 'fonts', f'Cairo-{weight}.ttf'), size, layout_engine=ImageFont.Layout.RAQM)


def label_box(d, kind):
    return RIGHT - int(d.textlength(KINDS[kind][0], font=font(50), direction='rtl')) - 64, 300, RIGHT, 400


GLOW = {'urgent': 29, 'statement': 62}      # frames in one pulse at 30 a second: two beats of the urgent track, four of the other


def glow(blob, kind):
    """One soft pulse of the label, lit in the first frame (owner 2026-12-31 «كلمة خبر تضوي وتطفي»): ((x, y, width, height), raw frames).
    At most about one pulse a second, for viewers sensitive to flashing, and the word stays readable when it is dim."""
    img = Image.open(io.BytesIO(blob)).convert('RGB')
    x0, y0, x1, y1 = label_box(ImageDraw.Draw(img), kind)
    x, y = (x0 - 60) // 2 * 2, y0 - 60
    w, h = (x1 + 61 - x) // 2 * 2, y1 + 60 - y
    base = img.crop((x, y, x + w, y + h))
    label, edge = Image.new('L', (w, h), 0), Image.new('L', (w, h), 0)
    ImageDraw.Draw(label).rounded_rectangle((x0 - x, y0 - y, x1 - x, y1 - y), 12, fill=255)
    ImageDraw.Draw(edge).rectangle((26, 26, w - 26, h - 26), fill=255)
    halo = ImageChops.lighter(label.filter(ImageFilter.GaussianBlur(20)), label.filter(ImageFilter.GaussianBlur(9)).point(lambda v: int(v * .8)))
    halo = ImageChops.multiply(ImageChops.subtract(halo, label), edge.filter(ImageFilter.GaussianBlur(12)))
    out = []
    for i in range(GLOW[kind]):
        g = .5 + .5 * math.cos(2 * math.pi * i / GLOW[kind])
        f = base.copy()
        f.paste(KINDS[kind][4], mask=halo.point(lambda v: int(v * .85 * g)))
        out.append(Image.composite(f.point(lambda v: int(v * (.62 + .38 * g))), f, label).tobytes())
    return (x, y, w, h), b''.join(out)


def render(kind, text, when, layer=False):
    """JPEG bytes, or None when the headline does not fit whole. With layer, only the words, as a transparent PNG to lay over the moving background."""
    if not features.check('raqm'):
        return None
    head, body, _ = parts(text)
    label, colour, ink, fill, _ = KINDS[kind]
    if not head:
        return None
    img = Image.open(os.path.join(HERE, 'cards', 'tiktok', colour + '.jpg')).convert('RGB').resize((W, H), Image.LANCZOS)
    back = img.getpixel((W - 60, 300))
    if layer:
        img = Image.new('RGBA', (W, H), (255, 255, 255, 0))
    d = ImageDraw.Draw(img)
    white, soft = (255, 255, 255), (225, 230, 240)
    d.text((LEFT, 312), 'GWN', font=font(76), fill=white, anchor='lm')
    d.text((LEFT, 396), '@GlobeWireNews', font=font(33, 'SemiBold'), fill=soft, anchor='lm')
    f = font(50)
    x = label_box(d, kind)[0]
    d.rounded_rectangle(label_box(d, kind), 12, fill=fill)
    d.text((RIGHT - (RIGHT - x) // 2, 347), label, font=f, fill=ink, anchor='mm', direction='rtl')
    day = dt.datetime.fromtimestamp(when, ZoneInfo('America/New_York'))
    d.text((RIGHT, 440), f'{DAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}', font=font(34, 'SemiBold'), fill=soft, anchor='rm', direction='rtl')
    width = RIGHT - LEFT
    rows = [card.clean_headline(l) for l in body.split('\n')]
    rows = [r for r in rows if r]
    for small in ([rows, []] if rows else [[]]):          # the detail stays off the card when both do not fit
        for size in range(84, 59, -4):
            f, step = font(size), int(size * 1.42)
            f2, step2 = font(max(44, int(size * .54)), 'SemiBold'), int(max(44, int(size * .54)) * 1.5)
            if any(d.textlength(w, font=f, direction='rtl') > width for w in head.split()):
                continue
            big = card._wrap(d, head, f, width, 99)
            little = [l for r in small for l in card._wrap(d, r, f2, width, 99)]
            if len(big) * step + (36 + len(little) * step2 if little else 0) <= BOTTOM - TOP:
                break
        else:
            continue
        break
    else:
        return None
    end = TOP + len(big) * step + (36 + len(little) * step2 if little else 0)
    if end > GLOBE:       # a soft shade keeps text that reaches the globe easy to read
        mask = Image.new('L', (W, H), 0)
        ImageDraw.Draw(mask).rectangle((0, GLOBE - 40, W, end + 30), fill=205)
        mask, shade = mask.filter(ImageFilter.GaussianBlur(45)), Image.new('RGB', (W, H), back)
        if layer:
            shade.putalpha(mask)
            img.paste(Image.alpha_composite(shade, img))
        else:
            img.paste(shade, mask=mask)
        soft = white
    y = TOP
    for line in big:
        d.text((RIGHT, y + step // 2), line, font=f, fill=white, anchor='rm', direction='rtl')
        y += step
    y += 36
    for line in little:
        d.text((RIGHT, y + step2 // 2), line, font=f2, fill=soft, anchor='rm', direction='rtl')
        y += step2
    out = io.BytesIO()
    img.save(out, *(['PNG'] if layer else ['JPEG']), **({'compress_level': 1} if layer else {'quality': 94}))
    return out.getvalue()


# ---------- Buffer ----------
class Refused(Exception):
    """Nothing was posted, so another try is safe."""


def ask(query, **variables):
    r = requests.post('https://api.buffer.com', headers={'Authorization': 'Bearer ' + buffer_key()},
                      json={'query': query, 'variables': variables}, timeout=40)
    if r.status_code in (401, 403):
        raise Refused('Buffer refused the key. It may have expired: make a new one and update the BUFFER_KEY secret')
    if r.status_code >= 500:
        raise requests.RequestException('Buffer ' + str(r.status_code))
    try:
        j = r.json()
    except ValueError:
        raise Refused('Buffer answered ' + str(r.status_code))
    if j.get('errors') or not j.get('data'):
        raise Refused(str(((j.get('errors') or [{}])[0]).get('message') or r.status_code)[:150])
    return j['data']


def known_channel(st, service='tiktok', handle=HANDLE):
    """channel(), remembered for a week: Buffer Free allows about 1,000 requests a month for each connected account."""
    c = st.get('buffer_ids_' + service) or {}
    if c.get('handle') != handle or time.time() - c.get('t', 0) > 7 * 86400:
        org, chan = channel(service, handle)
        c = st['buffer_ids_' + service] = {'handle': handle, 'org': org, 'id': chan, 't': time.time()}
    return c['org'], c['id']


def channel(service, handle):
    """(organisation id, channel id) of this account in Buffer. Any other account is never used."""
    name = {'tiktok': 'TikTok', 'twitter': 'X'}[service]
    for org in ask('query { account { organizations { id } } }')['account']['organizations']:
        q = 'query($o: OrganizationId!) { channels(input: {organizationId: $o}) { id name service externalLink isDisconnected } }'
        for c in ask(q, o=org['id'])['channels']:
            names = {str(c.get('name') or '').lower().lstrip('@'), re.split('[@/]', str(c.get('externalLink') or '').lower().rstrip('/'))[-1]}
            if str(c['service']).lower() == service and handle.lower() in names:
                if c.get('isDisconnected'):
                    raise Refused(f'{name} is disconnected in Buffer: connect @{handle} again')
                return org['id'], c['id']
    raise Refused(f'{name} account @{handle} is not connected in Buffer')


CLIP = {'of': None, 'clip': None}      # the last video made: the YouTube bot sends the same one right after


def video(blob, kind, log, r=None):
    """The card's video, made once when both bots need it."""
    of = (kind, r['text'], r['when']) if r else None
    last = dict(CLIP)
    if of and last['of'] == of and last['clip']:
        return last['clip']
    clip = make_video(blob, kind, log, r)
    if of and clip:
        CLIP.update(of=of, clip=clip)
    return clip


def make_video(blob, kind, log, r=None):
    """The card as a video with a glowing label and the music of its kind, or None when it cannot be made (the picture is used then)."""
    try:
        import imageio_ffmpeg
        with tempfile.TemporaryDirectory() as d:
            pic, out = os.path.join(d, 'card.jpg'), os.path.join(d, 'card.mp4')
            with open(pic, 'wb') as f:
                f.write(blob)
            (x, y, w, h), pulse = glow(blob, kind)
            raw = os.path.join(d, 'glow.rgb')
            with open(raw, 'wb') as f:
                f.write(pulse)
            inputs = lambda back: [imageio_ffmpeg.get_ffmpeg_exe(), '-v', 'error', *back, '-stream_loop', '-1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{w}x{h}', '-r', '30', '-i', raw,
                                   '-i', os.path.join(HERE, 'cards', 'tiktok', kind + '.m4a')]
            save = ['-map', '[v]', '-map', '2:a', '-t', '10', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-color_range', 'tv', '-c:a', 'copy', '-movflags', '+faststart', '-y', out]
            tv = 'scale=out_range=tv,format=yuv420p'
            still = lambda: subprocess.run(inputs(['-loop', '1', '-framerate', '30', '-i', pic]) + ['-filter_complex', f'[0]{tv}[a];[1]{tv}[b];[a][b]overlay={x}:{y}[v]'] + save,
                                           check=True, timeout=120, capture_output=True)
            loop = os.path.join(HERE, 'cards', 'tiktok', KINDS[kind][1] + '.mp4')
            if not r or not os.path.exists(loop):       # a background that has no approved motion yet
                still()
                with open(out, 'rb') as f:
                    return f.read()
            try:                 # the light runs along the threads around the globe (owner 2026-12-31 «حرك الخيوط عند الكرة الأرضية»)
                words_png = os.path.join(d, 'words.png')
                with open(words_png, 'wb') as f:
                    f.write(render(r['kind'], r['text'], r['when'], layer=True))
                subprocess.run(inputs(['-stream_loop', '-1', '-i', loop]) + [
                    '-loop', '1', '-framerate', '30', '-i', words_png, '-filter_complex',
                    f'[3]format=rgba[w];[1]{tv}[b];[0][w]overlay=format=auto[a];[a][b]overlay={x}:{y},format=yuv420p[v]'] + save, check=True, timeout=120, capture_output=True)
            except Exception as e:
                log('tiktok background not moving', type(e).__name__)
                still()
            with open(out, 'rb') as f:
                return f.read()
    except Exception as e:
        log('tiktok video not made', type(e).__name__)
        return None


def upload(org, blob, name='card.jpg'):
    b64 = lambda t: base64.b64encode(t.encode()).decode()
    r = requests.post('https://uploads.buffer.com/uploads', data=blob, timeout=90, headers={
        'Authorization': 'Bearer ' + buffer_key(), 'Tus-Resumable': '1.0.0', 'Content-Type': 'application/offset+octet-stream',
        'Upload-Length': str(len(blob)), 'Upload-Metadata': f'filename {b64(name)},organizationId {b64(org)}'})
    if r.status_code != 201:
        raise Refused('Buffer did not take the file: ' + str(r.status_code))
    j = r.json()
    if j.get('status') not in (None, 'ready'):
        raise Refused('Buffer is still preparing the file. Tap Approve again in a minute')
    return j['id']


def create(st, service, make):
    """Returns ('sending', post id), ('refused', why: nothing was posted) or ('uncertain', '': never retried, to avoid a double post)."""
    try:
        org, chan = known_channel(st, *service)
        post = make(org)
    except Refused as e:
        return 'refused', str(e)
    except (requests.RequestException, ValueError, KeyError, TypeError) as e:
        return 'refused', 'no connection to Buffer (' + type(e).__name__ + ')'
    q = ('mutation($i: CreatePostInput!) { createPost(input: $i) { ... on PostActionSuccess { post { id } } ... on MutationError { message } } }')
    ids = 'buffer_ids_' + service[0]
    try:
        res = ask(q, i={'channelId': chan, 'schedulingType': 'automatic', 'mode': 'shareNow', **post})['createPost'] or {}
    except requests.ConnectTimeout:
        return 'refused', 'no connection to Buffer'
    except Refused as e:
        st.pop(ids, None)       # the next try looks the account up again
        return 'refused', str(e)
    except (requests.RequestException, KeyError):
        return 'uncertain', ''
    if (res.get('post') or {}).get('id'):
        return 'sending', res['post']['id']
    st.pop(ids, None)
    return ('refused', str(res['message'])[:200]) if res.get('message') else ('uncertain', '')


def post(st, blob, title, caption):
    return create(st, ('tiktok', HANDLE), lambda org: {'text': caption, 'assets': [{'image': {'id': upload(org, blob)}}], 'metadata': {'tiktok': {'title': title}}})


def post_video(st, clip, caption):
    return create(st, ('tiktok', HANDLE), lambda org: {'text': caption, 'assets': [{'video': {'id': upload(org, clip, 'card.mp4')}}]})


def post_x(st, handle, text):
    """A short text-only post on X. desk.handle_x_click calls it after the owner's Approve in the X bot."""
    return create(st, ('twitter', handle), lambda org: {'text': text})


def next_place(records, limit):
    """None while a post still fits in the last 24 hours, or else when the next place opens (New York time)."""
    used = sorted(v['posted'] for v in list(records) if v.get('posted', 0) > time.time() - 86400 and v['status'] in ('sending', 'sent', 'uncertain'))
    return dt.datetime.fromtimestamp(used[-limit] + 86400, ZoneInfo('America/New_York')) if len(used) >= limit else None


clock = lambda t: t.strftime('%I:%M %p').lstrip('0')


# ---------- drafts ----------
MODE = {'t': 0.0, 'text': ''}


def paused():
    """tiktok_mode.txt = ON | OFF. Owner 2027-01-02 «stop posting on dephne i reached my limit on tiktok»: with OFF no new cards come; the connection and
    the cards already sent stay, and her correction of one still redraws it. Read from the newest main, so a change counts within a minute or two."""
    if time.time() - MODE['t'] > 30:
        MODE['t'] = time.time()
        try:
            got = subprocess.run(['git', 'show', 'origin/main:tiktok_mode.txt'], capture_output=True, text=True, timeout=10, cwd=HERE)
            MODE['text'] = got.stdout if got.returncode == 0 else open(os.path.join(HERE, 'tiktok_mode.txt')).read()
        except Exception:
            pass      # the last answer stays
    return MODE['text'].strip().upper() == 'OFF'


def offer(st, mid, text, sp='', skip=None, key='', score=None, log=lambda *a: None):
    """A new draft in the NAYA chat: urgent 🔴 or regular 🌐 news (owner 2027-01-01 «All news to dephne not only urgent»). The card itself is sent by tick().
    A story that already has a card gets no second one; a real development of it does."""
    text = html.unescape(re.sub(r'<[^>]+>', '', text or ''))
    if not buffer_key() or not text.lstrip().startswith(('🔴', '🌐', '🔵')) or (skip and skip.search(card.clean_headline(text))):
        return
    why = '' if text.lstrip().startswith('🔴') else weak(text, score)
    if why:
        return log('card held:', why, '|', card.clean_headline(text)[:80])
    q = [i for i in st.get('tiktok_queue', []) if i['src'] != str(mid)]
    red, head = text.lstrip().startswith('🔴'), card.clean_headline(text)
    alike = lambda o: (len(set(o.split()) & set(head.split())) >= .6 * max(1, min(len(set(o.split())), len(set(head.split())))))
    if any(card.clean_headline(r.get('text')) == head or (key and r.get('key') == key and alike(card.clean_headline(r.get('text')))) for r in [*q, *st.get('tiktok', {}).values()] if r['src'] != str(mid)):
        return
    item = {'src': str(mid), 't': time.time(), 'text': text, 'kind': 'urgent' if red and not sp else 'statement', **({'red': True} if red else {}), **({'key': key} if key else {})}
    if not paused():
        st['tiktok_queue'] = q + [item]
    import ytbot
    ytbot.offer(st, item)      # the same card for YouTube, in its own bot


def edited(st, mid, text, api, chat):
    """She corrected a post in NAYA: a waiting card with the old words is withdrawn and drawn again."""
    new = html.unescape(re.sub(r'<[^>]+>', '', text))
    for i in st.get('tiktok_queue', []):
        if i['src'] == str(mid):
            i['text'] = new
    for card_mid, r in list(st.get('tiktok', {}).items()):
        if r['src'] == str(mid) and r['status'] == 'draft':
            r['status'] = 'replaced'
            through(r, api)('editMessageReplyMarkup', chat_id=chat, message_id=num(card_mid), reply_markup=one('🔄 Corrected card below'))
            st.setdefault('tiktok_queue', []).append({'src': str(mid), 't': time.time(), 'text': new, 'kind': r['kind'], 'again': True})
    import ytbot
    ytbot.edited(st, mid, new, api, chat)


def fates(st, log):
    """What became of the posts handed to Buffer, for TikTok and X together. One request asks about all of them; each answer is left in r['fate']."""
    now = time.time()
    going = [(mid, r) for box in ('tiktok', 'x') for mid, r in list(st.get(box, {}).items()) if r['status'] == 'sending' and r.get('post')]
    if not any(now >= r.get('look', 0) for _, r in going):
        return
    looked = st['buffer_looks'] = [t for t in st.get('buffer_looks', []) if t > now - 86400]
    if looked and (len(looked) >= LOOKS_24H or (len(looked) >= LOOKS_24H // 2 and now - looked[-1] < 5400)):
        return                   # a busy day: confirmations come later, posting itself is never held back
    looked.append(now)
    going = going[:25]
    try:
        found = ask('query(' + ' '.join(f'$p{i}: PostId!' for i in range(len(going))) + ') { ' + ' '.join(
            f'a{i}: post(input: {{id: $p{i}}}) {{ status externalLink error {{ message }} }}' for i in range(len(going))) + ' }', **{f'p{i}': r['post'] for i, (_, r) in enumerate(going)})
    except (Refused, requests.RequestException) as e:
        log('buffer status not read', type(e).__name__)
        found = {}
    for i, (mid, r) in enumerate(going):
        p = r['fate'] = found.get(f'a{i}') or {}
        r['looks'] = r.get('looks', 0) + 1
        r['look'] = now + LOOKS[min(r['looks'], len(LOOKS) - 1)]
        p.setdefault('status', '')
        if p['status'] not in ('sent', 'error') and now - r['posted'] > 1800 and r['looks'] > 1:
            p['status'] = 'unknown'


def follow(st, api, chat, log):
    """Tells her under each card whether TikTok published it."""
    fates(st, log)
    for mid, r in st.get('tiktok', {}).items():
        p = r.pop('fate', None) or {}
        if p.get('status') == 'sent':
            r['status'] = 'sent'
            label = live('✅ On TikTok', p.get('externalLink'), 'tt_done')
        elif p.get('status') == 'error':
            r['status'] = 'failed'
            label = one('⚠️ TikTok did not take it')
            through(r, api)('sendMessage', chat_id=chat, reply_to_message_id=num(mid), text='TikTok did not take this card: ' + str((p.get('error') or {}).get('message'))[:300])
        elif p.get('status') == 'unknown':
            r['status'] = 'uncertain'
            label = one('⚠️ Check TikTok: not confirmed')
        else:
            continue
        log('tiktok', mid, r['status'])
        through(r, api)('editMessageReplyMarkup', chat_id=chat, message_id=num(mid), reply_markup=label)


def shown_text(r):
    """The text under a card in her chat: exactly what Approve posts."""
    t = ('' if r.get('own') else '🎵 TikTok\n\n') + whole(r['text'], r['kind'])      # her own TikTok bot needs no label
    return t if len(t) <= 1000 else t[:999] + '…'


def refresh(st, api, chat, log):
    """A waiting card made before a change of the caption rules gets the new text, so she always approves what is posted."""
    for mid, r in list(st.get('tiktok', {}).items()):
        if r['status'] != 'draft' or (r.get('shown') == (new := shown_text(r)) and not r.get('both')):
            continue
        r.pop('both', None)      # its button still named YouTube, which has a bot of its own since 2027-01-01
        if not through(r, api)('editMessageCaption', chat_id=chat, message_id=num(mid), caption=new, reply_markup=DRAFT_KEYS)[1].get('ok'):
            log('tiktok text not refreshed', mid)
        r['shown'] = new         # one try only
        return


WITHDRAWN = ('t68',)      # owner 2027-01-01 «في غلطة قاتلة»: Darfur, with another channel's reporter; she posts the corrected video by hand


def tick(st, api, tok, chat, may_send, log):
    """Called every loop: follows cards on their way to TikTok, then sends the card of the next urgent draft, oldest first."""
    now = time.time()
    if not buffer_key():
        return
    box = st['tiktok'] = {k: r for k, r in st.get('tiktok', {}).items() if r['t'] > now - (2 if r['status'] in ('draft', 'rejected', 'replaced') else 7) * 86400}      # about 300 cards a day
    follow(st, api, chat, log)
    for m in WITHDRAWN:
        if box.get(m, {}).get('status') == 'draft':
            box[m]['status'] = 'replaced'
            through(box[m], api)('editMessageReplyMarkup', chat_id=chat, message_id=num(m), reply_markup=one('❌ Withdrawn, wrong text'))
            log('tiktok card withdrawn', m)
    old = next((m for m, v in box.items() if v['status'] == 'draft' and now - v['t'] < 86400 and risky(v['text'])), None)      # cards sent before these rules, one a round
    if old:
        box[old]['status'] = 'replaced'
        through(box[old], api)('editMessageReplyMarkup', chat_id=chat, message_id=num(old), reply_markup=one('⛔ Not for TikTok: ' + risky(box[old]['text'])))
        log('tiktok card held, already sent:', old, risky(box[old]['text']))
    refresh(st, api, chat, log)
    mid = next((m for m in HAND_NOW if m in box and box[m]['status'] == 'draft'), None)
    if mid and OWN['ok']:
        give(box[mid], through(box[mid], api), chat, num(mid), log)
    q = st['tiktok_queue'] = [i for i in st.get('tiktok_queue', []) if now - i['t'] < FRESH_S and (i.get('again') or not paused())]
    own = bool(own_token()) and OWN['ok'] is not False
    if not may_send or not q or now < st.get('tiktok_wait', 0) or (own and not OWN['ok']):      # its own bot is still being checked
        return
    item = next((i for i in q if i.get('again')), None) or min(q, key=lambda i: (not i.get('red'), i['t']))      # urgent news first, then the oldest
    why = risky(item['text'])
    if why:
        q.remove(item)
        return log('tiktok card held:', why, '|', card.clean_headline(item['text'])[:80])
    blob = render(item['kind'], item['text'], item['t'])
    if not blob:
        q.remove(item)
        log('tiktok card not drawn: the headline is too long', item['src'])
        return
    shown = shown_text({**item, 'own': own})
    clip = video(blob, item['kind'], log, {**item, 'when': item['t']})      # she hears it before she approves it (owner 2027-01-01 «where is the music??»)
    r = requests.post(f'https://api.telegram.org/bot{own_token() if own else tok}/' + ('sendVideo' if clip else 'sendPhoto'), timeout=60,
                      files={'video': ('GWN.mp4', clip, 'video/mp4')} if clip else {'photo': ('card.jpg', blob, 'image/jpeg')},
                      data={'chat_id': chat, 'caption': shown, 'reply_markup': DRAFT_KEYS, **({'width': W, 'height': H, 'duration': 10, 'supports_streaming': 'true'} if clip else {})})
    try:
        j = r.json()
    except ValueError:
        j = {}
    if not j.get('ok'):
        st['tiktok_wait'] = now + RETRY_S
        log('tiktok draft not sent', r.status_code, str(j.get('description'))[:80])
        return
    q.remove(item)
    mid = j['result']['message_id']
    box[('t' if own else '') + str(mid)] = {'status': 'draft', 't': now, 'src': item['src'], 'kind': item['kind'], 'text': item['text'], 'when': item['t'], 'shown': shown, **({'key': item['key']} if item.get('key') else {}),
                     **({'again': True} if item.get('again') else {}), **({'own': True} if own else {})}
    log('tiktok draft', mid, '|', item['text'].split('\n')[0][:70])


def patient(api, log):
    """Files for her to post by hand: a dropped connection is tried again (2027-01-01: two videos were lost that way). A second copy does no harm."""
    def call(method, **d):
        for n in range(3):
            try:
                return api(method, **d)
            except requests.RequestException as e:
                log('tiktok by hand, try', n + 1, method, type(e).__name__)
                if n == 2:
                    raise
                time.sleep(1 + 2 * n)
    return call


def hand_over(r, api, chat, mid, log, opens=None):
    """Past TikTok's limit she posts the card herself (owner 2027-01-01): the text, copied with a tap, then the video with its music.
    Without a video, the picture as a file, because Telegram shrinks photos. True when all of it arrived."""
    try:
        blob = render(r['kind'], r['text'], r['when'])
        if not blob:
            return False
        clip, api = video(blob, r['kind'], log, r), patient(api, log)
        ok = api('sendMessage', chat_id=chat, reply_to_message_id=mid, parse_mode='HTML', disable_web_page_preview='true', text=(
            '📲 Post this one by hand: it will not go out by itself.\n'
            + (f"TikTok's {LIMIT} automatic posts for 24 hours are used. The next place opens at {clock(opens)} New York time.\n" if opens else '') + '\n'
            f'Description (tap to copy):\n<pre>{html.escape(whole(r["text"], r["kind"]), quote=False)}</pre>'))[1].get('ok')
        if ok and clip:
            return bool(api('sendVideo', _files={'video': ('GWN.mp4', clip, 'video/mp4')}, chat_id=chat, reply_to_message_id=mid, width=W, height=H, duration=10,
                            supports_streaming='true', caption='Full-size video with its music: tap Share, then Save Video.')[1].get('ok'))
        return bool(ok and api('sendDocument', _files={'document': ('GWN.jpg', blob, 'image/jpeg')}, chat_id=chat, reply_to_message_id=mid,
                               caption='Full-size card: open it, tap Share, then Save Image.')[1].get('ok'))
    except Exception as e:
        log('tiktok by hand', type(e).__name__)
        return False


def give(r, api, chat, mid, log, opens=None):
    r['status'] = 'by_hand'      # for good, and before anything is sent: a card she may have posted herself never goes out through Buffer
    try:
        api('editMessageReplyMarkup', chat_id=chat, message_id=mid, reply_markup=HAND_KEYS)
    except requests.RequestException as e:
        log('tiktok button', type(e).__name__)
    done = hand_over(r, api, chat, mid, log, opens)
    log('tiktok by hand', mid, done)
    if not done:
        api('sendMessage', chat_id=chat, reply_to_message_id=mid, text='The card or its text did not arrive. Tap the button under the card to get them again.')


def click(q, st, api, sure, log, own=False):
    """The owner's tap under a card. desk.handle_click, or listener() for the cards' own bot, has already checked that it is her, in her chat."""
    api, sure = through({'own': own}, api), through({'own': own}, sure)
    m, what = q['message'], q['data']
    chat, mid = m['chat']['id'], m['message_id']
    say = lambda t: sure('answerCallbackQuery', callback_query_id=q['id'], text=t[:190])
    keys = lambda k: sure('editMessageReplyMarkup', chat_id=chat, message_id=mid, reply_markup=k)
    if what.startswith('tt_yt:'):        # an old button: YouTube was approved here until 2027-01-01
        return say('YouTube has its own bot now: @YoutubeGWNBOT')
    r = st.get('tiktok', {}).get(('t' if own else '') + str(mid))
    if what == 'tt_done' or not r:
        return say('' if what == 'tt_done' else 'This card is too old')
    by_hand = r['status'] == 'by_hand' and what in ('tt_hand', 'tt_ok')
    if r['status'] != 'draft' and not by_hand:
        return say({'rejected': 'Already rejected', 'replaced': 'A corrected card is below'}.get(r['status'], 'Already sent to TikTok'))
    if what == 'tt_no':
        r['status'] = 'rejected'
        keys(one('❌ Rejected')); return say('Rejected')
    if what != 'tt_ok' and not by_hand:
        return say('')
    why = risky(r['text'])
    if why:
        r['status'] = 'replaced'
        keys(one('⛔ Not for TikTok: ' + why)); return say('Not posted, TikTok may remove it: ' + why)
    opens = next_place(st['tiktok'].values(), LIMIT)
    if by_hand or opens:
        say(f'Automatic posts are used up until {clock(opens)} New York. Sending you the video and text to post by hand' if opens else 'Sending you the video and its text')
        return give(r, api, chat, mid, log, opens)
    say('Sending to TikTok. It shows there in a few minutes')
    keys(one('⏳ Sending…'))      # at once: the upload takes some seconds
    r['status'], r['posted'] = 'sending', time.time()
    clip = None
    try:
        blob = render(r['kind'], r['text'], r['when'])
        clip = video(blob, r['kind'], log, r) if blob else None
        res, info = (post_video(st, clip, whole(r['text'], r['kind'])) if clip else post(st, blob, *words(r['text'], r['kind'])) if blob
                     else ('refused', 'the card could not be drawn'))
    except Exception as e:       # never left on «sending» without a word
        res, info = 'uncertain', ''
        log('tiktok post', type(e).__name__)
    log('tiktok post', mid, res)
    if res == 'refused':         # the buttons stay, so she can try again
        r['status'] = 'draft'
        keys(DRAFT_KEYS)
        sure('sendMessage', chat_id=chat, reply_to_message_id=mid, text='Not posted to TikTok: ' + info)
    elif res == 'uncertain':
        r['status'] = 'uncertain'
        keys(one('⚠️ Check TikTok: not confirmed'))
    else:
        r['post'], r['look'] = info, time.time() + LOOKS[0]
        keys(one('⏳ TikTok is publishing it: up to 5 minutes'))


async def listener(st, stop_at, api, sure, owner, log, bot=None):
    """Long-polls the cards' own bot for the owner's taps, apart from NAYA's and X's listeners. A bot that another program
    already reads is never taken over: the cards then stay in the NAYA chat."""
    bot = bot or {'token': own_token, 'through': lambda a: through({'own': True}, a), 'state': OWN, 'offset': 'tg_offset_tt', 'prefix': 'tt_', 'click': click,
                  'label': 'tiktok', 'secret': 'TIKTOK_BOT_TOKEN', 'without': 'cards go to the NAYA chat', 'name': ''}
    if not bot['token']() or not buffer_key():
        return
    mine, state = bot['through'](api), bot['state']
    clashes = 0

    def unusable(why):
        state['ok'] = False
        log(bot['label'], 'bot not used,', bot['without'] + ':', why)

    while time.time() < stop_at:
        try:
            if not state['ok']:
                code, me = await asyncio.to_thread(mine, 'getMe')
                if code in (401, 404):
                    return unusable('Telegram refused ' + bot['secret'])
                if me.get('ok') and bot['name'] and str(me['result'].get('username')).lower() != bot['name'].lower():
                    return unusable(bot['secret'] + ' belongs to another bot, not @' + bot['name'])
                code, wh = await asyncio.to_thread(mine, 'getWebhookInfo')
                if (wh.get('result') or {}).get('url'):
                    return unusable('another program has a webhook on it')
                code, c = await asyncio.to_thread(mine, 'getChat', chat_id=owner)
                if code in (400, 403):
                    return unusable('the owner has not pressed Start in it')
                if not (me.get('ok') and wh.get('ok') and c.get('ok')):
                    await asyncio.sleep(5); continue
            code, j = await asyncio.to_thread(mine, 'getUpdates', offset=st.get(bot['offset'], 0), timeout=25 if state['ok'] else 0,
                                              allowed_updates=json.dumps(['callback_query'] + (['message'] if bot.get('said') else [])))
            if code == 409:      # the previous job may still be reading for a moment; a lasting clash is another program
                clashes += 1
                if clashes >= 6:
                    return unusable('another program reads its messages')
                await asyncio.sleep(20); continue
            if not j.get('ok'):
                await asyncio.sleep(5); continue
            clashes = 0
            if not state['ok']:
                state['ok'] = True
                log(bot['label'], 'bot ready', me['result'].get('username'))
            for u in j.get('result', []):
                st[bot['offset']] = u['update_id'] + 1
                q = u.get('callback_query') or {}
                chat = str(((q.get('message') or {}).get('chat') or {}).get('id'))
                if q and str((q.get('from') or {}).get('id')) == owner == chat and str(q.get('data')).startswith(bot['prefix']):
                    await asyncio.to_thread(bot['click'], q, st, api, sure, log, True)
                msg = u.get('message') or {}
                if bot.get('said') and msg.get('text') and str((msg.get('from') or {}).get('id')) == owner == str((msg.get('chat') or {}).get('id')):
                    await asyncio.to_thread(bot['said'], msg, st, api, log)
        except Exception as e:
            log(bot['label'], 'listener', type(e).__name__)
            await asyncio.sleep(5)
