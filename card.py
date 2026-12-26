"""Header card for NAYA posts, in the style of DAPHNE's lesson cards (owner, 26 Dec 2026).

A coloured banner: red for urgent (عاجل), blue for news (خبر), orange for articles (مقال), with a label pill,
the headline in large type, a white box with the key line, and the channel name at the bottom.
Returns PNG bytes, or None if the Arabic fonts or text shaping are not available (the post then goes out as text).
"""
import datetime as dt
import io
import os

from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

W, H = 1280, 440   # owner 2026-12-26: a shorter header
FONT_DIRS = ['/usr/share/fonts/truetype/noto', '/usr/share/fonts/opentype/noto', os.path.dirname(__file__) + '/fonts']
STYLES = {
    'urgent': {'label': 'عاجل', 'c1': (214, 40, 57), 'c2': (150, 18, 36), 'accent': (214, 40, 57)},
    'news': {'label': 'خبر', 'c1': (52, 104, 232), 'c2': (28, 58, 170), 'accent': (40, 80, 200)},
    'article': {'label': 'مقال', 'c1': (242, 140, 40), 'c2': (204, 92, 16), 'accent': (204, 100, 20)},
}


def _font(names, size):
    for d in FONT_DIRS:
        for n in names:
            p = os.path.join(d, n)
            if os.path.exists(p):
                return ImageFont.truetype(p, size, layout_engine=ImageFont.Layout.RAQM)
    return None


def _wrap(draw, text, font, width, max_lines):
    words, lines, cur = text.split(), [], ''
    for w in words:
        t = (cur + ' ' + w).strip()
        if draw.textlength(t, font=font, direction='rtl') <= width:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip('،.') + '…'
    return lines


def render(kind, headline, keyline=''):
    if not features.check('raqm'):
        return None
    bold = ['NotoKufiArabic-Bold.ttf', 'NotoSansArabic-Bold.ttf', 'NotoNaskhArabic-Bold.ttf']
    reg = ['NotoKufiArabic-Regular.ttf', 'NotoSansArabic-Regular.ttf', 'NotoNaskhArabic-Regular.ttf']
    f_head, f_pill, f_key = _font(bold, 50), _font(bold, 28), _font(bold, 30)
    f_small = _font(['NotoSans-Medium.ttf', 'NotoSans-Regular.ttf'], 26)      # Latin text needs a Latin font
    if not all([f_head, f_pill, f_key, f_small]):
        return None
    s = STYLES.get(kind, STYLES['news'])
    img = Image.new('RGB', (W, H))
    g = ImageDraw.Draw(img)
    for x in range(W):                                    # diagonal-ish gradient
        t = x / W
        g.line([(x, 0), (x, H)], fill=tuple(int(s['c2'][i] + (s['c1'][i] - s['c2'][i]) * t) for i in range(3)))
    deco = Image.new('L', (W, H), 0)                      # soft circles, as on DAPHNE's cards
    dd = ImageDraw.Draw(deco)
    dd.ellipse((-160, -220, 260, 200), fill=40)
    dd.ellipse((W - 380, H - 120, W - 120, H + 140), fill=30)
    img.paste((255, 255, 255), (0, 0), deco.filter(ImageFilter.GaussianBlur(2)))
    d = ImageDraw.Draw(img)
    R = W - 70                                            # right margin (RTL)
    # logo tile + label pill + date
    d.rounded_rectangle((R - 90, 36, R, 126), 20, fill=(255, 255, 255))
    d.text((R - 45, 81), 'GWN', font=_font(['NotoSans-Bold.ttf', 'NotoKufiArabic-Bold.ttf'], 28) or f_pill,
           fill=s['accent'], anchor='mm')
    pill_w = d.textlength(s['label'], font=f_pill, direction='rtl') + 60
    d.rounded_rectangle((R - 115 - pill_w, 40, R - 115, 84), 22, fill=(255, 255, 255))
    d.text((R - 115 - pill_w / 2, 62), s['label'], font=f_pill, fill=s['accent'], anchor='mm', direction='rtl')
    when = dt.datetime.utcnow().strftime('%Y/%m/%d')
    d.text((R - 115, 110), 'GlobeWire News  •  ' + when, font=f_small, fill=(255, 255, 255, 220), anchor='rm')
    # headline
    lines = _wrap(d, headline, f_head, W - 140, 2)
    y = 150
    for ln in lines:
        d.text((R, y), ln, font=f_head, fill=(255, 255, 255), anchor='ra', direction='rtl')
        y += 70
    # key line box
    if keyline:
        kl = _wrap(d, keyline, f_key, W - 220, 1)[0]
        bw = min(W - 140, d.textlength(kl, font=f_key, direction='rtl') + 70)
        by = y + 16
        d.rounded_rectangle((R - bw, by, R, by + 62), 16, fill=(255, 255, 255))
        d.text((R - 35, by + 31), kl, font=f_key, fill=(30, 30, 30), anchor='rm', direction='rtl')
    # footer
    d.text((R, H - 30), 'GlobeWire News', font=f_small, fill=(255, 255, 255), anchor='rm')
    d.text((70, H - 30), '@GlobeWireNews', font=f_small, fill=(255, 255, 255), anchor='lm')
    out = io.BytesIO()
    img.save(out, 'PNG')
    return out.getvalue()


if __name__ == '__main__':                                # preview: python card.py
    for k, h, kl in [('urgent', 'الجيش الإسرائيلي يعلن اعتراض صاروخ أُطلق من اليمن باتجاه وسط إسرائيل', 'صفارات الإنذار دوّت في تل أبيب ومحيطها'),
                     ('news', 'وزير الخارجية التركي يلتقي نظيره الإيراني في أنقرة لبحث الملف السوري', 'المباحثات تناولت أمن الحدود والتجارة'),
                     ('article', 'هآرتس: الحرب على إيران غيّرت قواعد الردع في المنطقة لسنوات', 'يرى الكاتب أن حلفاء طهران باتوا أضعف')]:
        b = render(k, h, kl)
        open(f'card_{k}.png', 'wb').write(b) if b else print('no fonts/raqm')
