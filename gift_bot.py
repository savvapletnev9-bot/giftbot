"""
Юзербот-раздатчик подарков в Telegram-чате (как у #снялцепи).

Работает от ТВОЕГО аккаунта: следит за чатом, на рандом выбирает сообщение,
отвечает "Ты выиграл ..." и дарит подарок с твоего баланса звёзд.

ЗАЩИТА ОТ МИНУСА: бот ведёт "копилку". Каждое платное сообщение добавляет в неё
часть дохода. Подарок выдаётся, только если в копилке хватает звёзд на него.

Ключи можно задать тремя способами (любой):
  1) переменные окружения API_ID, API_HASH, CHAT, SESSION_STRING (для bothost)
  2) файл config.json (его создаёт setup.sh)
  3) прямо в настройках ниже

Копилка и статистика сохраняются ещё и в твоё «Избранное» (сообщение #giftbot_state),
поэтому не пропадут, даже если хостинг сотрёт файлы при перезапуске.
"""

import asyncio
import json
import logging
import os
import random
import sys
import time
from datetime import date

from telethon import TelegramClient, events, functions, types
from telethon.errors import RPCError
from telethon.helpers import add_surrogate, del_surrogate
from telethon.sessions import StringSession

# ======================= НАСТРОЙКИ =======================
API_ID = 1234567                  # с https://my.telegram.org -> API development tools
API_HASH = "твой_api_hash"
SESSION = "gift_session"          # файл сессии — никому не отдавай!
SESSION_STRING = ""               # строка сессии из login.py (для bothost) — никому не отдавай!

CHAT = "username_твоего_чата"     # @username чата без @ (или числовой id)

# --- экономика ---
YOUR_SHARE = 0.85      # какая доля звёзд с платного сообщения доходит до тебя
PAYOUT_RATIO = 0.55    # какую часть дохода раздаём подарками (остальное — твой плюс)
                       # 0.55 -> людям возвращается ~47% потраченного (у Снял цепи ~30%)
WIN_CHANCE = 0.06      # шанс, что сообщение выиграет (если в копилке хватает)
GUARANTEE_EVERY = 15   # если N сообщений подряд без выигрыша — подарок выпадет точно
                       # (если в копилке хватает хотя бы на мишку)
START_BANK = 150       # стартовые звёзды в копилке для раскрутки (вложение)

# --- подарки: (эмодзи, цена в звёздах, вес редкости, название в ответе) ---
# Чем больше вес — тем чаще выпадает. Шампанское и алмаз — редкие.
GIFTS = [
    ("🧸", 15,  60, "Мишка"),
    ("🌹", 25,  30, "Роза"),
    ("🍾", 50,   7, "Шампанское"),
    ("💎", 100,  3, "Алмаз"),
]

# --- подписи к подарку: выбирается случайно, None = без подписи ---
COMMENTS = [None, None, "дефаю", "другу", "от #мойчат 🖤", "залутал 😎"]
ANON_CHANCE = 0.0      # шанс отправить подарок анонимно (0 = всегда от твоего имени)

# --- ограничения ---
USER_COOLDOWN_HOURS = 0    # 0 = один человек может выигрывать сколько угодно раз
DAILY_GIFT_LIMIT = 100     # максимум подарков в день

WIN_PICTURE = "win.jpg"    # картинка к ответу (лежит рядом со скриптом)
OWNER_TAG = "@vomeru"      # от кого подарок
WIN_TEXT = (
    "🎉 Поздравляю!\n"
    "🎁 Ты выиграл <b>{name}</b> {emoji} от {owner}\n"
    "✅ Подарок отправлен.\n\n"
    "🚨 пишите сообщения в чате, и получайте возможность так же залутать подарки"
)

# --- ПРЕМИУМ-ЭМОДЗИ (нужен Telegram Premium на аккаунте) ---
# Обычный эмодзи -> id премиум-эмодзи, которым его заменить. 0 = оставить обычный.
# Как узнать id: запусти скрипт, отправь нужные премиум-эмодзи себе в «Избранное»,
# и скрипт ответит их id. Скопируй их сюда.
PREMIUM_EMOJI = {
    "🎉": 0,
    "🎁": 0,
    "✅": 0,
    "🚨": 0,
    "🧸": 0,
    "🌹": 0,
    "🍾": 0,
    "💎": 0,
}
STATE_FILE = "gift_state.json"

