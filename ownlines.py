"""Removes another channel's own lines from a story (owner 2027-01-01 «في غلطة قاتلة»: a card ended with
«تفاصيل أكثر مع مراسلنا عبد الباقي العوض», as if the reporter were GWN's). Fixed rules, no AI, for every output."""
import re

OUR = r'(?:مراسل(?:نا|تنا|ينا|ونا|اتنا)|موفد(?:نا|تنا|ينا|ونا)|مندوب(?:نا|تنا)|كاميرتنا|كاميرا قناتنا)'
STAFF = r'(?:' + OUR + r'|(?:ال)?(?:مراسل|موفد|زميل)(?:ة)?)'
MORE = r'(?:(?:و?(?:ال)?تفاصيل|و?(?:ال)?مزيد)(?: أكثر| أوفى| أوسع| إضافية| كاملة| من التفاصيل)?)'
NAME = r'(?:\s+[^\s:،.]+){0,5}'
HARMED = r'(?:مقتل|استشهاد|إصابة|اعتقال|اغتيال|اختطاف|احتجاز|وفاة|استهداف|قتل|قتلت|يقتل|تقتل|أصابت|اعتقلت?|اعتقال|استشهد|استشهدت|أصيب|أصيبت|فقدان|الإفراج عن|تشييع|ننعى|نعي)'
LINE = [      # (pattern, replacement), tried on each line of the post
    # «… تفاصيل أكثر مع مراسلنا فلان», «… التفاصيل مع الزميل فلان», «… تفاصيل أكثر مع فلان»
    (re.compile(r'[\s،؛:.|–—-]*(?<!من )' + MORE + r'\s+(?:مع|من|يوافينا بها|ينقلها|ينقلها لنا|في تقرير)\s+(?:لنا\s+)?' + STAFF + r'\b.*$'), ''),
    (re.compile(r'[\s،؛:.|–—-]*(?<!من )(?:تفاصيل أكثر|تفاصيل أوفى|(?<!\w)التفاصيل الكاملة|(?<!\w)التفاصيل|(?<!\w)المزيد)\s+مع' + NAME + r'\s*[.…]?\s*$'), ''),
    (re.compile(r'[\s،؛:.|–—-]*(?:للمزيد من التفاصيل|للمزيد\s*[:|]|لمتابعة (?:التفاصيل|البث|التقرير|الخبر|المزيد)|لمشاهدة (?:الفيديو|التقرير|التفاصيل|البث)|تابعونا|تابعوا (?:التفاصيل|البث|قناة|قناتنا|التغطية)|'
                r'شاهدوا? (?:الفيديو|التقرير|التفاصيل|البث)|اشتركوا? (?:في|ب)|ترقبوا|يوافينا|(?:التفاصيل|المزيد) (?:في|عبر|على) (?:الرابط|الموقع|موقعنا|قناتنا|النشرة|الفيديو)|عبر الرابط).*$'), ''),
    (re.compile(r'^\s*المصدر\s*:\s*[^:]{2,40}$'), ''),
    # «مراسلنا بصعدة: …», «مراسلنا في غزة فلان: …», «مراسلنا: …»
    (re.compile(r'^(\W*)' + OUR + r'\s+ب(?!ال)([^\s:]{3,}(?:\s+[^\s:]+)?)\s*:\s*'), r'\1\2: '),
    (re.compile(r'^(\W*)' + OUR + r'\s+في\s+((?:(?:مدينة|محافظة|جنوب|شمال|شرق|غرب|شرقي|غربي|جنوبي|شمالي|قطاع|مخيم|بلدة)\s+){0,2}[^\s:]+)(?:\s+[^:]{2,30})?\s*:\s*'), r'\1\2: '),
    (re.compile(r'^(\W*)' + OUR + r'(?:\s+[^\s:]+){0,4}\s*:\s*'), r'\1'),
    (re.compile(r'^(\W*)(?:و?(?:أفادت?|ذكرت?|أكدت?|نقلت?)|قالت?)\s+' + OUR + r'\s+(?:في\s+|ب(?!أن))([^\s:]{3,})\s+(?:بأنّ?|أنّ?|إنّ?|عن)\s+'), r'\1\2: '),
    (re.compile(r'^(\W*)(?:و?(?:أفادت?|ذكرت?|أكدت?|نقلت?)|قالت?)\s+' + OUR + r'(?:\s+(?:في|ب)\s*[^\s:]+)?\s+(?:بأنّ?|أنّ?|إنّ?|عن)\s+'), r'\1'),
    (re.compile(r'[\s،(–—-]*(?:بحسب|وفق|وفقا ل|وفقاً ل|حسب|كما (?:أفادت?|ذكرت?|قالت?)|(?:ب)?حسب ما (?:أفادت?|ذكرت?|أورد)(?: به)?)\s*' + OUR + NAME + r'\s*[).]?\s*$'), ''),
    # «خاص لـ«القناة»: …», «… | خاص»
    (re.compile(r'^(\W*)(?:خاص|حصري)(?:\s+(?:لـ?|بـ?)\s*[«"]?[^:|»"]{2,25}[»"]?)?\s*[:|]\s*'), r'\1'),
    (re.compile(r'\s*[|–—(-]\s*(?:خاص|حصري)(?:\s+(?:لـ?|بـ?)\s*[«"]?[^:|»"]{2,25}[»"]?)?\s*\)?\s*$'), ''),
    # the reporter is the news: «مقتل مراسلنا فلان» -> «مقتل الصحفي فلان»
    (re.compile(r'(' + HARMED + r'\s+)(?:مراسلتنا|موفدتنا|مندوبتنا)(?!\w)'), r'\1الصحفية'),
    (re.compile(r'(' + HARMED + r'\s+)(?:مراسلنا|موفدنا|مندوبنا)(?!\w)'), r'\1الصحفي'),
]
LEFT = re.compile(r'(?<!\w)[وفبل]?' + OUR + r'(?!\w)')
MARK = re.compile(r'^(\s*(?:<b>)?\s*(?:🔴 عاجل \| |[🔴🌐🔵]\s*)?)')


