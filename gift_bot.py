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
from datetime import date, datetime, timedelta, timezone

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
    ("🧸", 15,  43, "Мишка"),
    ("💝", 15,  42, "Сердечко"),
    ("🌹", 25,  10, "Роза"),
    ("🍾", 50,   3, "Шампанское"),
    ("💎", 100,  2, "Алмаз"),
]

# Редкие подарки: каждый выпадает не чаще одного раза за N дней (остальное время — мишки)
RARE_COOLDOWN_DAYS = {"🌹": 7, "🍾": 7, "💎": 7}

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
    "💝": 0,
}
STATE_FILE = "gift_state.json"
PAUSE_TEXT = "⏸ Подарки ненадолго на паузе — скоро пополню звёзды и продолжим 🎁"

# --- открытая статистика (чтобы люди видели, что подарки реально выдаются) ---
STATS_COMMANDS = ("/подарки", "!подарки", "/stats")
TOP_COMMANDS = ("/топ", "!топ", "/top")

# --- отчёты и управление ---
TZ_HOURS = 10              # твой часовой пояс (Владивосток = UTC+10)
DAILY_REPORT_HOUR = 23     # во сколько присылать дневной отчёт в «Избранное»
UNPAUSE_TEXT = "▶️ Подарки снова в игре! Пишите — и залутайте 🎁"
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
logging.getLogger("telethon").setLevel(logging.WARNING)  # убираем служебный шум из логов

client = TelegramClient(StringSession(SESSION_STRING) if SESSION_STRING else SESSION,
                        API_ID, API_HASH)
lock = asyncio.Lock()
gift_ids: dict[str, int] = {}   # эмодзи -> id подарка в каталоге Telegram


# ---------- сохранение состояния (копилка, статистика) ----------
STATE_TAG = "#giftbot_state"
state: dict = {}
state_msg_id = None
cloud_dirty = False


TZ = timezone(timedelta(hours=TZ_HOURS))


def today() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d")


def default_state() -> dict:
    return {"bank": START_BANK, "income": 0, "spent": 0, "gifts": 0,
            "day": today(), "day_count": 0, "last_win": {},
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
    winners = state.get("winners", {})
    if len(winners) > 30:  # держим только топ-30, чтобы состояние влезало в одно сообщение
        top = sorted(winners.items(), key=lambda kv: kv[1]["stars"], reverse=True)[:30]
        state["winners"] = dict(top)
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
    now = time.time()
    last_rare = state.get("last_rare", {})
    pool = [g for g in GIFTS if g[0] in gift_ids and g[1] <= bank
            and now - last_rare.get(g[0], 0) >= RARE_COOLDOWN_DAYS.get(g[0], 0) * 86400]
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
    if state["day"] != today():
        state["day"], state["day_count"], state["day_spent"] = today(), 0, 0
        state["day_income"], state["day_msgs"] = 0, 0
        state["day_by_gift"] = {}


def user_can_win(user_id: int) -> bool:
    reset_day_if_needed()
    if state["day_count"] >= DAILY_GIFT_LIMIT:
        return False
    last = state["last_win"].get(str(user_id))
    return not (last and time.time() - last < USER_COOLDOWN_HOURS * 3600)


last_alert = 0.0


async def low_balance_alert(balance) -> None:
    """Пишет тебе в Избранное (не чаще раза в час) и один раз — в чат."""
    global last_alert
    if time.time() - last_alert > 3600:
        last_alert = time.time()
        try:
            await client.send_message("me", f"⚠️ giftbot: на балансе {balance} ⭐ — не хватает на подарки. Пополни «Мои звёзды».")
        except Exception as e:
            log.error("Не смог отправить предупреждение: %r", e)
    if not state.get("paused_notice"):
        state["paused_notice"] = True
        save_state()
        try:
            await client.send_message(CHAT, PAUSE_TEXT)
        except Exception as e:
            log.error("Не смог написать о паузе в чат: %r", e)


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
        reset_day_if_needed()
        state["income"] += paid * YOUR_SHARE
        state["bank"] += paid * YOUR_SHARE * PAYOUT_RATIO
        state["day_income"] = state.get("day_income", 0) + paid * YOUR_SHARE
        state["day_msgs"] = state.get("day_msgs", 0) + 1
        save_state()
        if state.get("manual_pause"):
            log.info("💬 %s⭐ от %s — раздача на паузе (!старт чтобы включить)", paid, sender.first_name)
            return

        state["since_win"] = state.get("since_win", 0) + 1
        guaranteed = state["since_win"] >= GUARANTEE_EVERY
        log.info("💬 %s⭐ от %s | копилка %.1f ⭐ | без выигрыша %d/%d",
                 paid, sender.first_name, state["bank"], state["since_win"], GUARANTEE_EVERY)
        if not guaranteed and random.random() > WIN_CHANCE:
            return
        if not user_can_win(sender.id):
            log.info("Лимит подарков на сегодня — пропускаю")
            return
        gift = pick_gift(state["bank"])
        if gift is None:
            log.info("Выигрыш, но в копилке мало (%.1f ⭐) — ждём следующие сообщения", state["bank"])
            return
        emoji, price, _, name = gift

        try:
            balance = await get_balance()
            if balance < price:
                log.warning("Выигрыш, но на личном балансе %s ⭐ (нужно %s) — пропускаю", balance, price)
                await low_balance_alert(balance)
                return
            await send_gift(sender, emoji)
        except Exception as e:
            log.error("Не удалось подарить %s (%s): %r", sender.first_name, sender.id, e)
            return
        was_paused = state.get("paused_notice")
        state["paused_notice"] = False
        if was_paused:
            try:
                await client.send_message(CHAT, UNPAUSE_TEXT)
            except Exception as e:
                log.error("Не смог написать о возобновлении: %r", e)
        if emoji in RARE_COOLDOWN_DAYS:
            state.setdefault("last_rare", {})[emoji] = time.time()

        state["bank"] -= price
        state["spent"] += price
        state["gifts"] += 1
        state["day_count"] += 1
        state["since_win"] = 0
        state["day_spent"] = state.get("day_spent", 0) + price
        by_gift = state.setdefault("day_by_gift", {})
        by_gift[emoji] = by_gift.get(emoji, 0) + 1
        state["last_win"][str(sender.id)] = time.time()
        w = state.setdefault("winners", {}).setdefault(str(sender.id), {"name": "", "count": 0, "stars": 0})
        w["name"] = (sender.first_name or "")[:20]
        w["count"] += 1
        w["stars"] += price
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
        f"\n\n🏆 За всё время: <b>{state['gifts']}</b> подарков на <b>{state['spent']} ⭐</b>"
        f"\n🎯 До гарантированного подарка: <b>{max(GUARANTEE_EVERY - state.get('since_win', 0), 0)}</b> сообщ.",
        parse_mode="html",
    )


