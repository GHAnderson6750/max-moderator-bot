# -*- coding: utf-8 -*-
"""Каркас MAX-бота: приветствие, меню, подключение канала, поддержка."""

import asyncio
import json
import logging
import os
from pathlib import Path

import aiohttp

# ---------- Конфигурация ----------

TOKEN = os.getenv("MAX_BOT_TOKEN", "").strip()
API_URL = "https://platform-api2.max.ru"  # актуальный домен Bot API
DATA_DIR = os.getenv("DATA_DIR", "/app/data")
MARKER_FILE = Path(DATA_DIR) / "marker.txt"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s",
)
log = logging.getLogger("bot")

session: aiohttp.ClientSession = None  # задаётся в main()

# ---------- Кнопки ----------

MENU_BUTTONS = [
    [
        ("📋 Меню", "menu"),
        ("🔗 Подключить канал", "connect_channel"),
    ],
    [
        ("🆘 Поддержка", "support"),
    ],
]


def keyboard_attachment(rows):
    return {
        "type": "inline_keyboard",
        "payload": {
            "buttons": [
                [{"type": "callback", "text": text, "payload": payload} for text, payload in row]
                for row in rows
            ]
        },
    }


# ---------- API ----------

async def api(method: str, params: dict | None = None, payload: dict | None = None):
    """Единая точка запросов к Bot API.

    Токен — в заголовке Authorization (без Bearer), не в query-параметре.
    """
    headers = {"Authorization": TOKEN}
    url = f"{API_URL}/{method}"
    try:
        if payload is None:
            resp = await session.get(url, params=params or {}, headers=headers)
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
    await api(
        "answers",
        params={"callback_id": callback_id},
        payload={"message": {"text": text}},
    )


# ---------- Тексты ----------

GREETING = (
    "Привет! Я — бот твоего канала 🤖\n\n"
    "Умею:\n"
    "• модерировать канал и бороться со спамом;\n"
    "• принимать заявки на барахолку;\n"
    "• считать просмотры рекламных постов (ИНН + erid).\n\n"
    "Выбирай действие:"
)

CONNECT_HINT = (
    "Подключение канала:\n"
    "1. Открой канал → «Администраторы» → «Добавить участника».\n"
    "2. Найди меня по имени и добавь.\n"
    "3. Назначь администратором — это нужно, чтобы удалять спам и читать посты.\n"
    "После этого напиши мне «Подключил» — проверю права и отчитаюсь."
)

SUPPORT_TEXT = "Поддержка: напишите админу в личные сообщения — отвечу как увижу."

# ---------- Логика ----------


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


async def handle_text(message: dict):
    recipient = message.get("recipient") or {}
    chat_id = recipient.get("chat_id")
    text = ((message.get("body") or {}).get("text") or "").strip()
    log.info("Сообщение в чат=%s: %r", chat_id, text[:60])
    if chat_id is None:
        return

    normalized = text.lower()
    if normalized in ("/start", "start", "старт", "/menu", "меню", "menu"):
        await send_text(chat_id, GREETING, buttons=MENU_BUTTONS)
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

    chat_id = None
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
                    await handle_text(update["message"])
                elif utype == "message_callback":
                    await handle_callback(update)
                else:
                    log.info("Апдейт типа %s — пропущен", utype)
            except Exception:
                log.exception("Ошибка обработки апдейта: %s",
                              json.dumps(update, ensure_ascii=False)[:400])

        marker = data.get("marker")
        if marker is not None:
            save_marker(marker)


async def main():
    global session
    if not TOKEN:
        log.error("MAX_BOT_TOKEN не задан!")
        return
    # В минимальном образе нет пакета ca-certificates, поэтому проверку
    # сертификата отключаем. Шифрование соединения при этом остаётся.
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

    try:
        await poll()
    finally:
        await session.close()


if __name__ == "__main__":
    asyncio.run(main())
