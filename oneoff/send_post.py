"""One-off: owner 2026-12-27 — corrected post (فلسطينيو الداخل) with the new header (map pin instead of the Israeli flag)."""
import io, os, json, subprocess, requests
from PIL import Image, ImageDraw, ImageFilter
import card

TEXT = """<b>🌐 مقتل 225 من فلسطينيي الداخل في جرائم عنف منذ مطلع 2026</b>

أعلنت منظمة «مبادرات إبراهيم» الحصيلة بعد وفاة الفتى هاشم حمد (17 عاماً) متأثراً بإصابته بطعنات في بلدة عيلوط، ومن بين الضحايا <b>20 امرأة وفتاة</b>. وسُجّلت في الفترة نفسها من العام الماضي 251 ضحية، أي بتراجع نحو 10%.

@GlobeWireNews
#فلسطينيو_الداخل #الداخل_الفلسطيني #مبادرات_إبراهيم"""


def flag(w, h):
    S = 4
    im = Image.new('RGBA', (w * S, h * S), (255, 255, 255, 255))
    d = ImageDraw.Draw(im)
    red, green = (237, 28, 36), (0, 166, 81)
    d.rectangle((0, 0, w * S, h * S // 4), fill=red)
    d.rectangle((0, h * S * 3 // 4, w * S, h * S), fill=red)
    cx, top, bot = w * S / 2, h * S * 0.29, h * S * 0.70
    tiers = 5
    for i in range(tiers):                       # stylised cedar: stacked layers, widening downward
        y0 = top + (bot - top - h * S * 0.05) * i / tiers
        y1 = y0 + (bot - top) / tiers * 1.35
        half = w * S * (0.07 + 0.045 * i)
        d.polygon([(cx, y0), (cx + half, y1), (cx - half, y1)], fill=green)
    d.rectangle((cx - w * S * 0.018, bot - h * S * 0.05, cx + w * S * 0.018, bot + h * S * 0.02), fill=green)
    im = im.resize((w, h), Image.LANCZOS)
    mask = Image.new('L', (w * S, h * S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * S, h * S), 14 * S, fill=255)
    im.putalpha(mask.resize((w, h), Image.LANCZOS))
    return im


def header():
    W, H = card.W, card.H
    f_label = card._font(['NotoKufiArabic-Bold.ttf', 'NotoSansArabic-Bold.ttf'], 60)
    f_logo = card._font(['NotoSans-Bold.ttf'], 30)
    f_small = card._font(['NotoSans-Medium.ttf', 'NotoSans-Regular.ttf'], 26)
    c1, c2 = (214, 30, 42), (140, 12, 24)
    img = Image.new('RGB', (W, H))
    g = ImageDraw.Draw(img)
    for x in range(W):
        t = x / W
        g.line([(x, 0), (x, H)], fill=tuple(int(c2[i] + (c1[i] - c2[i]) * t) for i in range(3)))
    deco = Image.new('L', (W, H), 0)
    dd = ImageDraw.Draw(deco)
    dd.ellipse((-120, -160, 200, 160), fill=40)
    dd.ellipse((W - 420, H - 70, W - 200, H + 150), fill=26)
    img.paste((255, 255, 255), (0, 0), deco.filter(ImageFilter.GaussianBlur(2)))
    R = W - 60
    fl = flag(150, 100)
    shadow = Image.new('L', (W, H), 0)
    ImageDraw.Draw(shadow).rounded_rectangle((R - 150 + 4, 54, R + 4, 158), 14, fill=90)
    img.paste((60, 0, 8), (0, 0), shadow.filter(ImageFilter.GaussianBlur(6)))
    img.paste(fl, (R - 150, 50), fl)
    d = ImageDraw.Draw(img)
    d.text((R - 185, 96), 'سؤال للنقاش', font=f_label, fill=(255, 255, 255), anchor='rm', direction='rtl')
    d.rounded_rectangle((60, 62, 160, 138), 18, fill=(255, 255, 255))
    d.text((110, 100), 'GWN', font=f_logo, fill=c1, anchor='mm')
    d.text((185, 100), '@GlobeWireNews', font=f_small, fill=(255, 255, 255), anchor='lm')
    out = io.BytesIO()
    img.save(out, 'PNG')
    return out.getvalue()


png = card.render('news', flag='IL')
open('lebanon_header.png', 'wb').write(png or b'')
KEYBOARD = json.dumps({'inline_keyboard': [[{'text': '✅ Approve', 'callback_data': 'ok'}, {'text': '✏️ Edit', 'callback_data': 'ed'}, {'text': '❌ Reject', 'callback_data': 'no'}]]})
tok, chat = os.environ['TELEGRAM_BOT_TOKEN'].strip(), os.environ['TELEGRAM_CHAT_ID'].strip()
r = requests.post(f'https://api.telegram.org/bot{tok}/sendPhoto', data={'chat_id': chat, 'caption': TEXT, 'parse_mode': 'HTML', 'reply_markup': KEYBOARD},
                  files={'photo': ('header.png', png)}, timeout=60)
print('status', r.status_code, r.json().get('ok'))
