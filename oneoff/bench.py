"""One-off: does the photo check spot the Safa logo, and leave other photos alone? The caption is each post's own text."""
import re, json, html, requests, io
src = open('desk.py', encoding='utf-8').read()
i = src.rindex('asyncio.run(main())'); src = src[:src.rindex('try:', 0, i)]
g = {'__name__': 'desk'}; exec(compile(src, 'desk.py', 'exec'), g)
out = []
for ch, n in (('SafaPs', 7), ('lebanondebate', 4), ('almanarnews', 3), ('alakhbar_news', 2), ('Zeteobot', 4), ('N12_news_Israel', 3), ('almasirahnews', 3), ('BBCPersian', 3)):
    h = requests.get(f'https://t.me/s/{ch}', timeout=30, headers={'user-agent': 'Mozilla/5.0'}).text; k = 0
    for b in reversed(h.split('tgme_widget_message_wrap')[1:]):
        m = re.search(r'message_photo_wrap[^>]*?url\(\'(https[^\']+)', b); t = re.search(r'message_text[^>]*>(.*?)</div>', b, re.S); l = re.search(r'data-post="([^"]+)', b)
        if not (m and t) or k >= n: continue
        k += 1; txt = html.unescape(re.sub('<[^>]+>', ' ', t[1]))[:400]
        try:
            d = requests.get(m[1], timeout=30).content
            out.append([l[1], g['photo_fits'](d, txt), len(d), txt[:90], m[1]])
        except Exception as e: out.append([l[1], repr(e)[:80], 0, '', ''])
json.dump({'out': out, 'usage': g['USAGE']}, open('oneoff/bench.json', 'w', encoding='utf-8'), ensure_ascii=False)
