"""YouTube Shorts for the owner's GWN channel (owner 2026-12-31 «now what about youtube»). No AI, no paid service.

It uploads the same 10-second video that goes to TikTok, through YouTube's own Data API, and only after her Approve.
Off unless the secrets YT_CLIENT_ID, YT_CLIENT_SECRET and YT_REFRESH_TOKEN are all set. They belong to a Google «Personal mode» app,
whose sign-in does not run out after 7 days. YouTube allows the app 100 uploads a day; the channel's own daily limit can be lower."""
import os
import re
import time

import requests

CHANNEL = 'UC9AzGadn2PNECwTU57SxT9w'      # the only channel this may post to
KEYS = ('YT_CLIENT_ID', 'YT_CLIENT_SECRET', 'YT_REFRESH_TOKEN')
WHY = {'uploadLimitExceeded': "YouTube's daily limit for this channel is used up. Try again tomorrow", 'quotaExceeded': "YouTube's daily limit for this app is used up. Try again tomorrow",
       'rateLimitExceeded': 'too many uploads at once. Try again in a few minutes', 'youtubeSignupRequired': 'this Google account has no YouTube channel',
       'forbidden': 'YouTube did not allow it. The sign-in may lack a permission'}
RENEW = 'the YouTube sign-in has ended. Make a new YT_REFRESH_TOKEN'
SIGN = {'token': '', 'until': 0, 'checked': False}


class Refused(Exception):
    """Nothing was uploaded, so another try is safe."""


def on():
    return all(os.environ.get(k, '').strip() for k in KEYS)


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
    cid, secret, refresh = (os.environ[k].strip() for k in KEYS)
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
