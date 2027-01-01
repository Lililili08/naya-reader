"""YouTube Shorts for the owner's GWN channel (owner 2026-12-31 «now what about youtube»). No AI, no paid service.

It uploads the same 10-second video that goes to TikTok, through YouTube's own Data API, and only after her Approve.
Off unless the secrets YT_CLIENT_ID and YT_CLIENT_SECRET are set and she has signed in, with the button in the YouTube bot (ytbot.py) or YT_REFRESH_TOKEN. They belong to a Google «Personal mode» app,
whose sign-in does not run out after 7 days. YouTube allows the app 100 uploads a day; the channel's own daily limit can be lower."""
import base64
import hashlib
import os
import re
import time
from urllib.parse import unquote, urlencode

import requests

CHANNEL = 'UC9AzGadn2PNECwTU57SxT9w'      # the only channel this may post to
KEYS = ('YT_CLIENT_ID', 'YT_CLIENT_SECRET', 'YT_REFRESH_TOKEN')
WHY = {'uploadLimitExceeded': "YouTube's daily limit for this channel is used up. Try again tomorrow", 'quotaExceeded': "YouTube's daily limit for this app is used up. Try again tomorrow",
       'rateLimitExceeded': 'too many uploads at once. Try again in a few minutes', 'youtubeSignupRequired': 'this Google account has no YouTube channel',
       'forbidden': 'YouTube did not allow it. The sign-in may lack a permission'}
RENEW = 'YouTube is not connected. Tap Connect YouTube'
BACK = 'https://developers.google.com/oauthplayground'      # the return address her Google app allows
SCOPES = ('https://www.googleapis.com/auth/youtube.upload', 'https://www.googleapis.com/auth/youtube.readonly')
SAVED = {'refresh': ''}      # from the button; it goes before the secret
SIGN = {'token': '', 'until': 0, 'checked': False}


class Refused(Exception):
    """Nothing was uploaded, so another try is safe."""


def on():
    return app() and bool(refresh_key())


def app():
    return all(os.environ.get(k, '').strip() for k in KEYS[:2])


def refresh_key():
    return SAVED['refresh'] or os.environ.get(KEYS[2], '').strip()


def use(refresh):
    SAVED['refresh'] = refresh
    SIGN.update(token='', until=0, checked=False)


def link():
    """Google's own sign-in page. It gives back a code that works once, for a few minutes, and only together with the client secret."""
    return 'https://accounts.google.com/o/oauth2/v2/auth?' + urlencode({'client_id': os.environ[KEYS[0]].strip(), 'redirect_uri': BACK, 'response_type': 'code',
                                                                       'scope': ' '.join(SCOPES), 'access_type': 'offline', 'prompt': 'consent'})


def code_in(text):
    """The code in what she pasted: the whole address of the page, or the code alone."""
    m = re.search(r'(?:^|[\s?&]code=|\s)(4(?:/|%2F)[\w%.-]{15,})', text or '', re.I)
    return unquote(m.group(1)) if m else ''


def sign_in(code):
    """Exchanges the code. Returns the key to keep; raises Refused with a plain reason."""
    r = requests.post('https://oauth2.googleapis.com/token', timeout=30, data={'client_id': os.environ[KEYS[0]].strip(), 'client_secret': os.environ[KEYS[1]].strip(),
                                                                              'code': code, 'redirect_uri': BACK, 'grant_type': 'authorization_code'})
    j = r.json() if r.status_code in (200, 400, 401) else {}
    if 'access_token' not in j:
        raise Refused('the code is too old or was already used' if j.get('error') == 'invalid_grant' else f'Google answered {r.status_code}')
    if not set(SCOPES) <= set(j.get('scope', '').split()):
        raise Refused('both permissions are needed: on the Google page, tick both boxes')
    if not j.get('refresh_token'):
        raise Refused('Google did not give a lasting sign-in')
    old = SAVED['refresh']
    use(j['refresh_token'])
    try:
        check()
    except Refused:
        use(old)
        raise
    return j['refresh_token']


def box():
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b'gwn-youtube:' + os.environ[KEYS[1]].strip().encode()).digest()))


def lock(refresh):
    return box().encrypt(refresh.encode()).decode()


