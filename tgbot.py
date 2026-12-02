"""Senvora buyurtma qabul qiluvchi Telegram bot.

Mijoz: xizmat tanlaydi -> loyihani yozadi (fayl/rasm/ovoz ham mumkin) -> muddat -> telefon -> tasdiqlaydi.
Egasi (ADMIN_ID): buyurtmani tugmalar bilan keladi, holatini oʻzgartiradi (mijozga xabar ketadi),
buyurtma yoki mijoz xabariga "Reply" qilib yozsa, javob mijozga yetadi.

Ishga tushirish: python tgbot.py   (TOKEN va ADMIN_ID shu fayl ichida)
"""
import json
import logging
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

try:
    import telegram  # noqa: F401
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "python-telegram-bot>=20"])

from telegram import InlineKeyboardButton as Btn
from telegram import InlineKeyboardMarkup as Markup
from telegram import (KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove,
                      Update)
from telegram.error import BadRequest
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, ConversationHandler, MessageHandler,
                          filters)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("senvora")

# >>> Tokenni shu yerga qoʻying (qoʻshtirnoq ichiga, boʻsh joysiz) <<<
TOKEN = os.environ.get("BOT_TOKEN") or "9178306821:AAGYQn9Xqbf895rs5w40EXRMBsy2N2LuqXc"
ADMIN_ID = int(os.environ.get("ADMIN_ID") or 8806995496)

if TOKEN == "SHU_YERGA_TOKEN_QOYING":
    sys.exit("Avval tgbot.py ichidagi TOKEN ga BotFather bergan tokenni qoʻying.")
CONTACT = os.environ.get("CONTACT_TEXT", "Savollar boʻlsa, shu yerning oʻziga yozing. Jamoamiz javob beradi.")
DB = Path(os.environ.get("DB_FILE", "orders.json"))

SERVICES = {
    "web": "Web sayt",
    "app": "Mobil ilova",
    "bot": "Telegram bot",
    "ai": "AI chatbot",
    "video": "Video montaj",
    "design": "Web dizayn",
    "other": "Boshqa",
}
DEADLINES = {
    "urgent": "Shoshilinch (1 hafta ichida)",
    "2w": "1–2 hafta",
    "1m": "1 oy",
    "flex": "Muhim emas",
}
STATUS = {
    "new": "🆕 Yangi",
    "accepted": "✅ Qabul qilindi",
    "progress": "🛠 Jarayonda",
    "done": "🎉 Tayyor",
    "rejected": "❌ Rad etildi",
}
SKIP = "Oʻtkazib yuborish"

WELCOME = (
    "Salom! Senvora ga xush kelibsiz.\n\n"
    "Biz dasturlash, video montaj, web dizayn va sunʼiy intellekt yechimlari bilan shugʻullanamiz. "
    "Buyurtma berish uchun pastdagi tugmani bosing."
)
SERVICES_TEXT = (
    "Xizmatlarimiz:\n\n"
    "• Dasturlash: web va mobil ilovalar, Telegram botlar, avtomatlashtirish\n"
    "• Video montaj: reels, reklama roliklari, YouTube\n"
    "• Web dizayn: brendingizga mos zamonaviy saytlar\n"
    "• AI yechimlar: chatbotlar va jarayonlarni avtomatlashtirish"
)

SERVICE, DETAILS, DEADLINE, PHONE, CONFIRM = range(5)


# ---------- Saqlash (oddiy JSON fayl) ----------
def load() -> dict:
    if DB.exists():
        return json.loads(DB.read_text("utf-8"))
    return {"counter": 0, "orders": {}, "map": {}}


