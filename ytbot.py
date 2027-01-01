"""The YouTube cards' own bot, @YoutubeGWNBOT (owner 2027-01-01 «i dont want to mix youtube with tiktok so i created a new bot»). No AI.

It gets the same video cards as the TikTok bot, at the same hours, but has its own Approve and Reject: neither bot affects the other.
Approve here uploads the video as a Short (shorts.py) and nothing else. Without the secret YOUTUBE_BOT_TOKEN nothing here runs,
and YouTube cards are never sent to another bot instead."""
import asyncio
import json
import os
import re
import time

import requests

import shorts
import tiktok

NAME = 'YoutubeGWNBOT'      # the only bot this may use
OWN = {'ok': None}          # None = not checked yet in this run, True = in use, False = unusable
KEYS = tiktok.key(('✅ Approve for YouTube', 'yt_ok'), ('❌ Reject', 'yt_no'))
MISSED = ('t53', 't54')     # approved for YouTube in the TikTok bot, but the sign-in did not work then: offered here once
STUCK_S = 900


def token():
    return os.environ.get('YOUTUBE_BOT_TOKEN', '').strip()


def through(api):
    return lambda m, **d: api(m, _tok=token(), **d)


def offer(st, item):
    """The same card that was just queued for TikTok (tiktok.offer has already left out repeats and weak stories)."""
    if token():
        st['youtube_queue'] = [i for i in st.get('youtube_queue', []) if i['src'] != item['src']] + [dict(item)]


def edited(st, mid, new, api, chat):
    """She corrected the post in NAYA: a waiting card is withdrawn and drawn again with her words."""
    if not token():
        return
    for i in st.get('youtube_queue', []):
        if i['src'] == str(mid):
            i['text'] = new
    for n, r in list(st.get('youtube', {}).items()):
        if r['src'] == str(mid) and r['status'] == 'draft':
            r['status'] = 'replaced'
            through(api)('editMessageReplyMarkup', chat_id=chat, message_id=int(n), reply_markup=tiktok.key(('🔄 Corrected card below', 'yt_done')))
            st.setdefault('youtube_queue', []).append({'src': str(mid), 't': time.time(), 'text': new, 'kind': r['kind'], 'again': True})


def tick(st, api, chat, may_send, log):
    """Called every loop: sends the next waiting card, urgent news first."""
    now = time.time()
    if not token():
        return
    box = st['youtube'] = {k: r for k, r in st.get('youtube', {}).items() if r['t'] > now - (2 if r['status'] in ('draft', 'rejected', 'replaced') else 7) * 86400}
    for n, r in box.items():
        if r['status'] == 'sending' and now - r.get('posted', 0) > STUCK_S:      # the job ended in the middle of an upload
            r['status'] = 'uncertain'
            through(api)('editMessageReplyMarkup', chat_id=chat, message_id=int(n), reply_markup=tiktok.key(('⚠️ Check YouTube: not confirmed', 'yt_done')))
    q = st['youtube_queue'] = [i for i in st.get('youtube_queue', []) if i.get('missed') or now - i['t'] < tiktok.FRESH_S]
    if not OWN['ok']:
        return
    if not st.get('youtube_missed'):
        st['youtube_missed'] = True
        for k in MISSED:
            r = st.get('tiktok', {}).get(k)
            if r and (r.get('yt') or {}).get('status') == 'refused':
                q.append({'src': r['src'], 't': now, 'when': r['when'], 'text': r['text'], 'kind': r['kind'], 'missed': True})
    ready = [i for i in q if may_send or i.get('missed')]
    if not ready or now < st.get('youtube_wait', 0):
        return
    item = next((i for i in ready if i.get('again') or i.get('missed')), None) or min(ready, key=lambda i: (not i.get('red'), i['t']))
    when = item.get('when', item['t'])
    blob = tiktok.render(item['kind'], item['text'], when)
    clip = tiktok.video(blob, item['kind'], log, {**item, 'when': when}) if blob else None
    if not blob:
        q.remove(item)
        return log('youtube card not drawn: the headline is too long', item['src'])
    if not clip:
        st['youtube_wait'] = now + tiktok.RETRY_S
        return
    shown = tiktok.whole(item['text'], item['kind'])
    r = requests.post(f'https://api.telegram.org/bot{token()}/sendVideo', timeout=60, files={'video': ('GWN.mp4', clip, 'video/mp4')},
                      data={'chat_id': chat, 'caption': shown if len(shown) <= 1000 else shown[:999] + '…', 'reply_markup': KEYS,
                            'width': tiktok.W, 'height': tiktok.H, 'duration': 10, 'supports_streaming': 'true'})
    try:
        j = r.json()
    except ValueError:
        j = {}
    if not j.get('ok'):
        st['youtube_wait'] = now + tiktok.RETRY_S
        return log('youtube draft not sent', r.status_code, str(j.get('description'))[:80])
    q.remove(item)
    mid = j['result']['message_id']
    box[str(mid)] = {'status': 'draft', 't': now, 'src': item['src'], 'kind': item['kind'], 'text': item['text'], 'when': when}
    log('youtube draft', mid, '|', item['text'].split('\n')[0][:70])


