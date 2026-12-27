"""One-off: owner 2026-12-27 — check the @Zeteobot key works and whether another program is already using the bot. Prints no key."""
import os, json, requests
tok = os.environ.get('ZETEO_BOT_TOKEN', '').strip()
out = {}
if not tok:
    out['error'] = 'secret missing'
else:
    api = lambda m, **d: requests.post(f'https://api.telegram.org/bot{tok}/{m}', data=d, timeout=30).json()
    me = api('getMe'); out['getMe_ok'] = me.get('ok'); out['username'] = (me.get('result') or {}).get('username'); out['name'] = (me.get('result') or {}).get('first_name')
    wh = (api('getWebhookInfo').get('result') or {})
    u = wh.get('url') or ''
    out['webhook_host'] = u.split('/')[2] if u.count('/') >= 2 else ''   # host only, never the full URL
    out['webhook_pending'] = wh.get('pending_update_count'); out['webhook_last_error'] = wh.get('last_error_message')
    if not u:
        g = api('getUpdates', timeout=0, limit=1)
        out['getUpdates'] = 'ok' if g.get('ok') else (g.get('description') or '')[:80]
    me_id = (me.get('result') or {}).get('id')
    cm = api('getChatMember', chat_id='@GlobeWireNews', user_id=me_id)
    r = cm.get('result') or {}
    out['channel_status'] = r.get('status') if cm.get('ok') else (cm.get('description') or '')[:80]
    out['can_post'] = r.get('can_post_messages')
    owner = os.environ.get('TELEGRAM_CHAT_ID', '').strip()
    ca = api('sendChatAction', chat_id=owner, action='typing')   # harmless: shows "typing" only; fails if the owner never pressed Start
    out['owner_chat_ok'] = ca.get('ok'); out['owner_chat_note'] = '' if ca.get('ok') else (ca.get('description') or '')[:80]
json.dump(out, open('zeteo.json', 'w'), indent=1)
print(json.dumps(out))
