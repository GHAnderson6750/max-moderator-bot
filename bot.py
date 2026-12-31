# -*- coding: utf-8 -*-
"""Бот «GHAnderson порядок» для MAX.

Скелет: приветствие, кнопка «Открыть» (мини-приложение), меню,
подключение канала, поддержка. Секции модерации — заглушки,
наполняем по мере разработки.
"""

import asyncio
import json
import logging
import os
from pathlib import Path

import aiohttp
from aiohttp import web

# ============================================================
# 1. КОНФИГУРАЦИЯ
# ============================================================

TOKEN = os.getenv("MAX_BOT_TOKEN", "").strip()
API_URL = "https://platform-api2.max.ru"  # актуальный домен Bot API
DATA_DIR = os.getenv("DATA_DIR", "/app/data")
PORT = int(os.getenv("PORT", "3000"))
MARKER_FILE = Path(DATA_DIR) / "marker.txt"
STATIC_DIR = Path(__file__).parent

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s",
)
log = logging.getLogger("bot")

session: aiohttp.ClientSession = None  # задаётся в main()

# ============================================================
# 2. КЛАВИАТУРЫ (кнопки меню)
# ============================================================
# Формат кнопки: ("текст", {"type": "callback", "payload": "..."})
#                ("текст", {"type": "link", "url": "..."})
#                ("текст", {"type": "open_app"})
# Кнопка open_app открывает мини-приложение бота. В поле web_app
# передаётся username бота-владельца (без @), адрес приложения
# подключается на платформе партнёров business.max.ru -> «Чат-боты».


def kb(text, payload):
    return (text, {"type": "callback", "payload": payload})


APP_URL = "https://bot-1798558064-7715-ghanderson.bothost.tech/app"
APP_NAME = "se1000016591_1_bot"
OPEN_APP = ("Открыть", {"type": "open_app", "web_app": APP_NAME})

MENU_BUTTONS = [
    [OPEN_APP],                        # запуск мини-приложения
    [
        kb("📋 Меню", "menu"),
        kb("🔗 Подключить канал", "connect_channel"),
    ],
    [
        kb("💬 Поддержка", "support"),
    ],
]


def keyboard_attachment(rows):
    return {
        "type": "inline_keyboard",
        "payload": {
            "buttons": [
                [
                    {"text": text, **spec} if isinstance(spec, dict)
                    else {"type": "callback", "text": text, "payload": spec}
                    for text, spec in row
                ]
                for row in rows
            ]
        },
    }

# ============================================================
# 3. API-СЛОЙ
# ============================================================


async def api(method: str, params: dict | None = None,
              payload: dict | None = None, method_verb: str = "GET"):
    """Единая точка запросов к Bot API (GET / POST / DELETE, обработка 429).

    Токен — в заголовке Authorization (без Bearer), не в query-параметре.
    """
    headers = {"Authorization": TOKEN}
    url = f"{API_URL}/{method}"
    try:
        if payload is None and method_verb == "GET":
            resp = await session.get(url, params=params or {}, headers=headers)
        elif payload is None:
            resp = await session.delete(url, params=params or {}, headers=headers)
        else:
            resp = await session.post(url, params=params or {}, json=payload, headers=headers)
    except Exception as exc:
        log.error("Сеть при вызове %s: %s: %s", method, type(exc).__name__, exc)
        return None

    if resp.status == 429:
        try:
            wait = int(resp.headers.get("Retry-After") or 60)
        except ValueError:
            wait = 60
        log.warning("HTTP 429 от MAX (лимит запросов) — пауза %s сек", wait)
        return {"__rate_limited__": wait}

    if resp.status >= 300:
        try:
            body = (await resp.text())[:300]
        except Exception:
            body = ""
        log.error("API %s -> HTTP %s: %s", method, resp.status, body)
        return None

    try:
        data = await resp.json(content_type=None)
    except Exception:
        log.error("API %s: ответ не разобрать как JSON", method)
        return None

    if not data.get("success", True):
        log.error("API %s -> %s", method, json.dumps(data, ensure_ascii=False)[:300])
    return data


async def send_text(chat_id: int, text: str, buttons=None):
    payload = {"text": text}
    if buttons:
        payload["attachments"] = [keyboard_attachment(buttons)]
    data = await api("messages", params={"chat_id": chat_id}, payload=payload)
    if data is None or not data.get("success", True):
        log.error("Не удалось отправить сообщение в чат %s", chat_id)
    return data


async def answer_callback(callback_id: str, text: str):
    if not callback_id:
        return
    await api("answers", params={"callback_id": callback_id}, payload={"text": text})

# ============================================================
# 4. МОДЕРАЦИЯ [ЗАГЛУШКА] — наполняем следующим шагом
# ============================================================

DEFAULT_RULES = {
    "stopwords": [],       # стоп-слова, строчными
    "block_links": True,   # удалять сообщения со ссылками
    "block_caps": False,   # удалять КАПС
    "warn_limit": 3,       # предупреждений до кика
    "flood_msgs": 5,       # антифлуд: N сообщений
    "flood_window": 10,    # за M секунд
}


