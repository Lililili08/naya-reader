"""Read-only reachability check of candidate news feeds from GitHub's servers. Publishes nothing."""
import json, re, requests, feedparser, datetime as dt
out = []
for line in open('probe/urls.txt', encoding='utf-8'):
    if '|' not in line: continue
    name, url = line.strip().split('|', 1)
    try:
        r = requests.get(url, timeout=20, headers={'User-Agent': 'Mozilla/5.0 (NAYA news reader)'})
        f = feedparser.parse(r.content)
        newest = ''
        if f.entries:
            t = f.entries[0].get('published_parsed') or f.entries[0].get('updated_parsed')
            newest = dt.datetime(*t[:6]).isoformat() if t else ''
        sample = ' || '.join(e.get('title', '')[:80] for e in f.entries[:2]) or re.sub(r'\s+', ' ', r.text[:120])
        out.append({'name': name, 'url': url, 'http': r.status_code, 'items': len(f.entries), 'newest_utc': newest, 'sample': sample})
    except Exception as e:
        out.append({'name': name, 'url': url, 'error': type(e).__name__})
json.dump(out, open('probe/results.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