def save(db: dict) -> None:
    if len(db["map"]) > 3000:  # eski yozuvlarni qirqamiz
        db["map"] = dict(list(db["map"].items())[-2000:])
    tmp = DB.with_suffix(".tmp")
    tmp.write_text(json.dumps(db, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(DB)


# ---------- Yordamchilar ----------
def menu_kb() -> Markup:
    return Markup([
        [Btn("📝 Buyurtma berish", callback_data="order")],
        [Btn("Xizmatlar", callback_data="services"), Btn("Buyurtmalarim", callback_data="mine")],
        [Btn("Aloqa", callback_data="contact")],
    ])


def back_kb() -> Markup:
    return Markup([[Btn("Bosh menyu", callback_data="menu")]])


async def show(update: Update, text: str, kb: Markup | None = None) -> None:
    q = update.callback_query
    if q:
        await q.answer()
        try:
            await q.edit_message_text(text, reply_markup=kb)
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                raise
    else:
        await update.effective_message.reply_text(text, reply_markup=kb)


def short(t: str, n: int = 1200) -> str:
    return t if len(t) <= n else t[:n] + "…"


def order_summary(o: dict) -> str:
    files = len(o.get("parts", []))
    return (
        f"Xizmat: {SERVICES[o['service']]}\n"
        f"Muddat: {DEADLINES[o['deadline']]}\n"
        f"Telefon: {o.get('phone', '—')}\n"
        f"Fayl/media: {files} ta\n\n"
        f"Tavsif:\n{short(o.get('text') or '—')}"
    )


def admin_text(no: str, r: dict) -> str:
    who = r["name"] + (f" (@{r['username']})" if r.get("username") else "")
    return (
        f"Buyurtma №{no}  |  {STATUS[r['status']]}\n"
        f"Mijoz: {who}\nid:{r['user_id']}\n\n"
        f"{order_summary(r)}\n\n"
        "Mijozga javob berish uchun shu xabarga Reply qiling."
    )


def admin_kb(no: str) -> Markup:
    return Markup([
        [Btn("✅ Qabul", callback_data=f"st:{no}:accepted"), Btn("🛠 Jarayonda", callback_data=f"st:{no}:progress")],
        [Btn("🎉 Tayyor", callback_data=f"st:{no}:done"), Btn("❌ Rad etish", callback_data=f"st:{no}:rejected")],
    ])


# ---------- Umumiy menyu ----------
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(WELCOME, reply_markup=menu_kb())


async def on_menu(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    data = update.callback_query.data
    if data == "menu":
        await show(update, WELCOME, menu_kb())
    elif data == "services":
        await show(update, SERVICES_TEXT, Markup([[Btn("📝 Buyurtma berish", callback_data="order")],
                                                  [Btn("Orqaga", callback_data="menu")]]))
    elif data == "contact":
        await show(update, CONTACT, back_kb())
    elif data == "mine":
        uid = str(update.callback_query.from_user.id)
        mine = [(no, r) for no, r in load()["orders"].items() if str(r["user_id"]) == uid]
        if not mine:
            await show(update, "Sizda hali buyurtma yoʻq.", back_kb())
            return
        lines = [f"№{no} — {SERVICES[r['service']]} — {STATUS[r['status']]}" for no, r in mine[-10:]]
        await show(update, "Buyurtmalaringiz:\n\n" + "\n".join(lines), back_kb())


# ---------- Buyurtma bosqichlari ----------
async def order_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    ctx.user_data["order"] = {"parts": []}
    rows, row = [], []
    for k, name in SERVICES.items():
        row.append(Btn(name, callback_data=f"svc:{k}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([Btn("Bekor qilish", callback_data="cancel")])
    await show(update, "1/4. Qaysi xizmat kerak?", Markup(rows))
    return SERVICE


async def pick_service(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    key = update.callback_query.data[4:]
    if key not in SERVICES:
        return SERVICE
    ctx.user_data.setdefault("order", {"parts": []})["service"] = key
    await show(
        update,
        f"Xizmat: {SERVICES[key]}\n\n2/4. Loyihangizni qisqacha yozing: nima kerak, qanday boʻlishi kerak.\n"
        "Xohlasangiz rasm, fayl yoki ovozli xabar ham yuborishingiz mumkin. "
        "Tugatgach «Davom etish» ni bosing.",
        Markup([[Btn("Bekor qilish", callback_data="cancel")]]),
    )
    return DETAILS


async def get_details(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    msg = update.message
    o = ctx.user_data.setdefault("order", {"parts": []})
    text = msg.text or msg.caption
    if text:
        o["text"] = (o.get("text", "") + "\n" + text).strip()
    if not msg.text:
        o["parts"].append((msg.chat_id, msg.message_id))
    await msg.reply_text(
        "Qabul qilindi. Yana qoʻshishingiz mumkin yoki davom eting.",
        reply_markup=Markup([[Btn("Davom etish ➡️", callback_data="next")],
                             [Btn("Bekor qilish", callback_data="cancel")]]),
    )
    return DETAILS


async def to_deadline(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    o = ctx.user_data.get("order", {})
    if not o.get("text") and not o.get("parts"):
        await update.callback_query.answer("Avval loyihangizni yozing", show_alert=True)
        return DETAILS
    rows = [[Btn(v, callback_data=f"dl:{k}")] for k, v in DEADLINES.items()]
    rows.append([Btn("Bekor qilish", callback_data="cancel")])
    await show(update, "3/4. Qancha muddatda kerak?", Markup(rows))
    return DEADLINE


async def pick_deadline(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    key = q.data[3:]
    if key not in DEADLINES:
        return DEADLINE
    ctx.user_data["order"]["deadline"] = key
    await show(update, f"Muddat: {DEADLINES[key]}")
    await q.message.reply_text(
        "4/4. Siz bilan bogʻlanish uchun telefon raqamingizni yuboring (tugma yoki qoʻlda yozing).",
        reply_markup=ReplyKeyboardMarkup(
            [[KeyboardButton("📱 Raqamni yuborish", request_contact=True)], [SKIP]],
            resize_keyboard=True, one_time_keyboard=True,
        ),
    )
    return PHONE


async def get_phone(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    msg = update.message
    if msg.contact:
        phone = msg.contact.phone_number
    else:
        t = msg.text.strip()
        if t == SKIP:
            phone = "Koʻrsatilmagan"
        elif len(re.sub(r"\D", "", t)) >= 9:
            phone = t
        else:
            await msg.reply_text("Raqam notoʻgʻri koʻrinadi. Qayta yozing yoki «Oʻtkazib yuborish» ni bosing.")
            return PHONE
    o = ctx.user_data["order"]
    o["phone"] = phone
    await msg.reply_text("Maʼlumotlar olindi.", reply_markup=ReplyKeyboardRemove())
    await msg.reply_text(
        "Buyurtmangizni tekshiring:\n\n" + order_summary(o),
        reply_markup=Markup([[Btn("✅ Yuborish", callback_data="confirm")],
                             [Btn("Bekor qilish", callback_data="cancel")]]),
    )
    return CONFIRM


async def confirm(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    o = ctx.user_data.pop("order", None)
    if not o or "deadline" not in o:
        await show(update, "Buyurtma topilmadi. Qaytadan boshlang.", menu_kb())
        return ConversationHandler.END

    user = q.from_user
    db = load()
    db["counter"] += 1
    no = str(db["counter"])
    rec = {
        "user_id": user.id, "name": user.full_name, "username": user.username,
        "service": o["service"], "deadline": o["deadline"], "phone": o.get("phone", "—"),
        "text": o.get("text", ""), "parts": o["parts"], "status": "new",
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    db["orders"][no] = rec
    if ADMIN_ID:
        try:
            head = await ctx.bot.send_message(ADMIN_ID, admin_text(no, rec), reply_markup=admin_kb(no))
            db["map"][str(head.message_id)] = user.id
            for chat_id, mid in rec["parts"]:
                c = await ctx.bot.copy_message(ADMIN_ID, chat_id, mid)
                db["map"][str(c.message_id)] = user.id
        except Exception:
            log.exception("Buyurtmani adminga yuborib boʻlmadi (admin botga /start bosganmi?)")
    save(db)
    await show(update, f"Buyurtmangiz №{no} qabul qilindi. Tez orada siz bilan bogʻlanamiz.\n\n"
                       "Qoʻshimcha savol boʻlsa, shu yerga yozing.", back_kb())
    return ConversationHandler.END


async def cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    ctx.user_data.pop("order", None)
    if update.callback_query:
        await show(update, WELCOME, menu_kb())
    else:
        await update.message.reply_text("Bekor qilindi.", reply_markup=ReplyKeyboardRemove())
        await update.message.reply_text(WELCOME, reply_markup=menu_kb())
    return ConversationHandler.END


# ---------- Admin: holatni oʻzgartirish ----------
async def on_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if q.from_user.id != ADMIN_ID:
        await q.answer("Ruxsat yoʻq", show_alert=True)
        return
    _, no, st = q.data.split(":")
    db = load()
    rec = db["orders"].get(no)
    if not rec or st not in STATUS:
        await q.answer("Buyurtma topilmadi", show_alert=True)
        return
    rec["status"] = st
    save(db)
    await q.answer("Yangilandi")
    try:
        await q.edit_message_text(admin_text(no, rec), reply_markup=admin_kb(no))
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise
    try:
        await ctx.bot.send_message(rec["user_id"], f"Buyurtma №{no} holati: {STATUS[st]}")
    except Exception:
        log.warning("Mijozga xabar ketmadi (id=%s)", rec["user_id"])


# ---------- Oddiy xabarlar: mijoz <-> admin ----------
async def on_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    user = update.effective_user
    if not ADMIN_ID:
        await msg.reply_text("Xabaringiz qabul qilindi. Rahmat!", reply_markup=menu_kb())
        return

    if user.id == ADMIN_ID:
        src = msg.reply_to_message
        uid = None
        if src:
            uid = load()["map"].get(str(src.message_id))
            if not uid:
                m = re.search(r"id:(\d+)", src.text or src.caption or "")
                uid = int(m.group(1)) if m else None
        if not uid:
            await msg.reply_text("Mijozga javob berish uchun uning buyurtmasi yoki xabariga Reply qiling.")
            return
        try:
            await ctx.bot.copy_message(int(uid), msg.chat_id, msg.message_id)
            await msg.reply_text("Yuborildi.")
        except Exception as e:  # mijoz botni bloklagan boʻlishi mumkin
            await msg.reply_text(f"Yuborib boʻlmadi: {e}")
        return

    who = user.full_name + (f" (@{user.username})" if user.username else "")
    db = load()
    head = await ctx.bot.send_message(ADMIN_ID, f"Xabar: {who}\nid:{user.id}\n\nJavob berish uchun Reply qiling.")
    copy = await ctx.bot.copy_message(ADMIN_ID, msg.chat_id, msg.message_id)
    db["map"][str(head.message_id)] = user.id
    db["map"][str(copy.message_id)] = user.id
    save(db)
    await msg.reply_text("Xabaringiz qabul qilindi. Tez orada javob beramiz.", reply_markup=menu_kb())


def main() -> None:
    app = Application.builder().token(TOKEN).build()

    order_flow = ConversationHandler(
        entry_points=[CallbackQueryHandler(order_start, pattern="^order$"),
                      CommandHandler("order", order_start)],
        states={
            SERVICE: [CallbackQueryHandler(pick_service, pattern=r"^svc:")],
            DETAILS: [CallbackQueryHandler(to_deadline, pattern="^next$"),
                      MessageHandler(~filters.COMMAND, get_details)],
            DEADLINE: [CallbackQueryHandler(pick_deadline, pattern=r"^dl:")],
            PHONE: [MessageHandler(filters.CONTACT | (filters.TEXT & ~filters.COMMAND), get_phone)],
            CONFIRM: [CallbackQueryHandler(confirm, pattern="^confirm$")],
        },
        fallbacks=[CallbackQueryHandler(cancel, pattern="^(cancel|menu)$"),
                   CommandHandler(["cancel", "start", "menu"], cancel)],
        allow_reentry=True,
    )

    app.add_handler(order_flow)
    app.add_handler(CommandHandler(["start", "help", "menu"], start))
    app.add_handler(CallbackQueryHandler(on_status, pattern=r"^st:\d+:\w+$"))
    app.add_handler(CallbackQueryHandler(on_menu, pattern="^(menu|services|contact|mine)$"))
    app.add_handler(MessageHandler(~filters.COMMAND & filters.ChatType.PRIVATE, on_message))
    log.info("Senvora buyurtma boti ishga tushdi")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
