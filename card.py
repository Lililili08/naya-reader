"""Header card for NAYA posts, in the style of DAPHNE's lesson cards (owner, 26 Dec 2026).

A coloured banner: red for urgent (عاجل), blue for news (خبر), orange for articles (مقال), with a label pill,
the headline in large type, a white box with the key line, and the channel name at the bottom.
Returns PNG bytes, or None if the Arabic fonts or text shaping are not available (the post then goes out as text).
"""
import datetime as dt
import html
import io
import os
import re

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, features

W, H = 1200, 400   # owner 2026-12-27: 3:1 so every Telegram app (Android, desktop) shows it whole; 6.4:1 was cropped on some
FONT_DIRS = ['/usr/share/fonts/truetype/noto', '/usr/share/fonts/opentype/noto', os.path.dirname(__file__) + '/fonts']
STYLES = {
    'urgent': {'label': 'عاجل', 'glow': (255, 24, 56), 'mid': (196, 0, 36), 'dark': (26, 2, 10), 'accent': (225, 10, 45)},
    'news': {'label': 'خبر', 'glow': (30, 140, 255), 'mid': (10, 62, 232), 'dark': (4, 9, 40), 'accent': (16, 84, 235)},
    'article': {'label': 'مقال', 'glow': (255, 140, 0), 'mid': (236, 92, 0), 'dark': (70, 18, 0), 'accent': (232, 96, 0)},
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


def _flag(cc, height):
    """Owner 2026-12-26: the country's flag (colour emoji font), so the reader sees where the news is from before reading."""
    if not cc:
        return None
    if cc in MONEY:
        return _coin(cc, height)
    for d in ['/usr/share/fonts/truetype/noto', '/usr/share/fonts/noto']:
        p = os.path.join(d, 'NotoColorEmoji.ttf')
        if os.path.exists(p):
            try:
                f = ImageFont.truetype(p, 109)
                em = cc if len(cc) != 2 else ''.join(chr(0x1F1E6 + ord(ch) - 65) for ch in cc)
                im = Image.new('RGBA', (180, 160), (0, 0, 0, 0))
                ImageDraw.Draw(im).text((10, 10), em, font=f, embedded_color=True)
                bb = im.getbbox()
                if not bb:
                    return None
                im = im.crop(bb)
                return im.resize((int(im.width * height / im.height), height), Image.LANCZOS)
            except Exception:
                return None
    return None


def _place(d):
    """The map pin and «إسرائيل» as one picture, for a header with two countries."""
    pin, f = _flag('📍', 84), _font(['NotoKufiArabic-Bold.ttf', 'NotoSansArabic-Bold.ttf'], 56)
    if pin is None or not f:
        return None
    tw = int(d.textlength('إسرائيل', font=f, direction='rtl'))
    im = Image.new('RGBA', (pin.width + 10 + tw, 110), (255, 255, 255, 0))
    im.paste(pin, (im.width - pin.width, 55 - pin.height // 2), pin)
    ImageDraw.Draw(im).text((tw, 51), 'إسرائيل', font=f, fill=(255, 255, 255, 255), anchor='rm', direction='rtl')
    return im


MONEY = '$€£¥₪₽₺₹₩₿'


def _coin(sign, h):
    """A white coin with a currency's own sign cut out of it (owner 2026-12-30 «وازا ين وغيره؟»)."""
    n = h * 4
    m = Image.new('L', (n, n), 0)
    d = ImageDraw.Draw(m)
    d.ellipse((0, 0, n - 1, n - 1), fill=255)
    d.ellipse((n * .07, n * .07, n * .93, n * .93), outline=0, width=int(n * .035))
    f = ImageFont.truetype(os.path.join(HERE, 'fonts', 'IBMPlexSansArabic-Bold.woff'), int(n * .62))
    bb = d.textbbox((0, 0), sign, font=f)
    d.text(((n - bb[0] - bb[2]) / 2, (n - bb[1] - bb[3]) / 2), sign, font=f, fill=0)
    im = Image.new('RGBA', (n, n), (255, 255, 255, 0))
    im.putalpha(m)
    return im.resize((h, h), Image.LANCZOS)


def _chart(way, h):
    """A clean white chart sign for economy news: three bars and an arrow that rises or falls. FLAT: a line on two axes
    (owner 2026-12-30: bars alone look like a music sign)."""
    k = 4
    n = h * k
    im = Image.new('RGBA', (int(n * 1.2), n), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    w, white = im.width, (255, 255, 255, 255)
    if way == 'FLAT':
        t = int(n * .085)
        d.line([(t, t), (t, n - t), (w - t, n - t)], fill=white, width=t, joint='curve')
        for p in ((t, t), (w - t, n - t), (t, n - t)):
            d.ellipse((p[0] - t / 2, p[1] - t / 2, p[0] + t / 2, p[1] + t / 2), fill=white)
        pts = [(w * a, n * b) for a, b in ((.24, .62), (.44, .34), (.64, .56), (.88, .26))]
        d.line(pts, fill=white, width=int(t * .8), joint='curve')
        for p in pts:
            d.ellipse((p[0] - t * .95, p[1] - t * .95, p[0] + t * .95, p[1] + t * .95), fill=white)
        return im.resize((im.width // k, h), Image.LANCZOS)
    bars = {'UP': (.28, .42, .58), 'DOWN': (.58, .42, .28)}[way]
    for i, b in enumerate(bars):
        x = int(w * (.06 + i * .33))
        d.rounded_rectangle((x, int(n * (1 - b)), x + int(w * .22), n - 1), int(n * .05), fill=(255, 255, 255, 150))
    y = (lambda v: v) if way == 'UP' else (lambda v: .64 - v)
    pts = [(w * a, n * y(b)) for a, b in ((.05, .58), (.36, .34), (.55, .44), (.88, .1))]
    t = int(n * .085)
    d.line(pts, fill=white, width=t, joint='curve')
    for p in (pts[0], pts[-1]):
        d.ellipse((p[0] - t / 2, p[1] - t / 2, p[0] + t / 2, p[1] + t / 2), fill=white)
    ex, ey, s = pts[-1][0] + w * .03, pts[-1][1] + (-n * .03 if way == 'UP' else n * .03), n * .24
    sy = 1 if way == 'UP' else -1
    d.line([(ex - s, ey), (ex, ey), (ex, ey + sy * s)], fill=white, width=t, joint='curve')
    for p in ((ex - s, ey), (ex, ey + sy * s), (ex, ey)):
        d.ellipse((p[0] - t / 2, p[1] - t / 2, p[0] + t / 2, p[1] + t / 2), fill=white)
    return im.resize((im.width // k, h), Image.LANCZOS)


def _lit(img, draw, colour, blur):
    """A neon halo in the given colour behind whatever draw() puts on the mask."""
    m = Image.new('L', (W, H), 0)
    draw(ImageDraw.Draw(m))
    for b in (blur * 2, blur):
        halo = m.filter(ImageFilter.GaussianBlur(b)).point(lambda v: min(255, int(v * 1.5)))
        img = ImageChops.screen(img, Image.composite(Image.new('RGB', (W, H), colour), Image.new('RGB', (W, H)), halo))
    return img


def _neon(s):
    """Owner 2026-12-31: red, blue and orange, but neon: a dark ground, a strong light in the middle and glowing light trails."""
    spot = Image.new('L', (W, H), 0)
    ImageDraw.Draw(spot).ellipse((120, -120, W - 120, H + 120), fill=255)
    img = Image.composite(Image.new('RGB', (W, H), s['mid']), Image.new('RGB', (W, H), s['dark']), spot.filter(ImageFilter.GaussianBlur(130)))
    for y in (24, H - 25):      # owner 2026-12-31 «لو الخطين متوازين ومستقيمين»
        line = lambda q: q.line((0, y, W, y), fill=255, width=7)
        img = _lit(img, line, s['glow'], 12)
        core = Image.new('L', (W * 2, H * 2), 0)
        ImageDraw.Draw(core).line((0, y * 2, W * 2, y * 2), fill=255, width=14)
        img.paste(tuple(int(c + (255 - c) * .6) for c in s['glow']), (0, 0), core.resize((W, H), Image.LANCZOS))
    return img


def render(kind, headline='', keyline='', flag='', lit=True):
    """Owner 2026-12-26: a slim header with the category only (عاجل / خبر / مقال); the news itself stays as normal text."""
    if not features.check('raqm'):
        return None
    f_label = _font(['NotoKufiArabic-Bold.ttf', 'NotoSansArabic-Bold.ttf'], 104)
    f_logo = _font(['NotoSans-Bold.ttf'], 46)
    f_small = _font(['NotoSans-Medium.ttf', 'NotoSans-Regular.ttf'], 36)
    if not all([f_label, f_logo, f_small]):
        return None
    s = STYLES.get(kind, STYLES['news'])
    img = _neon(s)
    d = ImageDraw.Draw(img)
    # owner 2026-12-27: Telegram's Media tab shows a square from the middle of each picture, so the flag and the
    # category sit in the centre (they fill that square); GWN and the handle go to the sides
    CX = W // 2
    img = _lit(img, lambda q: q.rounded_rectangle((70, H // 2 - 70, 210, H // 2 + 70), 32, fill=255), s['glow'], 16)
    if lit:
        for blur in ((14,) if lit is True else (30, 14)):      # 'flash': the bright half of the moving header glows wider
            img = _lit(img, lambda q: q.text((CX, 262 if flag else H // 2 - 8), s['label'], font=f_label, fill=255, anchor='mm', direction='rtl'), s['glow'], blur)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((70, H // 2 - 70, 210, H // 2 + 70), 32, fill=(255, 255, 255))
    d.text((140, H // 2), 'GWN', font=f_logo, fill=s['accent'], anchor='mm')
    d.text((W - 70, H // 2), '@GlobeWireNews', font=f_small, fill=(255, 255, 255), anchor='rm')
    top, chart = None, None
    if ':' in (flag or ''):            # economy news: the chart, with the country's flag to its right
        way, flag = flag.split(':', 1)
        chart = _chart(way, 104)
        top = True
        if not flag:
            img.paste(chart, (CX - chart.width // 2, 60), chart)
        else:
            img.paste(chart, (CX - 30 - chart.width - (80 if flag == 'IL' else 0), 60), chart)
            CX += 90 if flag != 'IL' else 80
    if '+' in (flag or ''):            # owner 2027-01-01 «العلمان»: two countries in the headline, two flags
        tiles = [t for t in (_place(d) if c == 'IL' else _flag(c, 100) for c in flag.split('+')) if t is not None]
        x0 = CX + (sum(t.width for t in tiles) + 44 * (len(tiles) - 1)) // 2
        for t in tiles:                # right to left, as the headline reads
            x0 -= t.width
            img.paste(t, (x0, 112 - t.height // 2), t)
            x0 -= 44
        top = top or bool(tiles)
    elif flag == 'IL':   # owner 2026-12-27: a map pin and the country's name instead of the Israeli flag
        pin = _flag('📍', 84)
        f_place = _font(['NotoKufiArabic-Bold.ttf', 'NotoSansArabic-Bold.ttf'], 56)
        if pin is not None and f_place:
            tw = int(d.textlength('إسرائيل', font=f_place, direction='rtl'))
            total = pin.width + 10 + tw
            x0 = CX + total // 2
            img.paste(pin, (x0 - pin.width, 112 - pin.height // 2), pin)
            d.text((x0 - pin.width - 10, 108), 'إسرائيل', font=f_place, fill=(255, 255, 255), anchor='rm', direction='rtl')
            top = True
    elif flag:
        fl = _flag(flag, 100)
        if fl is not None:
            img.paste(fl, (CX - fl.width // 2, 112 - fl.height // 2), fl)
            top = True
    CX = W // 2
    d.text((CX, 262 if top else H // 2 - 8), s['label'], font=f_label, fill=(255, 255, 255) if lit else tuple(int(c + (255 - c) * .22) for c in s['mid']), anchor='mm', direction='rtl')
    out = io.BytesIO()
    img.save(out, 'PNG')
    return out.getvalue()


# Owner 2027-01-01, 11:05 PM «فيها صواريخ متحركة متل خلفية خفيفة»: faint missiles cross behind the words on missile and siren posts.
# (start x, start y, size, how far along at the first frame); each crosses once per loop, so the loop has no seam
MISSILES = ((-.10, .98, 1.0, .00), (.12, 1.15, .7, .36), (.30, 1.02, .85, .68), (-.25, .70, .6, .52), (.50, 1.20, .75, .18), (-.02, 1.30, .9, .84))


def _missile(size):
    """One missile with its trail, pointing right, as a light mask."""
    k = 3
    w, h = int(330 * size), int(40 * size)
    im = Image.new('L', (w * k, h * k), 0)
    d, X, Y = ImageDraw.Draw(im), w * k, h * k / 2
    body = 92 * size * k
    tail = X - body
    for i in range(60):                      # the trail fades out behind it
        x = tail * i / 60
        t = (i / 60) ** 2
        d.rectangle((x, Y - (1 + 5 * t) * size * k, x + tail / 60 + 1, Y + (1 + 5 * t) * size * k), fill=int(150 * t))
    r_ = 7.5 * size * k
    d.rectangle((tail, Y - r_, X - 26 * size * k, Y + r_), fill=255)
    d.polygon([(X - 26 * size * k, Y - r_), (X - 2, Y), (X - 26 * size * k, Y + r_)], fill=255)
    for sgn in (-1, 1):
        d.polygon([(tail, Y + sgn * r_), (tail - 8 * size * k, Y + sgn * 17 * size * k), (tail + 22 * size * k, Y + sgn * r_)], fill=255)
    return im.resize((w, h), Image.LANCZOS)


def _sky(shapes, t):
    """Where the missiles are at moment t (0 to 1), as a light mask of the header's size."""
    import math
    m = Image.new('L', (W, H), 0)
    for (x0, y0, size, lead), shape in zip(MISSILES, shapes):
        q = (t + lead) % 1
        x = (x0 + q * 1.15) * W
        y = (y0 - q * 1.55 + q * q * .35) * H
        slope = math.degrees(math.atan2((1.55 - .7 * q) * H, 1.15 * W))
        im = shape.rotate(slope, expand=True, resample=Image.BICUBIC)
        layer = Image.new('L', (W, H), 0)
        layer.paste(im, (int(x - im.width / 2), int(y - im.height / 2)))
        m = ImageChops.lighter(m, layer)
    return m


def _behind(pic, kind):
    """Where a missile may be seen on this header: everywhere but on its words, logo and flags."""
    plain = _neon(STYLES.get(kind, STYLES['news'])).convert('RGB')
    return ImageChops.difference(pic, plain).convert('L').point(lambda v: 255 if v > 26 else 0).filter(ImageFilter.GaussianBlur(5)).point(lambda v: 255 - min(255, int(v * 1.6)))


def missile_header(kind, flag='', t=.3):
    """Owner 2027-01-01 «خليها ثابته لكان بدون GIF»: the same faint missiles on a still header. PNG bytes, or None."""
    png = render(kind, flag=flag)
    if not png:
        return None
    pic = Image.open(io.BytesIO(png)).convert('RGB')
    light = Image.new('RGB', (W, H), (255, 226, 214) if kind == 'urgent' else (214, 232, 255))
    mask = ImageChops.multiply(_sky([_missile(m[2] * 1.15) for m in MISSILES], t), _behind(pic, kind)).point(lambda v: int(v * .38))
    out = io.BytesIO()
    Image.composite(light, pic, mask).save(out, 'PNG')
    return out.getvalue()


def flash(kind, flag='', fps=20, beat=1.2, beats=2, missiles=False):
    """Owner 2027-01-01 «make the 3ajel wl khabar flashing»: the same slim header with its label flashing, as a short silent MP4 that Telegram
    loops. Under one flash a second, so it is safe for people sensitive to flicker. None when it cannot be made (the still header is used)."""
    import subprocess
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        exe = 'ffmpeg'
    on, off = render(kind, flag=flag, lit='flash'), render(kind, flag=flag, lit=False)
    if not on or not off:
        return None
    on, off = (Image.open(io.BytesIO(b)).convert('RGB') for b in (on, off))
    n = round(fps * beat)
    frames = []
    for i in range(n):
        t = i / n      # bright first, so a still preview shows the label; then a quick fall, a short dark and a quick rise
        level = 1 if t < .5 else 1 - (t - .5) / .14 if t < .64 else 0 if t < .82 else (t - .82) / .18
        frames.append(Image.blend(off, on, max(0, min(1, level))))
    if missiles:
        beats = 3
        words = _behind(on, kind)      # missiles pass behind the words, never over them
        shapes, light = [_missile(m[2] * 1.15) for m in MISSILES], Image.new('RGB', (W, H), (255, 226, 214) if kind == 'urgent' else (214, 232, 255))
        moving = []
        for i in range(n * beats):
            mask = ImageChops.multiply(_sky(shapes, i / (n * beats)), words).point(lambda v: int(v * .34))
            moving.append(Image.composite(light, frames[i % n], mask))
        frames, beats = moving, 1
    frames = [f.tobytes() for f in frames]
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'h.mp4')
        try:
            subprocess.run([exe, '-loglevel', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', str(fps), '-i', '-', '-an', '-c:v', 'libx264',
                            '-preset', 'veryfast', '-crf', '20', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', path], input=b''.join(frames * beats), check=True, timeout=20)
            with open(path, 'rb') as f:
                return f.read()
        except Exception:
            return None


HERE = os.path.dirname(os.path.abspath(__file__))
BOX = (120, 300, 1080, 965)     # where the headline may stand on the 1200 x 1200 card: left, top, right, bottom
SIZES = range(122, 63, -4)       # the largest size at which the whole headline fits; 64 px is still about 18 px on a small phone
NOT_TEXT = re.compile('[^\\w\\s\u064b-\u0652«»"“”()،؛:؟!.,…|%$€£/–—+°\'’&-]')


def clean_headline(t):
    t = re.sub(r'<[^>]+>', '', t or '').split('\n')[0]
    t = NOT_TEXT.sub('', html.unescape(t))
    return re.sub(r'\s+', ' ', re.sub(r'^\s*(?:عاجل|مقال|خبر)\s*\|\s*', '', t)).strip(' |')


def day(headline, body):
    """«حدث في مثل هذا اليوم» on the blue globe card (owner 2026-12-31 «بطاقات»): the date, then a row for each year. JPEG bytes, or None when it does not fit."""
    path = os.path.join(HERE, 'fonts', 'IBMPlexSansArabic-Bold.woff')
    label, _, date = clean_headline(headline).partition('|')
    label, date = label.strip(), date.strip()
    rows = [clean_headline(l) for l in re.sub(r'<[^>]+>', '', body or '').split('\n')]
    rows = [(m[1], m[2]) if (m := re.match(r'(\d{3,4})\s*:\s*(.+)', t)) else ('', t) for t in rows if t]
    if not label or not rows or not features.check('raqm') or not os.path.exists(path):
        return None
    img = Image.open(os.path.join(HERE, 'cards', 'news.jpg')).convert('RGB')
    d = ImageDraw.Draw(img)
    font = lambda n: ImageFont.truetype(path, n, layout_engine=ImageFont.Layout.RAQM)
    fl = font(54)
    wide = int(d.textlength(label, font=fl, direction='rtl')) + 72
    if wide > 860:
        return None
    d.rectangle((1080 - max(wide, 187), 120, 1080, 228), fill=(255, 255, 255))      # over the ready «خبر» label
    d.text((1080 - max(wide, 187) // 2, 172), label, font=fl, fill=(28, 52, 150), anchor='mm', direction='rtl')
    y0, bottom = 285, 960
    if date:
        d.text((1080, y0 + 60), date, font=font(100), fill=(255, 255, 255), anchor='rm', direction='rtl')
        y0 += 150
    for size in range(60, 39, -2):
        f, step, edge = font(size), int(size * 1.42), 1080 - int(size * 2.9)
        if any(d.textlength(w, font=f, direction='rtl') > edge - 120 for _, t in rows for w in t.split()):
            continue
        parts = [(yr, _wrap(d, t, f, (edge if yr else 1080) - 120, 99)) for yr, t in rows]
        text = sum(len(p) for _, p in parts) * step
        gap = min(56, (bottom - y0 - text) // max(1, len(parts) - 1)) if len(parts) > 1 else 0
        if text <= bottom - y0 and gap >= 20 or len(parts) == 1 and text <= bottom - y0:
            break
    else:
        return None
    y = y0
    for n, (yr, part) in enumerate(parts):
        if n:
            d.line((120, y - gap // 2, 1080, y - gap // 2), fill=(120, 150, 228), width=2)
        if yr:
            d.text((1080, y + step // 2), yr, font=f, fill=(255, 214, 102), anchor='rm')
        for line in part:
            d.text((edge if yr else 1080, y + step // 2), line, font=f, fill=(255, 255, 255), anchor='rm', direction='rtl')
            y += step
        y += gap
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=93)
    return out.getvalue()


def square(kind, headline, flag='', body=''):
    """Owner 2026-12-30: the square globe card she chose, with the headline on it. JPEG bytes, or None when it cannot be drawn whole.
    Owner 2026-12-30 «يا بنرجع للقبل او بطاقات»: a second line or grouped lines (body) stand on the card too, smaller, under the headline."""
    if kind == 'day':
        return day(headline, body)
    flag = (flag or '').split(':')[-1]
    headline = clean_headline(headline)
    rows = [(l.strip().startswith(('🔹', '📌')), clean_headline(l)) for l in re.sub(r'<[^>]+>', '', body or '').split('\n')]
    rows = [(b, t) for b, t in rows if t]
    path = os.path.join(HERE, 'fonts', 'IBMPlexSansArabic-Bold.woff')
    if not headline or not features.check('raqm') or not os.path.exists(path):
        return None
    img = Image.open(os.path.join(HERE, 'cards', (kind if kind in STYLES else 'news') + '.jpg')).convert('RGB')
    d = ImageDraw.Draw(img)
    font = lambda n: ImageFont.truetype(path, n, layout_engine=ImageFont.Layout.RAQM)
    left, top, right, bottom = BOX
    fits = lambda t, f, w: all(d.textlength(x, font=f, direction='rtl') <= w for x in t.split())
    for size in SIZES:
        f, step = font(size), int(size * 1.4)
        if not fits(headline, f, right - left):
            continue
        lines = _wrap(d, headline, f, right - left, 99)
        tall, small = len(lines) * step, []
        if rows:
            n2 = max(48, min(66, int(size * .72)))
            f2, step2, tall = font(n2), int(n2 * 1.4), tall + 34
            for dot, t in rows:
                w = right - left - (46 if dot else 0)
                if not fits(t, f2, w):
                    tall = 9999; break
                part = _wrap(d, t, f2, w, 99)
                small.append((dot, part)); tall += len(part) * step2 + 12
        if tall <= bottom - top:
            break
    else:
        return None
    y = min(400 if not rows else 330, bottom - tall)
    for n, line in enumerate(lines):
        d.text((right, y + n * step + step // 2), line, font=f, fill=(255, 255, 255), anchor='rm', direction='rtl')
    y += len(lines) * step + 34
    for dot, part in small:
        if dot:
            cx, cy = right - 13, y + step2 // 2
            d.polygon([(cx, cy - 13), (cx + 13, cy), (cx, cy + 13), (cx - 13, cy)], fill=(255, 255, 255))
        for line in part:
            d.text((right - (46 if dot else 0), y + step2 // 2), line, font=f2, fill=(255, 255, 255), anchor='rm', direction='rtl')
            y += step2
        y += 12
    if flag == 'IL':   # owner 2026-12-27: a map pin and the country's name instead of the Israeli flag
        pin, fp = _flag('📍', 60), font(52)
        x = 120
        d.text((x, 176), 'إسرائيل', font=fp, fill=(255, 255, 255), anchor='lm', direction='rtl')
        if pin is not None:
            img.paste(pin, (x + int(d.textlength('إسرائيل', font=fp, direction='rtl')) + 14, 176 - pin.height // 2), pin)
    elif flag:
        fl = _flag(flag, 104)
        if fl is not None:
            img.paste(fl, (120, 178 - fl.height // 2), fl)
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=93)
    return out.getvalue()


if __name__ == '__main__':                                # preview: python card.py
    for k, h, kl in [('urgent', 'الجيش الإسرائيلي يعلن اعتراض صاروخ أُطلق من اليمن باتجاه وسط إسرائيل', 'صفارات الإنذار دوّت في تل أبيب ومحيطها'),
                     ('news', 'وزير الخارجية التركي يلتقي نظيره الإيراني في أنقرة لبحث الملف السوري', 'المباحثات تناولت أمن الحدود والتجارة'),
                     ('article', 'هآرتس: الحرب على إيران غيّرت قواعد الردع في المنطقة لسنوات', 'يرى الكاتب أن حلفاء طهران باتوا أضعف')]:
        b = render(k, h, kl, flag={'urgent': 'PS', 'news': 'IL', 'article': ''}[k])
        open(f'card_{k}.png', 'wb').write(b) if b else print('no fonts/raqm')