def unlock(text):
    m = re.search(r'gAAAA[\w=-]{60,}', text or '')
    try:
        return box().decrypt(m.group(0).encode()).decode() if m else ''
    except Exception:            # locked with an earlier client secret: she has to connect again
        return ''


def reason(r):
    """Why Google said no, as a short text without any key in it."""
    try:
        e = r.json().get('error') or {}
        code = ((e.get('errors') or [{}])[0]).get('reason') if isinstance(e, dict) else str(e)
    except (ValueError, AttributeError):
        code = ''
    return WHY.get(code) or f'YouTube answered {r.status_code} {re.sub("[^A-Za-z_]", "", code or "")[:40]}'.strip()


def token():
    if time.time() < SIGN['until']:
        return SIGN['token']
    cid, secret, refresh = os.environ[KEYS[0]].strip(), os.environ[KEYS[1]].strip(), refresh_key()
    if not refresh:
        raise Refused(RENEW)
    r = requests.post('https://oauth2.googleapis.com/token', timeout=30,
                      data={'client_id': cid, 'client_secret': secret, 'refresh_token': refresh, 'grant_type': 'refresh_token'})
    if r.status_code != 200:
        bad = 'invalid_grant' in r.text
        raise Refused(RENEW if bad else 'Google refused YT_CLIENT_ID or YT_CLIENT_SECRET' if r.status_code in (400, 401) else f'Google answered {r.status_code}')
    j = r.json()
    SIGN.update(token=j['access_token'], until=time.time() + int(j.get('expires_in', 3600)) - 120)
    return SIGN['token']


def check():
    """The sign-in must belong to the GWN channel. Any other channel of hers is never used."""
    if SIGN['checked']:
        return
    r = requests.get('https://www.googleapis.com/youtube/v3/channels', params={'part': 'id', 'mine': 'true'}, headers={'Authorization': 'Bearer ' + token()}, timeout=30)
    if r.status_code != 200:
        raise Refused(reason(r))
    if CHANNEL not in [c.get('id') for c in r.json().get('items', [])]:
        raise Refused('the YouTube sign-in is for another channel, not GWN. Sign in again and choose GWN')
    SIGN['checked'] = True


def title(head):
    """At most 100 characters, cut at a word. YouTube refuses < and >."""
    head = re.sub('[<>]', '', head).strip()
    return head if len(head) <= 100 else head[:99].rsplit(' ', 1)[0] + '…'


def upload(clip, head, text, tags, privacy='public'):
    """Returns ('sent', video id), ('refused', why: nothing was uploaded) or ('uncertain', ''), which is never tried again, so nothing goes up twice."""
    try:
        check()
        r = requests.post('https://www.googleapis.com/upload/youtube/v3/videos', params={'uploadType': 'resumable', 'part': 'snippet,status'}, timeout=30,
                          headers={'Authorization': 'Bearer ' + token(), 'X-Upload-Content-Length': str(len(clip)), 'X-Upload-Content-Type': 'video/mp4'},
                          json={'snippet': {'title': title(head), 'description': re.sub('[<>]', '', text)[:4500], 'tags': [t.lstrip('#').replace('_', ' ') for t in tags],
                                            'categoryId': '25', 'defaultLanguage': 'ar', 'defaultAudioLanguage': 'ar'},      # 25: News & Politics
                                'status': {'privacyStatus': privacy, 'selfDeclaredMadeForKids': False}})
        if r.status_code != 200 or not r.headers.get('Location'):
            raise Refused(reason(r))
    except Refused as e:
        return 'refused', str(e)
    except (requests.RequestException, ValueError, KeyError) as e:
        return 'refused', 'no connection to YouTube (' + type(e).__name__ + ')'
    try:
        u = requests.put(r.headers['Location'], data=clip, timeout=180, headers={'Authorization': 'Bearer ' + token(), 'Content-Type': 'video/mp4'})
        if u.status_code in (200, 201) and u.json().get('id'):
            return 'sent', u.json()['id']
        if 400 <= u.status_code < 500:
            return 'refused', reason(u)
    except (requests.RequestException, ValueError, Refused):
        pass
    return 'uncertain', ''