def load_rules(chat_id: int) -> dict:
    """[ЗАГЛУШКА] Правила чата. Пока — значения по умолчанию."""
    return dict(DEFAULT_RULES)


def save_rule(chat_id: int, **kwargs):
    """[ЗАГЛУШКА] Обновление одного правила с записью на диск."""
    pass


def check_message(text: str, chat_id: int, user_id: int) -> str | None:
    """[ЗАГЛУШКА] Причина нарушения ('ссылка', 'стоп-слово', 'капс',
    'флуд', 'повтор') или None."""
    return None


def bump_warning(chat_id: int, user_id: int) -> int:
    """[ЗАГЛУШКА] +1 к счётчику нарушений, возвращает новое значение."""
    return 0


async def delete_message(chat_id: int, mid: str):
    """[ЗАГЛУШКА] Удаление сообщения (лимит MAX: 2 удаления/сек на чат)."""
    pass


async def kick_member(chat_id: int, user_id: int, block: bool = False):
    """[ЗАГЛУШКА] Исключение участника (block=true — бан в чатах по ссылке)."""
    pass


async def is_admin(chat_id: int, user_id: int) -> bool:
    """[ЗАГЛУШКА] Проверка админства с кэшем."""
    return False


async def moderate(message: dict) -> bool:
    """[ЗАГЛУШКА] Реакция на нарушение. True — сообщение обработано."""
    return False

# ============================================================
# 5. ТЕКСТЫ И МЕНЮ
# ============================================================

GREETING = (
    "«GHAnderson порядок» — всегда на страже!\n\n"

    "Охраняет ваши группы (чаты) и каналы в MAX 24/7.\n\n"

    "Что умеет «GHAnderson порядок»:\n"
    "• Убирает с предупреждением: спам, рекламу, мат, любые ссылки, "
    "дубли, репосты, флуд и рейды\n"
    "• Следит за правилами, приветствиями, ночным режимом, лимитами "
    "и обязательной подпиской\n"
    "• Дублирует посты параллельно в другие ваши группы (чаты) и каналы\n"
    "• Помогает со статистикой, опросами, журналом действий и ручной модерацией\n"
    "• Считает просмотры рекламы для отчётности в ОРД — и многое другое\n\n"

    "Как подключить за минуту:\n"
    "1. Добавьте «GHAnderson порядок» в группу (чат) или канал.\n"
    "2. Назначьте его администратором с доступом: писать посты, "
    "редактировать чужие посты, удалять чужие посты и закреплять посты.\n"
    "3. Напишите в группе (чате) или канале «Старт» (от имени владельца "
    "или админа) — или перешлите сюда любое сообщение из чата или канала.\n\n"

    "Все настройки — в мини-приложении.\n\n"

    "Используя бота, вы принимаете пользовательское соглашение. "
    "Подробнее об обработке данных — в политике обработки данных."
)

CONNECT_HINT = (
    "Подключение канала:\n"
    "1. Открой канал > «Администраторы» > «Добавить участника».\n"
    "2. Найди меня по имени и добавь.\n"
    "3. Назначь администратором — это нужно, чтобы удалять спам и читать посты.\n"
    "После этого напиши мне «Подключил» — проверю права и отчитаюсь."
)

SUPPORT_TEXT = "Поддержка: напишите админу в личные сообщения — отвечу как увижу."

# ============================================================
# 6. ОБРАБОТЧИКИ
# ============================================================


def norm(text: str) -> str:
    """Приводит команду к канону: без регистра, пробелов и знаков препинания."""
    cleaned = text.strip().casefold()
    return cleaned.strip(" !.,;:!?-—«»\"'()[]")


async def handle_text(message: dict):
    recipient = message.get("recipient") or {}
    chat_id = recipient.get("chat_id")
    chat_type = (recipient.get("chat_type") or "").lower()
    text = ((message.get("body") or {}).get("text") or "").strip()
    log.info("Сообщение в чат=%s (тип=%s): %r", chat_id, chat_type, text[:60])
    if chat_id is None:
        return

    normalized = norm(text)

    if chat_type in ("group", "channel"):
        # В группах молчим: команды модерации добавим, когда наполним секцию 4.
        return

    if normalized in ("/start", "start", "старт", "/старт",
                      "/menu", "меню", "menu"):
        await send_text(chat_id, GREETING, buttons=MENU_BUTTONS)
    elif normalized in ("подключил", "подключил канал", "готово", "проверь"):
        # Пробуем прочитать чат: если бот добавлен — ответ придёт.
        # TODO: сверить поле админства с реальным ответом API по логам.
        chat_info = await api(f"chats/{chat_id}")
        if chat_info and chat_info.get("success", True):
            chat = chat_info.get("chat") or {}
            is_admin = bool(chat.get("is_admin"))
            if is_admin:
                await send_text(chat_id, "Права на месте ✅ Спам удалю, посты прочту.")
            else:
                await send_text(chat_id, "Я в канале, но без прав администратора. "
                                         "Назначь меня админом и напиши «Проверь» ещё раз.")
        else:
            await send_text(chat_id, "Пока не вижу канал: я не добавлен или ошибка API. "
                                     "Проверь шаги и попробуй ещё раз.")
    elif normalized.startswith("подключ"):
        await send_text(chat_id, CONNECT_HINT)
    else:
        await send_text(chat_id, "Не понял 🤔 Нажми «📋 Меню» или напиши /start.")


