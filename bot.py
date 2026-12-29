import asyncio
import os
import aiohttp

API = "https://platform-api.max.ru"
TOKEN = os.environ["MAX_BOT_TOKEN"]
MARKER = 0


def kb_menu():
    return [{
        "type": "inline_keyboard",
        "payload": {"buttons": [
            [{"type": "callback", "text": "рџ“‹ РњРµРЅСЋ", "payload": "menu"}],
            [{"type": "callback", "text": "рџ”— РџРѕРґРєР»СЋС‡РёС‚СЊ РєР°РЅР°Р»", "payload": "connect"}],
            [{"type": "link", "text": "рџ† РџРѕРґРґРµСЂР¶РєР°", "url": "https://t.me/РІР°С€Р°_РїРѕРґРґРµСЂР¶РєР°"}],
        ]},
    }]


def kb_connected():
    return [{
        "type": "inline_keyboard",
        "payload": {"buttons": [
            [{"type": "callback", "text": "вљ™пёЏ РќР°СЃС‚СЂРѕР№РєРё", "payload": "settings"}],
        ]},
    }]


async def api(session, method, payload=None, params=None):
    async with session.request("POST" if payload else "GET", f"{API}{method}",
                               params=params, json=payload,
                               headers={"Authorization": TOKEN,
                                        "Content-Type": "application/json"}) as r:
        data = await r.json()
        if r.status == 429:
            await asyncio.sleep(1)
            return await api(session, method, payload, params)
        return data


async def send(session, chat_id, text, keyboard=None):
    body = {"text": text[:4000]}
    if keyboard:
        body["attachments"] = keyboard
    return await api(session, "/messages", body, {"chat_id": chat_id})


async def answer_callback(session, callback_id):
    await api(session, "/answers", {"callback_id": callback_id})


WELCOME = ("Р‘Р°СЂР°С…РѕР»РєР° РњРѕРґРµСЂР°С‚РѕСЂ MAX\n\n"
           "РќР°СЃС‚СЂРѕР№РєРё РјРѕРґРµСЂР°С†РёРё, СЃС‚Р°С‚РёСЃС‚РёРєР° Рё Р»РѕРіРё вЂ” РІ СЌС‚РѕРј Р±РѕС‚Рµ.\n"
           "Р§С‚РѕР±С‹ РїРѕРґРєР»СЋС‡РёС‚СЊ РєР°РЅР°Р», РґРѕР±Р°РІСЊС‚Рµ Р±РѕС‚Р° Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂРѕРј "
           "Рё РЅР°Р¶РјРёС‚Рµ В«РџРѕРґРєР»СЋС‡РёС‚СЊ РєР°РЅР°Р»В» РЅРёР¶Рµ.\n\n"
           "РџРѕС‡С‚Р° РїРѕРґРґРµСЂР¶РєРё: major.maksimov@mail.ru")


async def handle(session, update):
    utype = update.get("update_type")
    if utype == "message_created":
        msg = update["message"]
        chat_id = msg["recipient"]["chat_id"]
        text = (msg.get("body") or {}).get("text", "")
        if text.strip().lower() in ("/start", "start", "старт"):
            await send(session, chat_id, WELCOME, kb_menu())
    elif utype == "message_callback":
        cb = update["callback"]
        chat_id = cb["message"]["recipient"]["chat_id"]
        payload = cb.get("payload", "")
        await answer_callback(session, cb["callback_id"])
        if payload == "menu":
            await send(session, chat_id, WELCOME, kb_menu())
        elif payload == "connect":
            data = await api(session, "/chats", params={"types": "channel"})
            channels = data.get("chats", [])
            if channels:
                names = ", ".join(c.get("title", "?") for c in channels)
                await send(session, chat_id,
                           f"Р“РѕС‚РѕРІРѕ, РєР°РЅР°Р» РїРѕРґРєР»СЋС‡РµРЅ: {names}", kb_connected())
            else:
                await send(session, chat_id,
                           "РЇ РЅРµ РІРёР¶Сѓ РЅРё РѕРґРЅРѕРіРѕ РєР°РЅР°Р»Р°, РіРґРµ СЏ Р°РґРјРёРЅ.\n"
                           "Р”РѕР±Р°РІСЊС‚Рµ РјРµРЅСЏ Р°РґРјРёРЅРёСЃС‚СЂР°С‚РѕСЂРѕРј РєР°РЅР°Р»Р° "
                           "Рё РЅР°Р¶РјРёС‚Рµ РєРЅРѕРїРєСѓ РµС‰С‘ СЂР°Р·.")
        elif payload == "settings":
            await send(session, chat_id, "Р Р°Р·РґРµР» РЅР°СЃС‚СЂРѕРµРє (РІ СЂР°Р·СЂР°Р±РѕС‚РєРµ)")


async def main():
    global MARKER
    async with aiohttp.ClientSession() as session:
        me = await api(session, "/me")
        print(f"Р‘РѕС‚ Р·Р°РїСѓС‰РµРЅ: {me.get('name', '?')} | user_id: {me.get('user_id')}")
        while True:
            try:
                data = await api(session, "/updates",
                                 params={"marker": MARKER, "time_offset": 30,
                                         "update_types": "message_created,message_callback"})
            except (asyncio.TimeoutError, aiohttp.ClientError):
                continue
            MARKER = data.get("marker", MARKER)
            for upd in data.get("updates", []):
                try:
                    await handle(session, upd)
                except Exception as e:
                    print("РћС€РёР±РєР° РѕР±СЂР°Р±РѕС‚РєРё:", e)

asyncio.run(main())
