"""One-off: owner 2026-12-26 — which posts on her own channel @GlobeWireNews get the most views (public t.me/s preview)."""
import re, json, time, html, requests
posts, before = {}, None
for _ in range(40):
    url = 'https://t.me/s/GlobeWireNews' + (f'?before={before}' if before else '')
    r = requests.get(url, timeout=30, headers={'User-Agent': 'naya-reader (owner channel stats)'})
    blocks = re.split(r'<div class="tgme_widget_message_wrap', r.text)[1:]
    ids = []
    for b in blocks:
        m = re.search(r'data-post="GlobeWireNews/(\d+)"', b)
        if not m: continue
        pid = int(m.group(1)); ids.append(pid)
        v = re.search(r'tgme_widget_message_views">([^<]+)<', b)
        t = re.search(r'<time datetime="([^"]+)"', b)
        tx = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', b, re.S)
        text = html.unescape(re.sub(r'<br/?>', '\n', re.sub(r'<(?!br)[^>]+>', '', tx.group(1)))) if tx else ''
        media = 'video' if 'tgme_widget_message_video' in b else ('photo' if 'tgme_widget_message_photo' in b else 'text')
        val = (v.group(1).strip() if v else '0')
        n = float(val[:-1]) * (1000 if val.endswith('K') else 1e6) if val[-1:] in 'KM' else float(val or 0)
        posts[pid] = {'id': pid, 'views': int(n), 'date': t.group(1) if t else '', 'media': media, 'text': text[:400]}
    if not ids: break
    before = min(ids)
    time.sleep(2)
json.dump(sorted(posts.values(), key=lambda p: p['id']), open('views.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print(len(posts))
# rerun 1798399395