def clean_line(line):
    mark = MARK.match(line).group(1)
    end = '</b>' if line.rstrip().endswith('</b>') else ''
    t = line[len(mark):].rstrip()
    t = t[:-4] if end else t
    was = t
    for rx, new in LINE:
        t = rx.sub(new, t)
    if t != was:
        t = re.sub(r'\s+', ' ', t).strip(' ،؛:|–—-')
    return mark + t + end if t else ''


def clean(text):
    """The story without the source's own lines. A text with none of them comes back unchanged."""
    lines = (text or '').split('\n')
    new = [clean_line(l) if l.strip() else l for l in lines]
    return text if new == lines else re.sub(r'\n{3,}', '\n\n', '\n'.join(new)).strip()


def problem(text):
    """Why a cleaned story still can't go out as it is, or ''. «قناة كذا: … مراسلنا» is somebody else's quote, and fine."""
    lines = [l for l in (text or '').split('\n') if l.strip()]
    for l in lines:
        m = LEFT.search(l)
        if m and not re.search(r'[^\s:]{3,}[^:]*:', l[:m.start()].replace('عاجل | ', '')):
            return "another channel's own reporter"
    head = MARK.sub('', lines[0]).replace('</b>', '') if lines else ''
    return '' if len(head.split()) >= 4 else 'nothing left of the headline'


def settle(text, urgent):
    """(text to send, why it is held). Regular news that can't be cleaned is held; urgent news always goes out."""
    new = clean(text)
    why = problem(new)
    if why and new == text and 'reporter' not in why:
        why = ''                 # a short headline of its own: nothing was taken out of it
    if why and urgent:
        return neutral(new if 'reporter' in why else text), ''
    return new, why


def neutral(text):
    """An urgent story is never lost: whatever the rules could not take out is at least no longer «ours»."""
    return LEFT.sub(lambda m: 'مراسل ميداني', text)
