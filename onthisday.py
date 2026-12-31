"""«حدث في مثل هذا اليوم» (owner 2026-12-31): one draft a day in the owner's private chat, with the usual Approve / Edit / Reject. No AI: the events are
written and checked beforehand in onthisday.json (month-day -> [year, event])."""
import json
import os

HOUR = 12      # New York time: apart from the first news and the poll of the day
MONTHS = 'كانون الثاني/يناير شباط/فبراير آذار/مارس نيسان/أبريل أيار/مايو حزيران/يونيو تموز/يوليو آب/أغسطس أيلول/سبتمبر تشرين الأول/أكتوبر تشرين الثاني/نوفمبر كانون الأول/ديسمبر'
MONTHS = [m.split('/')[1] for m in MONTHS.replace('كانون ', 'كانون_').replace('تشرين ', 'تشرين_').split()]


NOW_DAYS = {'2026-12-31'}      # owner, 2:22 AM «ابعت اليوم بس»: this day's card is sent as soon as the desk can


def asked_now(now):
    return now.strftime('%Y-%m-%d') in NOW_DAYS


def text_for(now, sign):
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'onthisday.json'), encoding='utf-8') as f:
        events = json.load(f).get(now.strftime('%m-%d'))
    if not events:
        return None
    return (f'<b>📅 حدث في مثل هذا اليوم | {now.day} {MONTHS[now.month - 1]}</b>\n\n' + '\n\n'.join(f'▫️ <b>{y}:</b> {t}' for y, t in events)
            + f'\n\n{sign}\n#حدث_في_مثل_هذا_اليوم')


def tick(st, now, send, sign, log):
    day = now.strftime('%Y-%m-%d')
    if now.hour < HOUR and not asked_now(now) or st.get('otd_day') == day:
        return
    st['otd_day'] = day          # one try a day: a failed send is never repeated
    text = text_for(now, sign)
    if not text:
        log('on this day: nothing prepared for', day); return
    log('ON THIS DAY draft', send(text))