# --- открытая статистика (чтобы люди видели, что подарки реально выдаются) ---
STATS_COMMANDS = ("/подарки", "!подарки", "/stats")
STATS_COOLDOWN_SEC = 60    # отвечать на команду не чаще раза в минуту
# =========================================================

# Ключи и чат можно не вписывать сюда: setup.sh спросит их и сохранит в config.json
if os.path.exists("config.json"):
    with open("config.json", encoding="utf-8") as _f:
        _cfg = json.load(_f)
    API_ID = int(_cfg["api_id"])
    API_HASH = _cfg["api_hash"]
    CHAT = _cfg["chat"]
    SESSION_STRING = _cfg.get("session_string", SESSION_STRING)

API_ID = int(os.environ.get("API_ID") or API_ID)
API_HASH = os.environ.get("API_HASH") or API_HASH
CHAT = (os.environ.get("CHAT") or CHAT).lstrip("@")
SESSION_STRING = (os.environ.get("SESSION_STRING") or SESSION_STRING).strip()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("giftbot")

client = TelegramClient(StringSession(SESSION_STRING) if SESSION_STRING else SESSION,
                        API_ID, API_HASH)
lock = asyncio.Lock()
gift_ids: dict[str, int] = {}   # эмодзи -> id подарка в каталоге Telegram


# ---------- сохранение состояния (копилка, статистика) ----------
STATE_TAG = "#giftbot_state"
state: dict = {}
state_msg_id = None
cloud_dirty = False


def default_state() -> dict:
    return {"bank": START_BANK, "income": 0, "spent": 0, "gifts": 0,
            "day": str(date.today()), "day_count": 0, "last_win": {},
            "premium": {}, "updated": 0}


def load_local_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


async def load_cloud_state():
    """Ищет сохранённую копилку в «Избранном»."""
    global state_msg_id
    async for m in client.iter_messages("me", search=STATE_TAG, limit=10):
        if m.out and (m.raw_text or "").startswith(STATE_TAG):
            try:
                data = json.loads(m.raw_text[len(STATE_TAG):])
            except ValueError:
                continue
            state_msg_id = m.id
            return data
    return None


def save_state() -> None:
    global cloud_dirty
    state["updated"] = time.time()
    if USER_COOLDOWN_HOURS <= 0:
        state["last_win"] = {}
    else:
        limit = time.time() - USER_COOLDOWN_HOURS * 3600
        state["last_win"] = {k: v for k, v in state["last_win"].items() if v > limit}
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
    except OSError:
        pass
    cloud_dirty = True


async def save_cloud_state() -> None:
    """Сохраняет копилку в «Избранное» (переживает удаление файлов на хостинге)."""
    global state_msg_id, cloud_dirty
    text = STATE_TAG + "\n" + json.dumps(state, ensure_ascii=False)
    try:
        if state_msg_id:
            await client.edit_message("me", state_msg_id, text, parse_mode=None)
        else:
            m = await client.send_message("me", text, parse_mode=None)
            state_msg_id = m.id
        cloud_dirty = False
    except RPCError as e:
        if "MESSAGE_NOT_MODIFIED" in str(e):
            cloud_dirty = False
        elif "MESSAGE_ID_INVALID" in str(e) or "MESSAGE_EDIT" in str(e):
            state_msg_id = None  # сообщение удалили — создадим новое в следующий раз
        else:
            log.error("Не удалось сохранить копилку в Избранное: %s", e)


async def cloud_saver_loop() -> None:
    while True:
        await asyncio.sleep(30)
        if cloud_dirty:
            await save_cloud_state()


# ---------- работа с подарками ----------
def _gift_emojis(g) -> list:
    """Эмодзи, к которым привязан стикер подарка (из любых атрибутов с полем alt)."""
    alts = []
    for a in (getattr(getattr(g, "sticker", None), "attributes", None) or []):
        alt = getattr(a, "alt", None)
        if alt:
            alts.append(alt.replace("\ufe0f", ""))
    return alts


