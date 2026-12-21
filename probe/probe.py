"""Read-only reachability check of candidate news feeds from GitHub's servers. Publishes nothing."""
import json, re, time, requests, feedparser, datetime as dt, urllib.robotparser as rp, urllib.parse as up
ROB = {}
def robots_ok(url):
    host = up.urlsplit(url); base = f'{host.scheme}://{host.netloc}'
    if base not in ROB:
        p = rp.RobotFileParser()
        try:
            r = requests.get(base + '/robots.txt', timeout=15, headers={'User-Agent': 'NAYA-news-monitor/1.0'})
            p.parse(r.text.splitlines() if r.status_code == 200 else [])
        except Exception:
            p.parse([])
        ROB[base] = p
    return ROB[base].can_fetch('NAYA-news-monitor', url)
out = []
for line in open('probe/urls.txt', encoding='utf-8'):
    if '|' not in line: continue
    name, url = line.strip().split('|', 1)
    time.sleep(3)   # polite pacing; candidates are on different hosts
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
        if name.startswith('RAW'):
            open('probe/raw_' + re.sub(r'\W+', '_', name) + '.html', 'w', encoding='utf-8').write(r.text)
        out.append({'name': name, 'url': url, 'robots_ok': robots_ok(url), 'http': r.status_code, 'items': len(f.entries), 'newest_utc': newest,
                    'min_age_min': round(min(ages)) if ages else None, 'under_60min': sum(1 for a in ages if a <= 60),
                    'src_tags': list({(e.get('source') or {}).get('href', '') for e in f.entries[:5]}), 'sample': sample})
    except Exception as e:
        out.append({'name': name, 'url': url, 'error': type(e).__name__})
json.dump(out, open('probe/results.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
