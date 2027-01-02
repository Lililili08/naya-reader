"""Anonymous audience polls (owner 2026-12-31 «استفتاءات بقالب حلو وpoll ما يبين مين اللي صوت»). No AI.

polls.json holds the questions, each with a ready card in polls_media/. One question at a time goes to the owner's private chat as a
real poll; only her Approve publishes it to the channel. After a day the bot closes it and sends her the result as another draft.
This repository is public: only vote totals are kept, never a voter (Telegram does not tell the bot who voted in an anonymous poll)."""
import datetime as dt
import html
import json
import os
import time

import requests
from zoneinfo import ZoneInfo

NY = ZoneInfo('America/New_York')

HERE = os.path.dirname(os.path.abspath(__file__))
OPEN_S = 24 * 3600        # how long voting stays open
# owner 2027-01-02 «المفروض ليليا الساعة 11:55»: a new question every night at 11:55 PM New York; until 2 AM only if the desk was restarting then
RETRY_S = 600             # after a failure
TITLE = 'سؤال الساعة'      # owner 2026-12-31 «يا بطاقة يا كتابة»: the question and its note stand on the card only
FORM = 2                  # the look of a draft; one in an older look is offered again in the new one


def night_of(t):
    """The night a moment belongs to: 11:55 PM and the two hours after midnight count as the evening's date."""
    return (dt.datetime.fromtimestamp(t, NY) - dt.timedelta(hours=2)).date()


def due(t=None):
    now = dt.datetime.fromtimestamp(t or time.time(), NY)
    return now.hour < 2 or (now.hour == 23 and now.minute >= 55)


key = lambda *rows: json.dumps({'inline_keyboard': [[{'text': t, 'callback_data': d} for t, d in row] for row in rows]})
# drafts sent by hand when the owner asked for one at once («ابعتلي استفتاء بليز», 2027-01-01): question id -> (message id in her chat, sent at)
BY_HAND = {'2-surprise': (7566, 1798780514), '6-goal': (7987, 1798868003)}
DRAFT_KEYS = key([('✅ Approve', 'poll_ok'), ('❌ Reject', 'poll_no')])
LIVE_KEYS = key([('✅ Published', 'poll_done'), ('📌 Pin', 'poll_pin')])
RESULT_KEYS = key([('✅ Publish result', 'poll_rok'), ('❌ Skip', 'poll_rno')])
one = lambda label: key([(label, 'poll_done')])


def questions():
    with open(os.path.join(HERE, 'polls.json'), encoding='utf-8') as f:
        return json.load(f)


def upload(tok, method, data, field, path):
    with open(os.path.join(HERE, path), 'rb') as f:
        r = requests.post(f'https://api.telegram.org/bot{tok}/{method}', data=data, files={field: ('card.jpg', f, 'image/jpeg')}, timeout=60)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {}


def send_poll(tok, api, chat, p, markup=None, with_media=None):
    """Card and poll in one message; if Telegram refuses that, the card first and the poll under it.
    with_media: the form the owner saw in her draft, so the channel gets the same one. Returns (message id, with_media, error)."""
    base = {'chat_id': chat, 'question': TITLE, 'options': json.dumps([{'text': o} for o in p['options']], ensure_ascii=False),
            'is_anonymous': 'true', **({'reply_markup': markup} if markup else {})}
    if with_media is not False:
        code, j = upload(tok, 'sendPoll', {**base, 'media': json.dumps({'type': 'photo', 'media': 'attach://card'})}, 'card', p['card'])
        if j.get('ok'):
            return j['result']['message_id'], True, ''
        if with_media or code != 400:      # only a clear refusal is tried in the other form: anything else might have gone out
            return None, True, str(j.get('description') or code)
    code, j = upload(tok, 'sendPhoto', {'chat_id': chat}, 'photo', p['card'])
    if not j.get('ok'):
        return None, False, str(j.get('description') or code)
    photo = j['result']['message_id']
    code, j = api('sendPoll', **base)
    if j.get('ok'):
        return j['result']['message_id'], False, ''
    if code == 400:
        api('deleteMessage', chat_id=chat, message_id=photo)
    return None, False, str(j.get('description') or code)


def result_text(question, options, total):
    lines = [f'▫️ {html.escape(o["text"], quote=False)}: {round(100 * o["voter_count"] / total)}%'
             for o in sorted(options, key=lambda o: -o['voter_count'])]
    return (f'<b>📊 نتيجة سؤال الساعة</b>\n\n{html.escape(question, quote=False)}\n\n' + '\n'.join(lines)
            + f'\n\nعدد الأصوات: {total}. النتيجة تعبّر عن المشاركين في التصويت فقط.\n\n@GlobeWireNews')


