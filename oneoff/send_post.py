"""One-off: owner 2026-12-26 asked to send this discussion post to NAYA for approval."""
import os, json, requests
TEXT = """<b>🇱🇧 سؤال للنقاش</b>

احتجاجات منذ أسابيع، وطرق مقطوعة، ومطار يعلّق رحلاته، وانقسام حول السلاح والقضاء ودور الدولة.

<b>إلى أين يتجه لبنان برأيكم؟</b>

1️⃣ تسوية سياسية تهدّئ الشارع
2️⃣ استمرار الشلل دون حسم
3️⃣ تصعيد أوسع في الداخل
4️⃣ بداية فعلية لتثبيت سلطة الدولة

💬 شاركونا رأيكم في التعليقات

@GlobeWireNews
#لبنان #سؤال_للنقاش"""
KEYBOARD = json.dumps({'inline_keyboard': [[{'text': '✅ Approve', 'callback_data': 'ok'}, {'text': '✏️ Edit', 'callback_data': 'ed'}, {'text': '❌ Reject', 'callback_data': 'no'}]]})
tok, chat = os.environ['TELEGRAM_BOT_TOKEN'].strip(), os.environ['TELEGRAM_CHAT_ID'].strip()
r = requests.post(f'https://api.telegram.org/bot{tok}/sendMessage', data={'chat_id': chat, 'text': TEXT, 'parse_mode': 'HTML', 'reply_markup': KEYBOARD}, timeout=30)
print('status', r.status_code, r.json().get('ok'))