async def handle_callback(update: dict):
    # В MAX объект callback — брат объекта message на верхнем уровне апдейта,
    # а не вложен в message. chat_id берём из callback.message, с запасным вариантом.
    cb = update.get("callback") or {}
    payload = cb.get("payload", "")
    callback_id = cb.get("callback_id", "")

    msg = cb.get("message") or update.get("message") or {}
    recipient = msg.get("recipient") or {}
    chat_id = recipient.get("chat_id")

    user = (cb.get("user") or {}).get("user_id")
    log.info("Нажата кнопка: %r (chat_id=%s, user_id=%s)", payload, chat_id, user)

    await answer_callback(callback_id, "Принято")

    if chat_id is None:
        log.warning("В апдейте нет chat_id: %s", json.dumps(update, ensure_ascii=False)[:400])
        return

    if payload == "menu":
        await send_text(chat_id, GREETING, buttons=MENU_BUTTONS)
    elif payload == "connect_channel":
        await send_text(chat_id, CONNECT_HINT)
    elif payload == "support":
        await send_text(chat_id, SUPPORT_TEXT)
    else:
        await send_text(chat_id, "Неизвестная кнопка 🤔")


async def handle_join(update: dict):
    """[ЗАГЛУШКА] Приветствие нового участника (message_chat_member_added)."""
    log.info("Апдейт о новом участнике — обработчик появится позже")

# ============================================================
# 7. ВЕБ-СЕРВЕР ДЛЯ МИНИ-ПРИЛОЖЕНИЯ
# ============================================================


async def serve_index(request):
    return web.FileResponse(STATIC_DIR / "index.html")


async def start_web():
    app = web.Application()
    app.router.add_get("/", lambda r: web.HTTPFound("/app"))
    app.router.add_get("/app", serve_index)
    app.router.add_static("/app/", STATIC_DIR)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    log.info("Мини-приложение раздаётся на /app (порт %s)", PORT)

# ============================================================
# 8. ЦИКЛ ПОЛЛИНГА
# ============================================================


def load_marker() -> int:
    try:
        return int(MARKER_FILE.read_text())
    except Exception:
        return 0


def save_marker(value: int) -> None:
    try:
        MARKER_FILE.parent.mkdir(parents=True, exist_ok=True)
        MARKER_FILE.write_text(str(value))
    except Exception:
        pass


async def poll():
    marker = load_marker()
    log.info("Long polling начат, marker=%s", marker)
    while True:
        params = {"timeout": 30}
        if marker:
            params["marker"] = marker
        data = await api("updates", params=params)

        if isinstance(data, dict) and "__rate_limited__" in data:
            await asyncio.sleep(max(60, data["__rate_limited__"]))
            continue

        if not data:
            await asyncio.sleep(10)
            continue

        for update in data.get("updates", []):
            try:
                utype = update.get("update_type")
                if utype == "message_created":
                    handled = await moderate(update["message"])
                    if not handled:
                        await handle_text(update["message"])
                elif utype == "message_callback":
                    await handle_callback(update)
                elif utype == "message_chat_member_added":
                    await handle_join(update)
                else:
                    log.info("Апдейт типа %s — пропущен", utype)
            except Exception:
                log.exception("Ошибка обработки апдейта: %s",
                              json.dumps(update, ensure_ascii=False)[:400])

        marker = data.get("marker")
        if marker is not None:
            save_marker(marker)

# ============================================================
# 9. ЗАПУСК
# ============================================================


async def main():
    global session
    if not TOKEN:
        log.error("MAX_BOT_TOKEN не задан!")
        return
    # В минимальном образе нет пакета ca-certificates, поэтому проверку
    # сертификата отключаем. Шифрование соединения при этом остаётся.
    # TODO: добавить ca-certificates в Dockerfile и убрать ssl=False.
    session = aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(ssl=False)
    )

    # Проверяем токен с терпением: если MAX просит подождать (429),
    # пробуем снова, а не падаем и не провоцируем новый шквал запросов.
    me = None
    for attempt in range(5):
        me = await api("me")
        if isinstance(me, dict) and "__rate_limited__" in me:
            wait = max(60, me["__rate_limited__"])
            log.warning("MAX просит паузу %s сек, попытка %s/5", wait, attempt + 1)
            await asyncio.sleep(wait)
            continue
        if me and me.get("name"):
            break
        if me is None:
            await asyncio.sleep(15)
            continue
        break

    if me and me.get("name"):
        log.info("Бот запущен: %s", me.get("name"))
    elif me:
        log.error("Ответ /me: %s", json.dumps(me, ensure_ascii=False)[:300])
        log.error("Токен неверный или отозван. Бот остановлен.")
        await session.close()
        return

    await start_web()
    try:
        await poll()  # поллинг и веб-сервер живут в одном процессе
    finally:
        await session.close()


if __name__ == "__main__":
    asyncio.run(main())