def tick(st, api, tok, owner_chat, channel, may_send, log):
    """Called every loop: closes a poll that has run its day, then offers the night's question."""
    box, now = st.setdefault('polls', {}), time.time()
    for pid, (mid, t) in BY_HAND.items():
        box.setdefault(pid, {'status': 'draft', 't': t, 'mid': mid, 'media': True, 'form': FORM})
    if now < st.get('polls_wait', 0):
        return
    for pid, r in box.items():
        if r['status'] == 'live' and now - r['live_t'] >= OPEN_S:
            code, j = api('stopPoll', chat_id=channel, message_id=r['channel_mid'])
            if not j.get('ok'):
                why = str(j.get('description') or code)
                log('poll not closed', pid, why[:80])
                if code == 400:       # deleted, or closed by hand: nothing to read
                    r['status'] = 'closed'
                else:
                    st['polls_wait'] = now + RETRY_S
                return
            poll = j['result']
            total = poll['total_voter_count']
            asked = next((p['question'] for p in questions() if p['id'] == pid), poll['question'])
            r.update(status='closed', total=total, votes=[o['voter_count'] for o in poll['options']])
            log('poll closed', pid, 'votes', total)
            if total:
                r['result'] = result_text(asked, poll['options'], total)
                api('sendMessage', chat_id=owner_chat, text=r['result'], parse_mode='HTML', reply_markup=RESULT_KEYS)
            else:
                api('sendMessage', chat_id=owner_chat, text='انتهى التصويت بلا أصوات: ' + asked)
            return
    old = next(((k, r) for k, r in box.items() if r['status'] == 'draft' and r.get('form') != FORM), None)
    if may_send and old:
        pid, r = old
        p = next((p for p in questions() if p['id'] == pid), None)
        mid, media, why = send_poll(tok, api, owner_chat, p, DRAFT_KEYS) if p else (None, None, 'question gone')
        if mid is None:
            st['polls_wait'] = now + RETRY_S
            log('poll draft not renewed', pid, why[:80])
            return
        api('editMessageReplyMarkup', chat_id=owner_chat, message_id=r['mid'], reply_markup=one('🔄 Replaced below'))
        r.update(mid=mid, media=media, form=FORM, t=now)
        log('poll draft renewed', pid)
        return
    if not may_send:      # an undecided or open question does not hold back the next night's
        return
    if box and night_of(max(r['t'] for r in box.values())) >= night_of(now):
        return
    today = dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d')
    p = next((p for p in questions() if p['id'] not in box and p.get('until', today) >= today), None)
    if not p:
        return
    mid, media, why = send_poll(tok, api, owner_chat, p, DRAFT_KEYS)
    if mid is None:
        st['polls_wait'] = now + RETRY_S
        log('poll draft not sent', p['id'], why[:80])
        return
    box[p['id']] = {'status': 'draft', 't': now, 'mid': mid, 'media': media, 'form': FORM}
    log('poll draft sent', p['id'], 'one message' if media else 'card and poll')


def click(q, st, api, sure, tok, channel, log):
    """The owner's tap on a poll draft or a result. desk.handle_click has already checked that it is her, in her chat."""
    m, what = q['message'], q['data']
    chat, mid = m['chat']['id'], m['message_id']
    say = lambda t, alert=False: sure('answerCallbackQuery', callback_query_id=q['id'], text=t[:190], **({'show_alert': 'true'} if alert else {}))
    keys = lambda k: sure('editMessageReplyMarkup', chat_id=chat, message_id=mid, reply_markup=k)
    if what in ('poll_rok', 'poll_rno'):
        r = next((r for r in st.get('polls', {}).values() if r.get('result') and html.unescape(r['result'].replace('<b>', '').replace('</b>', '')) == m.get('text')), None)
        if what == 'poll_rno':
            keys(one('❌ Skipped')); return say('Skipped')
        if not r or r.get('result_out'):
            return say('Already published' if r else 'Result not found', True)
        code, j = api('sendMessage', chat_id=channel, text=r['result'], parse_mode='HTML')
        if not j.get('ok'):
            return say('Not published: ' + str(j.get('description') or code), True)
        r['result_out'] = True
        keys(one('✅ Published')); return say('Published ✅')
    pid, r = next(((k, r) for k, r in st.get('polls', {}).items() if r['mid'] == mid), (None, None))
    if what == 'poll_done' or not r:
        return say('' if r or what == 'poll_done' else 'Poll not found')
    if what == 'poll_pin':
        code, j = api('pinChatMessage', chat_id=channel, message_id=r['channel_mid'], disable_notification='true')
        if not j.get('ok'):
            return say('Not pinned: ' + str(j.get('description') or code), True)
        keys(one('✅ Published · 📌 Pinned')); return say('Pinned 📌')
    if r['status'] != 'draft':
        return say('Already ' + ('published' if r.get('channel_mid') else 'rejected'))
    if what == 'poll_no':
        r['status'] = 'rejected'
        keys(one('❌ Rejected')); return say('Rejected')
    if what != 'poll_ok':
        return say('')
    p = next((p for p in questions() if p['id'] == pid), None)
    if not p:
        return say('Question not found in polls.json', True)
    try:
        cid, _, why = send_poll(tok, api, channel, p, with_media=r['media'])
    except requests.RequestException as e:
        log('poll publish uncertain', pid, type(e).__name__)
        return say('Connection dropped. Check the channel before you tap Approve again.', True)
    if cid is None:
        log('poll not published', pid, why[:80])
        return say('Not published: ' + why, True)
    r.update(status='live', channel_mid=cid, live_t=time.time())
    st.setdefault('chan_ids', {})['poll:' + pid] = cid      # so the desk knows this channel post is its own
    log('poll published', pid)
    keys(LIVE_KEYS); say('Published ✅')