last_top_reply = 0.0


@client.on(events.NewMessage(chats=CHAT))
async def on_top(event):
    """Команда /топ — самые везучие участники."""
    global last_top_reply
    text = (event.raw_text or "").strip().lower()
    if not text.startswith(TOP_COMMANDS) or time.time() - last_top_reply < STATS_COOLDOWN_SEC:
        return
    last_top_reply = time.time()
    top = sorted(state.get("winners", {}).values(), key=lambda w: w["count"], reverse=True)[:10]
    if not top:
        await event.reply("🏆 Пока никто не выигрывал — будь первым!")
        return
    medals = ["🥇", "🥈", "🥉"] + ["▫️"] * 7
    lines = [f"{m} {w['name'] or 'аноним'} — {w['count']} подарк." for m, w in zip(medals, top)]
    await event.reply("🏆 <b>Самые везучие</b>\n\n" + "\n".join(lines), parse_mode="html")


def owner_report(title: str, balance) -> str:
    reset_day_if_needed()
    profit_day = state.get("day_income", 0) - state.get("day_spent", 0)
    profit_all = state["income"] - state["spent"]
    return (
        f"{title}\n\n"
        f"Сегодня: {state.get('day_msgs', 0)} платн. сообщ., доход {state.get('day_income', 0):.0f} ⭐, "
        f"подарков {state['day_count']} на {state.get('day_spent', 0)} ⭐ → итог {profit_day:+.0f} ⭐\n"
        f"Всего: доход {state['income']:.0f} ⭐, подарков {state['gifts']} на {state['spent']} ⭐ → итог {profit_all:+.0f} ⭐\n\n"
        f"Личный баланс (на подарки): {balance} ⭐\n"
        f"Копилка: {state['bank']:.1f} ⭐ | без выигрыша {state.get('since_win', 0)}/{GUARANTEE_EVERY}\n"
        f"Раздача: {'⏸ на паузе' if state.get('manual_pause') else '▶️ включена'}"
    )


OWNER_HELP = (
    "🤖 Команды giftbot (пиши сюда, в «Избранное»):\n"
    "!статус — доход, расходы, прибыль, баланс\n"
    "!пауза — остановить раздачу подарков\n"
    "!старт — включить раздачу\n"
    "!эмодзи + премиум-эмодзи — настроить эмодзи\n"
    "В чате: /подарки — статистика, /топ — самые везучие"
)


@client.on(events.NewMessage(chats="me", outgoing=True))
async def owner_commands(event):
    cmd = (event.raw_text or "").strip().lower()
    if cmd in ("!помощь", "!help", "!команды"):
        await event.reply(OWNER_HELP)
    elif cmd in ("!статус", "!status"):
        await event.reply(owner_report("📊 Статус giftbot", await get_balance()))
    elif cmd in ("!пауза", "!pause"):
        state["manual_pause"] = True
        save_state()
        await save_cloud_state()
        await event.reply("⏸ Раздача подарков на паузе. Доход и копилка продолжают считаться. !старт — включить.")
    elif cmd in ("!старт", "!start"):
        state["manual_pause"] = False
        save_state()
        await save_cloud_state()
        await event.reply("▶️ Раздача подарков включена.")


async def daily_report_loop() -> None:
    """Каждый вечер присылает отчёт в «Избранное»."""
    while True:
        await asyncio.sleep(60)
        now = datetime.now(TZ)
        if now.hour == DAILY_REPORT_HOUR and state.get("report_day") != today():
            state["report_day"] = today()
            save_state()
            try:
                await client.send_message("me", owner_report(f"🌙 Отчёт за {today()}", await get_balance()))
            except Exception as e:
                log.error("Не смог отправить отчёт: %r", e)


PREMIUM_ORDER = ["🎉", "🎁", "✅", "🚨", "🧸", "🌹", "🍾", "💎", "💝"]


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
    asyncio.create_task(daily_report_loop())

    await load_gift_ids()
    me = await client.get_me()
    log.info("Запущен как %s | баланс %s ⭐ | копилка %.1f ⭐ | подарков всего %s на %s ⭐",
             me.first_name, await get_balance(), state["bank"], state["gifts"], state["spent"])
    try:
        await client.send_message("me", "✅ giftbot запущен. Напиши !помощь — список команд.")
    except Exception:
        pass
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
