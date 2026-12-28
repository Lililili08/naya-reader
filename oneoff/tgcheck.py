"""One-off: owner 2026-12-27 — whose news does Shajab (شعجب نيوز) relay? (public preview pages only)"""
import re, json, html, time, requests, collections
out = {}
for n in ['OSINTdefender', 'sentdefender', 'osintdefender_tg', 'TheIntelFrog', 'IntelFrog', 'theintelfrog_tg', 'SimplynewR', 'OSINTWatcher', 'IntelSky', 'intelslava', 'Faytuks', 'FaytuksNetwork', 'AuroraIntel', 'Global_Mil_Info', 'clashreport', 'War_Monitors']:
    fw, ments, pages, last = collections.Counter(), collections.Counter(), 0, None
    before = None
    for _ in range(1):
        r = requests.get(f'https://t.me/s/{n}' + (f'?before={before}' if before else ''), timeout=20, headers={'User-Agent': 'naya-reader (source check)'})
        ids = [int(i) for i in re.findall(rf'data-post="{n}/(\d+)"', r.text, re.I)]
        if not ids: break
        pages += 1
        for m in re.findall(r'tgme_widget_message_forwarded_from_name"[^>]*>(?:<span[^>]*>)?([^<]+)<', r.text): fw[html.unescape(m).strip()] += 1
        for m in re.findall(r'(?:المصدر|نقلا عن|نقلاً عن|عن)\s*[:：]?\s*([^<\n]{3,30})', html.unescape(r.text)): ments[m.strip()] += 1
        for m in re.findall(r'href="https://t\.me/([A-Za-z0-9_]{4,})', r.text): ments['@' + m] += 1
        d = re.findall(r'<time datetime="([^"]+)"', r.text); last = last or (d[-1] if d else None)
        before = min(ids); time.sleep(2)
    t = re.search(r'<meta property="og:title" content="([^"]*)"', requests.get(f'https://t.me/s/{n}', timeout=20).text)
    out[n] = {'title': html.unescape(t.group(1)) if t else None, 'pages': pages, 'last': last, 'forwarded': fw.most_common(25), 'mentions': ments.most_common(30)}
json.dump(out, open('tgcheck.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
# 1798437057