async def load_gift_ids() -> None:
    """Находит в каталоге Telegram id нужных подарков по эмодзи и цене."""
    res = await client(functions.payments.GetStarGiftsRequest(hash=0))
    catalog = []
    for g in getattr(res, "gifts", []) or []:
        price = getattr(g, "stars", None)
        if price is None or getattr(g, "sold_out", False) or getattr(g, "limited", False):
            continue
        catalog.append((g.id, price, _gift_emojis(g)))
    log.info("Каталог обычных подарков: %s",
             ", ".join(f"{p}⭐ {''.join(a) or '?'}" for _, p, a in catalog))

    used = set()
    for emoji, price, _, name in GIFTS:
        want = emoji.replace("\ufe0f", "")
        same_price = [c for c in catalog if c[1] == price and c[0] not in used]
        exact = [c for c in same_price if any(want in a for a in c[2])]
        chosen = (exact or same_price or [None])[0]
        if chosen:
            gift_ids[emoji] = chosen[0]
            used.add(chosen[0])
            how = "" if exact else " (такого эмодзи нет — беру другой подарок за ту же цену)"
            log.info("Подарок %s %s (%s ⭐) -> id %s%s", emoji, name, price, chosen[0], how)
        else:
            log.warning("Нет обычных подарков за %s ⭐ — %s не будет выпадать", price, name)


def pick_gift(bank: float):
    """Случайный подарок по весам, но только из тех, на что хватает копилки."""
    pool = [g for g in GIFTS if g[0] in gift_ids and g[1] <= bank]
    if not pool:
        return None
    return random.choices(pool, weights=[g[2] for g in pool])[0]


async def get_balance() -> int:
    st = await client(functions.payments.GetStarsStatusRequest(peer=types.InputPeerSelf()))
    bal = st.balance
    return bal.amount if hasattr(bal, "amount") else int(bal)


async def send_gift(user, emoji: str) -> None:
    comment = random.choice(COMMENTS)
    invoice = types.InputInvoiceStarGift(
        peer=await client.get_input_entity(user),
        gift_id=gift_ids[emoji],
        hide_name=random.random() < ANON_CHANCE,
        message=types.TextWithEntities(text=comment, entities=[]) if comment else None,
    )
    form = await client(functions.payments.GetPaymentFormRequest(invoice=invoice))
    await client(functions.payments.SendStarsFormRequest(form_id=form.form_id, invoice=invoice))


def premiumize(text: str) -> str:
    """Заменяет обычные эмодзи на премиум (если для них указан id)."""
    mapping = {**PREMIUM_EMOJI, **state.get("premium", {})}
    for plain, emoji_id in mapping.items():
        if emoji_id:
            text = text.replace(plain, f'<tg-emoji emoji-id="{emoji_id}">{plain}</tg-emoji>')
    return text


def reset_day_if_needed() -> None:
    if state["day"] != str(date.today()):
        state["day"], state["day_count"], state["day_spent"] = str(date.today()), 0, 0
        state["day_by_gift"] = {}


def user_can_win(user_id: int) -> bool:
    reset_day_if_needed()
    if state["day_count"] >= DAILY_GIFT_LIMIT:
        return False
    last = state["last_win"].get(str(user_id))
    return not (last and time.time() - last < USER_COOLDOWN_HOURS * 3600)


# ---------- обработка сообщений ----------
@client.on(events.NewMessage(chats=CHAT, incoming=True))
async def on_message(event):
    msg = event.message
    sender = await event.get_sender()
    if not isinstance(sender, types.User) or sender.bot:
        return

    paid = getattr(msg, "paid_message_stars", None) or 0
    if not paid:
        return  # бесплатные сообщения (например, от админов) не участвуют

    async with lock:
        # пополняем копилку с каждого платного сообщения
        state["income"] += paid * YOUR_SHARE
        state["bank"] += paid * YOUR_SHARE * PAYOUT_RATIO
        save_state()

        state["since_win"] = state.get("since_win", 0) + 1
        guaranteed = state["since_win"] >= GUARANTEE_EVERY
        if not guaranteed and random.random() > WIN_CHANCE:
            return
        if not user_can_win(sender.id):
            return
        gift = pick_gift(state["bank"])
        if gift is None:
            return  # в копилке пока мало — ждём следующие сообщения
        emoji, price, _, name = gift

        try:
            if await get_balance() < price:
                log.warning("На аккаунте мало звёзд — пропускаю")
                return
            await send_gift(sender, emoji)
        except RPCError as e:
            log.error("Не удалось подарить %s: %s", sender.id, e)
            return

        state["bank"] -= price
        state["spent"] += price
        state["gifts"] += 1
        state["day_count"] += 1
        state["since_win"] = 0
        state["day_spent"] = state.get("day_spent", 0) + price
        by_gift = state.setdefault("day_by_gift", {})
        by_gift[emoji] = by_gift.get(emoji, 0) + 1
        state["last_win"][str(sender.id)] = time.time()
        save_state()
        log.info("🎁 %s %s -> %s | копилка %.1f | доход %.0f, потрачено %d",
                 emoji, name, sender.first_name, state["bank"], state["income"], state["spent"])

    text = premiumize(WIN_TEXT.format(name=name, emoji=emoji, owner=OWNER_TAG))
    picture = WIN_PICTURE if WIN_PICTURE and os.path.exists(WIN_PICTURE) else None
    await event.reply(text, file=picture, parse_mode="html")
    await save_cloud_state()


