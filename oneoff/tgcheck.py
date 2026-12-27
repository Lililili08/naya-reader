"""One-off: owner 2026-12-26 «اليمن ركز على الطرفين» — check which Yemeni Telegram channels exist (public preview page only)."""
import re, json, html, requests
names = ['ALYEMENnet', 'sabanews', 'SabaNewsAgency', 'sabanew', 'sabaye', 'almasirahnews', 'almasirah_net', 'masirahtv', 'Almasirah', 'AlMasirahNet',
         'yemenmonitor', 'AdenAlghad', 'southernpress', 'stc_media', 'YemenShabab', 'hadathyemen', 'alyamaniah', 'yementv', 'YemenNews', 'BabalMandab', 'Ansarollah_news', 'ansarollah']
out = {}
for n in names:
    try:
        r = requests.get(f'https://t.me/s/{n}', timeout=20, headers={'User-Agent': 'naya-reader (source check)'})
        t = re.search(r'<meta property="og:title" content="([^"]*)"', r.text)
        d = re.findall(r'<time datetime="([^"]+)"', r.text)
        subs = re.search(r'tgme_header_counter">([^<]+)<', r.text)
        out[n] = {'title': html.unescape(t.group(1)) if t else None, 'posts': len(d), 'last': d[-1] if d else None, 'subs': subs.group(1) if subs else None}
    except Exception as e:
        out[n] = {'err': str(e)[:80]}
json.dump(out, open('tgcheck.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
