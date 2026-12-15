"""Read-only reachability check of candidate news feeds from GitHub's servers. Publishes nothing."""
import json, re, time, requests, feedparser, datetime as dt
out = []
for line in open('probe/urls.txt', encoding='utf-8'):
    if '|' not in line: continue
    name, url = line.strip().split('|', 1)
    time.sleep(8)   # polite pacing (GDELT asks for at most one request every 5 seconds)
    try:
        r = requests.get(url, timeout=20, headers={'User-Agent': 'Mozilla/5.0 (NAYA news reader)'})
        f = feedparser.parse(r.content)
        newest = ''
        if f.entries:
            t = f.entries[0].get('published_parsed') or f.entries[0].get('updated_parsed')
            newest = dt.datetime(*t[:6]).isoformat() if t else ''
        sample = ' || '.join(e.get('title', '')[:90] for e in f.entries[:3]) or re.sub(r'\s+', ' ', r.text[:3000])
        ages = []
        now = dt.datetime.utcnow()
        for e in f.entries:
            t = e.get('published_parsed') or e.get('updated_parsed')
            if t: ages.append((now - dt.datetime(*t[:6])).total_seconds() / 60)
        out.append({'name': name, 'url': url, 'http': r.status_code, 'items': len(f.entries), 'newest_utc': newest,
                    'min_age_min': round(min(ages)) if ages else None, 'under_60min': sum(1 for a in ages if a <= 60),
                    'src_tags': list({(e.get('source') or {}).get('href', '') for e in f.entries[:5]}), 'sample': sample})
    except Exception as e:
        out.append({'name': name, 'url': url, 'error': type(e).__name__})
json.dump(out, open('probe/results.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
