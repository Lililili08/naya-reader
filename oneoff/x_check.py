"""Read-only check of the X drafts bot (@TeleXBridge_bot). Sends nothing and prints no secret."""
import os, requests

tok = os.environ.get('X_BOT_TOKEN', '').strip()


def note(*a):
    print('::notice::' + ' '.join(str(x) for x in a), flush=True)


def api(method, **data):
    try:
        return requests.post(f'https://api.telegram.org/bot{tok}/{method}', data=data, timeout=20).json()
    except Exception as e:
        return {'ok': False, 'description': type(e).__name__}


note('secret present', bool(tok), '| same as NAYA bot', tok == os.environ['TELEGRAM_BOT_TOKEN'].strip(),
     '| same as Zeteo bot', tok == os.environ.get('ZETEO_BOT_TOKEN', '').strip())
if tok:
    me = api('getMe')
    note('getMe', me.get('ok'), (me.get('result') or {}).get('username'), me.get('description', ''))
    wh = api('getWebhookInfo').get('result') or {}
    url = wh.get('url') or ''
    note('webhook set', bool(url), url.split('/')[2] if url.count('/') >= 2 else '', '| waiting updates', wh.get('pending_update_count'))
    chat = api('getChat', chat_id=os.environ['TELEGRAM_CHAT_ID'].strip())
    note('owner chat reachable (Start pressed)', chat.get('ok'), (chat.get('result') or {}).get('type'), chat.get('description', ''))
    if not url:
        for i in range(2):   # another program polling this bot answers with a conflict
            up = api('getUpdates', timeout=8, limit=1)
            note('getUpdates', i + 1, up.get('ok'), up.get('error_code', ''), str(up.get('description', ''))[:80])
