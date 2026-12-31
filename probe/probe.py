import json, requests
out={}
for l in ('ar','en'):
    for d in ('12/31','01/01','01/02'):
        for k in ('selected','events'):
            r=requests.get(f'https://api.wikimedia.org/feed/v1/wikipedia/{l}/onthisday/{k}/{d}',headers={'User-Agent':'news-reader-bot/1.0'},timeout=30)
            try: out[f'{l} {d} {k}']=[{'y':e.get('year'),'t':e['text'],'p':[p['titles']['normalized'] for p in e.get('pages',[])][:3],'d':[p.get('description') for p in e.get('pages',[])][:2]} for e in r.json().get(k,[])]
            except Exception as x: out[f'{l} {d} {k}']=f'{r.status_code} {x!r} {r.text[:100]}'
json.dump(out,open('probe/results.json','w'),ensure_ascii=False,indent=0)