last_stats_reply = 0.0


@client.on(events.NewMessage(chats=CHAT))  # и от участников, и от тебя самого
async def on_stats(event):
    """Команда /подарки — показывает, сколько подарков выдано. Для доверия людей."""
    global last_stats_reply
    text = (event.raw_text or "").strip().lower()
    if not text.startswith(STATS_COMMANDS):
        return
    if time.time() - last_stats_reply < STATS_COOLDOWN_SEC:
        return
    last_stats_reply = time.time()
    reset_day_if_needed()

    lines = [f"{e} {n}: {state.get('day_by_gift', {}).get(e, 0)}" for e, _, _, n in GIFTS]
    await event.reply(
        "📊 <b>Подарки сегодня</b>\n"
        f"🎁 Выдано: <b>{state['day_count']}</b> на <b>{state.get('day_spent', 0)} ⭐</b>\n"
        + "\n".join(lines) +
        f"\n\n🏆 За всё время: <b>{state['gifts']}</b> подарков на <b>{state['spent']} ⭐</b>",
        parse_mode="html",
    )


PREMIUM_ORDER = ["🎉", "🎁", "✅", "🚨", "🧸", "🌹", "🍾", "💎"]


@client.on(events.NewMessage(chats="me", outgoing=True))
async def premium_emoji_setup(event):
    """Настройка премиум-эмодзи прямо из Telegram, без правки файла.

    Отправь себе в «Избранное»:  !эмодзи  и затем 8 премиум-эмодзи по порядку:
    🎉 🎁 ✅ 🚨 🧸 🌹 🍾 💎  — бот сам запомнит и начнёт их использовать.
    """
    if (event.raw_text or "").startswith(STATE_TAG):
        return
    raw = add_surrogate(event.raw_text or "")  # Telegram считает позиции в UTF-16
    ids = [e.document_id for e in (event.message.entities or [])
           if isinstance(e, types.MessageEntityCustomEmoji)]
    if not ids:
        return
    if (event.raw_text or "").strip().lower().startswith("!эмодзи"):
        premium = state.setdefault("premium", {})
        for plain, doc_id in zip(PREMIUM_ORDER, ids):
            premium[plain] = doc_id
        save_state()
        await save_cloud_state()
        done = " ".join(PREMIUM_ORDER[:len(ids)])
        await event.reply(f"✅ Сохранил премиум-эмодзи для: {done}\nТеперь они будут в сообщениях о выигрыше.")
    else:
        found = [del_surrogate(raw[e.offset:e.offset + e.length])
                 for e in event.message.entities
                 if isinstance(e, types.MessageEntityCustomEmoji)]
        lines = [f'"{ch}": {doc_id},' for ch, doc_id in zip(found, ids)]
        await event.reply("id премиум-эмодзи:\n" + "\n".join(lines) +
                          "\n\nЧтобы бот их использовал, напиши: !эмодзи и 8 эмодзи по порядку "
                          + " ".join(PREMIUM_ORDER))


async def main():
    if not SESSION_STRING and not os.path.exists(SESSION + ".session") and not sys.stdin.isatty():
        log.error("Нет входа в аккаунт: задай SESSION_STRING (получи её через login.py)")
        return
    await client.start()
    if "--login" in sys.argv:   # только вход в аккаунт (для setup.sh)
        me = await client.get_me()
        print(f"Вход выполнен: {me.first_name}")
        await client.disconnect()
        return
    global state
    local, cloud = load_local_state(), await load_cloud_state()
    candidates = [x for x in (local, cloud) if x]
    state = max(candidates, key=lambda x: x.get("updated", 0)) if candidates else default_state()
    for k, v in default_state().items():
        state.setdefault(k, v)
    save_state()
    await save_cloud_state()
    asyncio.create_task(cloud_saver_loop())

    await load_gift_ids()
    me = await client.get_me()
    log.info("Запущен как %s | баланс %s ⭐ | копилка %.1f ⭐",
             me.first_name, await get_balance(), state["bank"])
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
