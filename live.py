import sys,re,json,time,subprocess,datetime as dt
import types
sys.dont_write_bytecode=True
def load(f,n):
    src=open(f,encoding='utf-8').read(); cut=src.rindex('try:\n    asyncio.run(main())')   # never starts the desk
    M=types.ModuleType(n); M.__file__=f; sys.modules[n]=M; exec(compile(src[:cut],f,'exec'),M.__dict__); return M
O=load('desk_old.py','desk_old'); N=load('desk.py','desk')
now=dt.datetime.now(dt.timezone.utc)
E=['المنار: أكثر من 35 جريحًا في صفوف المحتجين جرّاء إطلاق القوى الأمنية القنابل الدخانية والرصاص المطاطي عليهم في بيروت','هجوم عنيف جداً على السراي الحكومي في بيروت']
C=[('1 Beirut, title only','lebanondebate','ضحية وعشرات الجرحى... ليلة رأس السنة في بيروت','',E),
('2 Beirut, cause in text','lebanondebate','ضحية وعشرات الجرحى... ليلة رأس السنة في بيروت','سقط قتيل وأكثر من 30 جريحاً في صفوف المحتجين من أنصار حزب الله خلال مواجهات مع الجيش اللبناني الذي عمل على إعادة فتح الطرق المقطوعة في بيروت، وفق وسائل إعلام.',E),
('3 crash, cause in text','Reuters','At least 12 dead, 30 injured in northern Egypt','A passenger bus collided with a truck on a highway near Alexandria on Friday, the health ministry said.',[]),
('4 blast, no cause','Reuters','Three killed, nine wounded in Aleppo','Syrian state media reported the casualties in the city on Friday without giving further details.',['انفجار سيارة مفخخة في حلب']),
]
for n,src,t,b,e in C:
    for name,M in (('BEFORE',O),('AFTER',N)):
        x={'src':src,'title':t,'text':b,'date':now,'h':n,'earlier':e if M is N else [],'update_of':e[-1] if e and src=='lebanondebate' else ''}
        try:
            if M is O and n[0]=='1': continue
            ar=M.write(x); ok=M.check(x,ar) if ar else ''
            if ok and not ok[0]:
                first=ar; ar=M.write(x,ok[1][7:]); ok=(M.check(x,ar) if ar else '', 'FIRST: '+first+' '+ok[1][:110])
        except Exception as ex: ar,ok='ERR '+type(ex).__name__+str(ex)[:150],''
        print('::notice::'+(n+' | '+name+' | '+str(ar)+' | '+str(ok)).replace('\n',' / '),flush=True)
