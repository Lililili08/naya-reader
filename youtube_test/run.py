"""Silent YouTube test: check | deploy | export | remove. Free plans only; no key, token or video title is ever printed."""
import datetime as dt, hashlib, json, os, sys, time, requests
HERE = os.path.dirname(os.path.abspath(__file__))
CONF = json.load(open(os.path.join(HERE, 'channels.json'), encoding='utf-8'))
NAME = 'naya-youtube'
YT = 'https://www.googleapis.com/youtube/v3/'
env = lambda k: os.environ.get(k, '').strip()


def account():
    """The Account ID secret, or the one account the key can open."""
    if not env('CLOUDFLARE_ACCOUNT_ID'):
        r = requests.get('https://api.cloudflare.com/client/v4/accounts', timeout=20, headers={'Authorization': 'Bearer ' + env('CLOUDFLARE_API_TOKEN')})
        found = (r.json().get('result') or []) if r.status_code == 200 else []
        if len(found) != 1:
            sys.exit(f'Cloudflare account not found from the key: HTTP {r.status_code}, {len(found)} accounts')
        os.environ['CLOUDFLARE_ACCOUNT_ID'] = found[0]['id']
        print('::add-mask::' + found[0]['id'])
    return env('CLOUDFLARE_ACCOUNT_ID')


def cf(method, path, ok404=False, **kw):
    for wait in (20, 60, 120, 120, 0):      # Cloudflare allows 1,200 calls in 5 minutes
        r = requests.request(method, f'https://api.cloudflare.com/client/v4/accounts/{account()}/{path}', timeout=30,
                             headers={'Authorization': 'Bearer ' + env('CLOUDFLARE_API_TOKEN')}, **kw)
        if r.status_code != 429 or not wait:
            break
        time.sleep(wait)
    if r.status_code == 404 and ok404:
        return None
    if r.status_code >= 300:
        try:
            codes = [(e.get('code'), str(e.get('message'))[:160]) for e in r.json().get('errors', [])]
        except ValueError:
            codes = []
        sys.exit(f'Cloudflare {method} {"/".join(path.split("?")[0].split("/")[:2])}: HTTP {r.status_code} {codes}')
    return r


def namespace(create=False):
    for n in cf('GET', 'storage/kv/namespaces?per_page=100').json()['result']:
        if n['title'] == NAME:
            return n['id']
    return cf('POST', 'storage/kv/namespaces', json={'title': NAME}).json()['result']['id'] if create else None


def channel(q):
    r = requests.get(YT + 'channels', timeout=20, params={**q, 'part': 'snippet,statistics,contentDetails', 'key': env('YOUTUBE_KEY')})
    if r.status_code != 200:
        sys.exit(f'YouTube API: HTTP {r.status_code}')
    return next(iter(r.json().get('items') or []), None)


def check():
    for k in ('YOUTUBE_KEY', 'CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_ACCOUNT_ID'):
        print(k, 'present' if env(k) else 'MISSING')
    if env('YOUTUBE_KEY'):
        for c in CONF['channels']:
            for h in c['handles']:
                i = channel({'forHandle': h})
                print(c['name'], '|', h, '|', i and (i['id'], i['snippet']['title'], i['snippet'].get('customUrl'), 'subs', i['statistics'].get('subscriberCount'), 'videos', i['statistics'].get('videoCount')))
    if env('CLOUDFLARE_API_TOKEN'):
        namespace(create=True)
        print('Cloudflare storage ready')


def deploy():
    ns = namespace(create=True)
    chans = []
    for c in CONF['channels']:
        if not c.get('id'):
            sys.exit('no confirmed channel id: ' + c['name'])
        i = channel({'id': c['id']})
        chans.append({'name': c['name'], 'id': c['id'], 'uploads': i['contentDetails']['relatedPlaylists']['uploads']})
    r = cf('GET', 'workers/subdomain', ok404=True)
    sub = r and (r.json().get('result') or {}).get('subdomain')
    if not sub:
        sub = 'naya-' + hashlib.sha256(account().encode()).hexdigest()[:10]
        cf('PUT', 'workers/subdomain', json={'subdomain': sub})
    start = dt.datetime.fromisoformat(CONF['start']).timestamp()
    var = {'CHANNELS': json.dumps(chans), 'START': str(int(start * 1000)), 'END': str(int((start + CONF['days'] * 86400) * 1000)), 'CALLBACK': f'https://{NAME}.{sub}.workers.dev/'}
    sec = {'YOUTUBE_KEY': env('YOUTUBE_KEY'), 'HUB_SECRET': hashlib.sha256(('naya-youtube:' + env('CLOUDFLARE_API_TOKEN')).encode()).hexdigest()}
    meta = {'main_module': 'worker.js', 'compatibility_date': '2026-12-01', 'bindings': [{'type': 'kv_namespace', 'name': 'KV', 'namespace_id': ns}]
            + [{'type': 'plain_text', 'name': k, 'text': v} for k, v in var.items()] + [{'type': 'secret_text', 'name': k, 'text': v} for k, v in sec.items()]}
    cf('PUT', f'workers/scripts/{NAME}', files={'metadata': (None, json.dumps(meta), 'application/json'),
                                              'worker.js': ('worker.js', open(os.path.join(HERE, 'worker.js'), encoding='utf-8').read(), 'application/javascript+module')})
    cf('POST', f'workers/scripts/{NAME}/subdomain', json={'enabled': True})
    cf('PUT', f'workers/scripts/{NAME}/schedules', json=[{'cron': '*/15 * * * *'}])
    print('deployed;', len(chans), 'channels; from', CONF['start'], 'for', CONF['days'], 'days')


def export():
    ns, out, cur = namespace(), {}, ''
    while True:
        r = cf('GET', f'storage/kv/namespaces/{ns}/keys?limit=1000' + (f'&cursor={cur}' if cur else '')).json()
        for k in r['result']:
            out[k['name']] = cf('GET', f'storage/kv/namespaces/{ns}/values/{k["name"]}').json()
        cur = (r.get('result_info') or {}).get('cursor')
        if not cur:
            break
    json.dump(out, open('/tmp/youtube-test.json', 'w', encoding='utf-8'), ensure_ascii=False)
    print({p: sum(k.startswith(p) for k in out) for p in ('n:', 'd:', 'h:')}, 'subscribed', (out.get('state') or {}).get('subscribed'))


def remove():
    cf('DELETE', f'workers/scripts/{NAME}?force=true', ok404=True)
    ns = namespace()
    if ns:
        cf('DELETE', f'storage/kv/namespaces/{ns}')
    print('removed')


{'check': check, 'deploy': deploy, 'export': export, 'remove': remove}[sys.argv[1]]()