def click(q, st, api, sure, log, own=True):
    """The owner's tap in this bot; the listener has already checked that it is her. A video never goes up twice:
    only a clear refusal, when nothing was uploaded, puts the card back to waiting."""
    sure = through(sure)
    m, what = q['message'], q['data']
    chat, mid = m['chat']['id'], m['message_id']
    say = lambda t: sure('answerCallbackQuery', callback_query_id=q['id'], text=t[:190])
    keys = lambda k: sure('editMessageReplyMarkup', chat_id=chat, message_id=mid, reply_markup=k)
    r = st.get('youtube', {}).get(str(mid))
    if what == 'yt_done' or not r:
        return say('' if what == 'yt_done' else 'This card is too old')
    if r['status'] != 'draft':
        return say({'rejected': 'Already rejected', 'replaced': 'A corrected card is below'}.get(r['status'], 'Already sent to YouTube'))
    if what == 'yt_no':
        r['status'] = 'rejected'
        keys(tiktok.key(('❌ Rejected', 'yt_done')))
        return say('Rejected')
    if what != 'yt_ok':
        return say('')
    r['status'], r['posted'] = 'sending', time.time()
    say('Sending to YouTube')
    keys(tiktok.key(('⏳ Sending…', 'yt_done')))
    try:
        if not shorts.on():
            res, info = 'refused', 'the YouTube sign-in is not set up yet'
        else:
            blob = tiktok.render(r['kind'], r['text'], r['when'])
            clip = tiktok.video(blob, r['kind'], log, r) if blob else None
            text = tiktok.whole(r['text'], r['kind'])
            res, info = shorts.upload(clip, tiktok.parts(r['text'])[0], text, re.findall(r'#\S+', text.split('\n')[-1])) if clip else ('refused', 'the video could not be made')
    except Exception as e:
        res, info = 'uncertain', ''
        log('youtube', type(e).__name__)
    log('youtube', mid, res, info)
    if res == 'refused':
        r['status'] = 'draft'
        keys(KEYS)
        sure('sendMessage', chat_id=chat, reply_to_message_id=mid, text='Not posted to YouTube: ' + info + '.\n\nThe card is still waiting, so you can tap Approve again.')
    elif res == 'sent':
        r['status'], r['id'] = 'sent', info
        keys(tiktok.live('✅ On YouTube', 'https://www.youtube.com/shorts/' + info, 'yt_done'))
    else:
        r['status'] = 'uncertain'
        keys(tiktok.key(('⚠️ Check YouTube: not confirmed', 'yt_done')))


async def listener(st, stop_at, api, sure, owner, log):
    if token():
        await tiktok.listener(st, stop_at, api, sure, owner, log, bot={'token': token, 'through': through, 'state': OWN, 'offset': 'tg_offset_yt', 'prefix': 'yt_', 'click': click,
                                                                      'label': 'youtube', 'secret': 'YOUTUBE_BOT_TOKEN', 'without': 'no YouTube cards are sent', 'name': NAME})
