"""One-off: run the repaired repeat checks over posts NAYA already sent, with only the earlier posts in memory."""
import json, re, time, concurrent.futures as cf
src = open('desk.py', encoding='utf-8').read()
i = src.rindex('asyncio.run(main())'); src = src[:src.rindex('try:', 0, i)]
g = {'__name__': 'desk'}; exec(compile(src, 'desk.py', 'exec'), g)
st = json.load(open('state/desk_state.json', encoding='utf-8'))
IDS = [6882, 6883, 6884, 6885, 6886, 6887, 6888, 6889, 6890, 6891, 6892, 6893, 6894, 6895, 6896, 6897, 6898, 6899, 6900, 6901, 6902, 6903, 6904, 6905, 6906, 6907, 6908, 6909, 6910, 6911, 6912, 6913, 6914, 6915, 6916, 6917, 6918, 6920, 6921, 6922, 6923, 6924, 6925, 6926, 6927, 6928, 6929, 6930, 6931, 6932]
plain = lambda t: re.sub(r'<[^>]+>', '', t)
P = [p for p in st['published'] if p.get('text') and p.get('message_id') in IDS]
def before(t):
    d = time.time() - t
    f = lambda L: [{**q, 't': q['t'] + d} for q in L if q['t'] < t - 1]
    return {'published': f(st['published']), 'channel_posts': f(st.get('channel_posts', []))}
def one(p):
    ar = plain(p['text']); s = before(p['t']); x = {'title': ar.split('\n')[0], 'text': '\n'.join(ar.split('\n')[1:])[:400], 'src': p['src']}
    s['published'] = [q for q in s['published'] if q.get('message_id') != p['message_id']]
    s['channel_posts'] = [q for q in s['channel_posts'] if g['same_words'](q, p)] if 'same_words' in g else s['channel_posts']
    # the post itself reaches the channel after approval; leave it out
    s['channel_posts'] = [q for q in s['channel_posts'] if plain(q.get('text') or '').split('\n')[0][:60] != ar.split('\n')[0][:60]]
    return [p['message_id'], ar.split('\n')[0], str(p['message_id']) in st.get('approved', {}), g['told_already'](x, s), g['same_story'](ar, s, p['src']), g['said_before'](ar, s, p['sp']) if p.get('sp') else None]
with cf.ThreadPoolExecutor(4) as e: out = list(e.map(one, P))
now = {'published': st['published'], 'channel_posts': st.get('channel_posts', [])}
ctl = ['مقتل ثلاثة أشخاص في عواصف ضربت شمال شرق الولايات المتحدة', 'بحرية الجيش الإيراني: حريق في ناقلة نفط بعد اصطدامها بلغم شرقي مضيق هرمز', 'اليمن: مجلس القيادة يوجه الحكومة بخطة طوارئ لإغاثة تعز وكسر حصارها',
       'الصومال يناشد ترامب العدول عن حظر التحويلات المالية', 'هآرتس: نتنياهو يرفض إخلاء مقر إقامة رئيس الوزراء قبل استكمال تحصين منزله الخاص', 'لبنان: مناصرو حزب الله يقطعون الطريق على جسر الرينغ في بيروت',
       'مندوب كوبا لدى الأمم المتحدة: كوبا قررت قطع العلاقات الدبلوماسية مع الولايات المتحدة', '«واشنطن بوست»: 58% من الأمريكيين يرفضون هجوم ترامب على كوبا', 'القيادة المركزية الأمريكية: تدمير زورق مسيّر للحرس الثوري في مضيق هرمز', 'الأمين العام للأمم المتحدة أنطونيو غوتيريش: الهجوم الأمريكي على كوبا انتهاك للقانون الدولي', 'باكستان: زلزال بقوة 6 درجات يضرب إقليم بلوشستان']
c = [[h, g['told_already']({'title': h, 'text': '', 'src': 'x'}, now), g['same_story'](h, now)] for h in ctl]
json.dump({'out': out, 'ctl': c, 'spend': g['_spend'] if '_spend' in g else None, 'usage': dict(g['USAGE'])}, open('oneoff/bench.json', 'w', encoding='utf-8'), ensure_ascii=False, default=str)
