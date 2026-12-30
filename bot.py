import os, json, asyncio, re, traceback, tempfile, time, datetime, html
import aiohttp
from pathlib import Path
from maxapi import Bot, Dispatcher
from maxapi.types import MessageCreated, MessageEdited, InputMedia

bot = Bot(os.getenv("BOT_TOKEN"))
dp = Dispatcher()

# --- Локальное время и цвета в консоли ---
_real_print = print

# Включает поддержку цветов в консоли Windows
if os.name == "nt":
    os.system("")

_RESET = "\033[0m"

# Ключевая фраза в строке -> цвет (приоритет сверху вниз)
_COLOR_RULES = (
    ("новое сообщение", "\033[1;96m"),   # ярко-голубой
    ("пост принят", "\033[1;96m"),
    ("OK:", "\033[1;92m"),               # ярко-зелёный
    ("удалено", "\033[1;93m"),           # жёлтый
    ("[NOCAP]", "\033[1;93m"),
    ("[SPLIT]", "\033[1;93m"),
    ("[FWD]", "\033[1;93m"),
    ("[SERV]", "\033[1;93m"),
    ("[STOP]", "\033[1;93m"),
    ("[LINK]", "\033[1;96m"),            # ссылка в канале — голубой
    ("[ADMIN]", "\033[1;92m"),           # админский пропуск — зелёный
    ("[DUMP]", "\033[1;93m"),            # дамп структуры сообщения — жёлтый
    ("[BAN]", "\033[1;93m"),
    ("напоминание", "\033[1;93m"),
    ("ОШИБКА", "\033[1;91m"),            # красный
    ("[DEL]", "\033[1;91m"),
    ("КРИТИЧЕСКАЯ", "\033[1;91m"),
    ("ошибка", "\033[1;91m"),
)

try:
    from zoneinfo import ZoneInfo
    _TZ = ZoneInfo("Asia/Novosibirsk")
except Exception:
    _TZ = None  # tzdata не установлен — берём системные часы

def print(*args, **kwargs):
    kwargs.setdefault("flush", True)  # сразу выдавать строки в docker logs и панель
    line = " ".join(str(a) for a in args)
    color = ""
    for frag, c in _COLOR_RULES:
        if frag in line:
            color = c
            break
    now = datetime.datetime.now(_TZ) if _TZ else datetime.datetime.now()
    stamp = now.strftime("%H:%M:%S")
    if color:
        _real_print(f"{color}{stamp} {line}{_RESET}", **kwargs)
    else:
        _real_print(f"{stamp} {line}", **kwargs)

# --- Папка баз данных ---
# На Bothost базы должны лежать в /app/data: эта папка СОХРАНЯЕТСЯ при
# перезаливке архива и перезапуске бота. Платформа сама передаёт путь
# переменной DATA_DIR. Дома DATA_DIR не задана — базы остаются рядом
# с bot.py, как раньше. Если базы ещё не в постоянной папке, а лежат
# рядом с кодом (как после распаковки архива) — бот сам перенесёт их.

DATA_DIR = Path(os.getenv("DATA_DIR", "."))

try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass


def read_text_smart(path):
    """Читает файл в любой кодировке: UTF-8, затем Windows-1251,
    иначе заменяет нечитаемые символы — бот не падает."""
    data = path.read_bytes()
    for enc in ("utf-8", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def load_json_or(path, default):
    """Читает базу; повреждённый или чужой-кодировки файл не роняет бот."""
    if not path.exists():
        return default
    try:
        return json.loads(read_text_smart(path))
    except Exception as e:
        print(f"[DB] база {path.name} не читается ({e!r}) — стартую с пустой")
        return default


def _db_path(filename):
    """Возвращает путь к базе в постоянной папке. При первом запуске,
    если файла ещё нет в DATA_DIR, но он лежит рядом с bot.py —
    копирует его туда в UTF-8 (разовая миграция старых баз)."""
    target = DATA_DIR / filename
    try:
        if not target.exists():
            local = Path(__file__).resolve().parent / filename
            if local.exists() and local.resolve() != target.resolve():
                text = read_text_smart(local)
                try:
                    json.loads(text)
                except Exception:
                    print(f"[DB] база {filename} не похожа на JSON — миграцию пропускаю")
                else:
                    target.write_text(text, encoding="utf-8")
                    print(f"[DB] база {filename} перенесена в {target} (UTF-8)")
    except Exception as e:
        print(f"[DB] проблема с базой {filename}: {e!r} — стартую с пустой базой")
    return target


DB = _db_path("posted.json")
ADS_DB = _db_path("ads.json")
REMIND_DB = _db_path("reminds.json")
EDITS_DB = _db_path("edits.json")
PENDING_DB = _db_path("pending.json")
posted = set(load_json_or(DB, []))
reminds = load_json_or(REMIND_DB, {})
edits_map = load_json_or(EDITS_DB, {})
pending_map = load_json_or(PENDING_DB, {})

# --- Учёт просмотров рекламных постов ---
# ad_stats.json: по каждому рекламному посту канала храним просмотры по месяцам.
# Ключ — mid поста в канале. Значения — заготовка под строку показов
# в разаллокации click.ru за отчётный месяц.
AD_STATS_DB = _db_path("ad_stats.json")
ad_stats = load_json_or(AD_STATS_DB, {})

VIEWS_POLL_INTERVAL = 6 * 3600  # раз в 6 часов снимаем просмотры и обновляем отчёт

def save_ad_stats():
    AD_STATS_DB.write_text(json.dumps(ad_stats, ensure_ascii=False))

def current_month():
    now = datetime.datetime.now(_TZ) if _TZ else datetime.datetime.now()
    return now.strftime("%Y-%m")

def month_title(key):
    months = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль",
              "август", "сентябрь", "октябрь", "ноябрь", "декабрь")
    try:
        y, m = key.split("-")
        return f"{months[int(m) - 1]} {y}"
    except Exception:
        return key

def month_key_of(date_str):
    return (date_str or "")[:7]

def fmt_num(n):
    return f"{n:,}".replace(",", " ")

# Теги, с которых пост уходит в канал (порядок — как в подсказках)
ALLOWED_TAGS = (
    "#продам", "#куплю", "#отдам", "#приму", "#сниму",
    "#обмен", "#анонс", "#потеряшка", "#реклама",
)
TAG_RE = re.compile(
    r"#(" + "|".join(t.lstrip("#") for t in ALLOWED_TAGS) + r")\b",
    re.IGNORECASE,
)
GROUP_ID = -76247039175305
CHANNEL_ID = -82750673873545
DAILY_LIMIT = 3
GROUP_URL = "https://max.ru/join/5aEWxjRiK5jv1RDBm-5Is8BxA5xx-cRPnhWylLjpmyI"
CHANNEL_URL = "https://max.ru/se1000016591_biz"
AD_LOG_CHAT_ID = -82765290367625
AD_INFO_URL = "https://max.ru/join/HaOcdxhqxuZoC9Iqf8l5I3lO8kU1sMo0YztqOip6b6k"
OWNER_URL = "https://max.ru/u/f9LHodD0cOKh64HmakyiVwTLmfUN9vZjTlspoKq-fcq_dYHOjhtyDlzie2A"
OWNER_NAME = "GHAnderson"
REMINDER_LIFETIME = 100  # через сколько секунд удалить напоминание (5-10 мин: 300-600)

# True — оплаченная реклама (#реклама) не подчиняется дневному лимиту и антидубликату:
# сколько раз заказчик прислал пост за день, столько раз он уходит в канал.
# Обычные объявления при этом живут по прежним правилам (3 поста в день, без дублей).
ADS_SKIP_LIMITS = True

# True — после публикации поста бот отвечает под ним в группе ссылкой «Ссылка в канале»
CHANNEL_LINK_ENABLED = True

# Сколько секунд после отправки поста ставить «Ссылку в канале».
# Врезка из объявления делает реплай самодостаточным, поэтому лимит терпимый.
# Хочешь сутки — ставь 86400.
LINK_MAX_AGE = 3600  # час: тег добавили правкой позже — ссылка всё равно появится

# TTL кэша проверки участников: после этого срока проверка выполняется заново
CACHE_TTL = 600

# Окно (секунд), в котором фото и текст, присланные РАЗДЕЛЬНО, считаются одним постом:
# пересылка из другой группы приходит в MAX двумя сообщениями подряд за секунды,
# поэтому 5 минут хватает с запасом. Меньше/больше — меняйте цифру.
SPLIT_WINDOW = 300

# Максимальный размер скачиваемого фото/видео и таймаут загрузки
MAX_PHOTO_BYTES = 100 * 1024 * 1024  # видео бывают тяжёлыми, лимит поднят
PHOTO_TIMEOUT = 120  # видео качаются дольше фото, таймаут поднят

# Сколько секунд хранить сообщение без хештега, чтобы удалить его после выхода поста с тегом
PENDING_LIFETIME = 24 * 3600

# True — удалять пост неучастника молча; False — удалять и вежливо подсказывать вступить
SILENT_DELETE = False

# True — удалять посты с #услуги из группы; False — оставлять с напоминанием
SERVICES_DELETE = True

# --- Блокировка рекламы без маркировки ---
# True — пост с #реклама без ИНН/ERID удаляется из группы с отказом.
# Реклама с ИНН/ERID не проверяется ни на что, кроме маркировки: стоп-слова,
# посторонние ссылки, лимиты и дубли её не трогают.
AD_REQUIRE_INFO = True

# ID админов: их сообщения бот не удаляет, на них не действуют никакие правила.
# Впиши сюда через запятую ещё и второго админа, если он появится.
ADMIN_IDS = {
    39276169,
}

# Mid'ы сообщений, которые чистка ОБЯЗАНА сохранить (страховка поверх закрепа).
# Пример: PURGE_KEEP_MIDS.add(-76247000000000)  # закреп с правилами

# --- Стоп-слова и посторонние ссылки ---
# Пост с любым из этих слов удаляется из группы, автору уходит приглашение
# написать владельцу (GHAnderson) — узнает цены и условия рекламы.
# Сравнение по границе слова, регистр не важен. Новые слова дописывай
# в конец списка: "слово", через запятую.
STOP_WORDS = (
    "bitcoin", "btc", "ethereum", "ethereumclassic", "hype", "pump",
    "бобровая настойка", "в канале", "делаю рассылку", "изготовлю на заказ",
    "набираю заказы", "отправка", "приму заявки", "принимаем заказы",
    "принимаем заявки", "принимаю заказы", "ремонт холодильников",
    "сады победы", "сдаю", "центр победа", "авторассылка", "админ",
    "активная ссылка", "акция", "арбитражу криптовалют", "биткоин",
    "быстрые займы", "в группу", "вебинар", "вейп", "вейпом", "вейпы",
    "вклад", "вложение", "возврат денег", "воздушку под пульку", "вступайте",
    "вывод денег", "вывод средств", "выплаты каждый день", "выплаты сразу",
    "высокие выплаты", "газовые котлы", "гарантированная оплата",
    "гарантированный доход", "гарантия дохода", "гуру", "дамп",
    "депиляции", "депиляция", "депозит", "депозитный", "для заказа", "еду",
    "ежедневные выплаты", "ежемесячные выплаты", "жми", "забой по предзаказу",
    "забой при наборе", "займ", "закол по набору", "закрытый канал",
    "запускаем новые", "зарабатывать на крипте", "зарабатывать на криптовалюте",
    "заработок от", "зарегистрируйся", "заходите", "инвестирование",
    "инвестируй", "инвестиции", "кешбек", "кликай", "консультацию",
    "консультация", "красивыми бровками", "кредит", "крипта", "криптовалюта",
    "куратор", "курс", "курсы", "кэшбэк", "лайфхак", "лайфхаки", "личка",
    "марафон", "массовой рассылки", "мастер наращивания", "матрица",
    "ментор", "метод", "методы заработка", "микрозайм", "на длительный срок",
    "набираем заказы", "напрокат", "наставник", "наставничество",
    "настойку бобра", "наш салон", "наша группа", "ногтей", "обслуживание",
    "обучение заработку", "окупаемость", "онлайн заработок",
    "онлайн-заработок", "онлайн-казино", "оружие", "памп", "пампинг",
    "партнерка", "пассивный заработок", "перевозки", "перейди по ссылке",
    "перейти в группу", "перейти в нашу новую группу", "переходи в лс",
    "пирамида", "платный канал", "пневматическую винтовку", "под заказ",
    "подписка на канал", "посетите", "приветственный бонус", "приводи друзей",
    "приглашай друзей", "приниаю заказы", "принимаю заявочки", "приобрести",
    "пристрою", "прическа", "продажа с аптеки", "процент",
    "процентная ставка", "проценты", "рабочая ссылка", "рабочая схема",
    "рассылка по чатам", "регистрация", "ресницы", "реферал",
    "реферальная программа", "реферальная ссылка", "речницы", "розышрыши",
    "сдается", "сдам", "сдам квартиру", "сделаем рассылку", "сделаем ремонт",
    "секретная схема", "слив", "слив схем", "слить",
    "собственного производства", "способ", "способ заработка",
    "срочный сбор", "стабильный доход", "ставка", "схема", "схема заработка",
    "схема по заработку", "такси", "томск-колпашево", "томск-парабель",
    "тренинг", "увезу", "удалённый заработок", "удвоить", "уеду",
    "укладка волос", "установка", "утроить", "учитель успеха",
    "финансовая пирамида", "финансовая свобода", "хайп",
    "хочешь зарабатывать", "эксперт по деньгам", "эфириум",
    # Формы слова «услуга»: самая частая у рекламодателей
    "услуга", "услуги", "услуг", "услуге", "услугой", "услугам", "услугами",
)

# Раз в сколько секунд предупреждать нарушителя (6 часов).
# Удаление поста происходит на КАЖДОЕ нарушение, кулдаун только на текст.
STOP_COOLDOWN = 6 * 3600

# True — проверять и подписи к фото/баннерам (caption), False — только текст.
STOP_CHECK_CAPTIONS = True

# Белый список ссылок: ТОЛЬКО наши адреса целиком. Сравнение ПО ТОЧНОМУ адресу,
# а не по домену: голый max.ru, чужие группы и каналы на max.ru больше НЕ проходят.
# Нужна ещё одна своя ссылка — допиши её сюда: "https://max.ru/...", через запятую.
LINK_ALLOWLIST = (
    GROUP_URL,    # наша группа
    CHANNEL_URL,  # наш канал
    AD_INFO_URL,  # чат по рекламе
    OWNER_URL,    # профиль владельца
)

LINK_RE = re.compile(
    r"(?:https?://|www\.)[^\s<>\"']+"
    r"|[\w-]+\.[a-zа-яё]{2,}(?:/[^\s<>\"']*)?",
    re.IGNORECASE,
)

# Список тегов для подсказок участникам: вместо #реклама показываем #анонс
TAG_HINT = "#продам, #куплю, #отдам, #приму, #сниму, #обмен, #потеряшка или #анонс"

STOP_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(w) for w in STOP_WORDS) + r")(?!\w)",
    re.IGNORECASE,
)

KICK_TEXT = (
    "Привет! 👋\n\n"
    "Ваше объявление удалено, потому что публиковать посты могут только участники "
    "нашей группы «Барахолка». Так мы защищаем чат от спама и посторонней рекламы.\n\n"
    "📌 Вступите в группу — и сможете размещать объявления без ограничений:\n"
    f"{GROUP_URL}\n"
    f"После вступления пришлите объявление заново, начав его с хештега: {TAG_HINT}.\n\n"
    "📲 А ещё подпишитесь на наш канал — там объявления выходят первыми, и вы "
    "не пропустите свежие предложения в своей категории:\n"
    f"{CHANNEL_URL}\n"
    "В канале всё по делу, без лишнего шума."
)

# Мягкое напоминание о канале после принятого поста
SUBSCRIBE_TEXT = (
    "Привет! Спасибо за пост — он уже в ленте. 😊\n"
    "Если хочешь быть в курсе всех объявлений и не листать группу, заходи в наш канал:\n"
    f"{CHANNEL_URL}\n"
    "Там всё по делу, без лишнего шума."
)

# Строгий отказ за фото/баннер без подписи и за раздельный пост.
# Шлётся на КАЖДОЕ нарушение, без дневного лимита.
NO_CAPTION_TEXT = (
    "Согласно правилам, размещённым вверху в закрепе — ваш пост не подходит!!! "
    "Пост должен быть ОДНИМ сообщением: фото и текст под ним. Читайте правила!!!"
)

# Строгий отказ за пересылки: пустое сообщение без фото и без текста
FORWARD_TEXT = (
    "Согласно правилам, размещённым вверху в закрепе — ваш пост не подходит!!! "
    "Пересланные сообщения не публикуются. Пришлите объявление одним сообщением: "
    "фото и текст под ним. Читайте правила!!!"
)

# Отказ за услуги: публикуются только через владельца группы
SERVICES_TEXT = (
    "Согласно правилам, размещённым вверху в закрепе — ваш пост не подходит!!! "
    "Услуги и регулярная торговля публикуются ТОЛЬКО через владельца группы "
    f'<a href="{OWNER_URL}">{OWNER_NAME}</a>. '
    "Напишите ему в личку — оформим: анкета, при необходимости договор и оплата."
)

# Отказ за рекламу без ИНН/ERID: маркировка обязательна по закону
AD_INFO_TEXT = (
    "Согласно правилам, размещённым вверху в закрепе — ваш пост не подходит!!! "
    "Реклама публикуется ТОЛЬКО с ИНН или ERID в тексте поста — так требует закон. "
    "Оформление — через владельца группы "
    f'<a href="{OWNER_URL}">{OWNER_NAME}</a>: напишите ему в личку, всё расскажем.'
)

counts = {}
member_cache = {}   # user_id -> (True/False, время проверки) (подписан ли на канал)
group_cache = {}    # user_id -> (True/False, время проверки) (состоит ли в группе)
last_photo_only = {}  # user_id -> время последнего фото без подписи (раздельный пост)
last_tag_text = {}    # user_id -> (время, group_mid) последнего ТЕКСТОВОГО поста с тегом
PENDING_TASKS = set()  # держим ссылки на фоновые задачи, чтобы их не убрал GC


def is_admin(user_id):
    """True — это админ: его сообщения не удаляются и не ограничиваются."""
    return user_id in ADMIN_IDS


def today_key(m):
    """Дата сообщения в формате YYYY-MM-DD. MAX шлёт timestamp в миллисекундах."""
    ts = getattr(m, "timestamp", 0) or 0
    if ts > 1e12:  # миллисекунды
        ts = ts / 1000
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def ts_to_sec(ts):
    """Переводит timestamp сообщения в секунды (MAX шлёт миллисекунды)."""
    ts = ts or 0
    return ts / 1000 if ts > 1e12 else ts


def get_chat_id(m):
    cid = getattr(m, "chat_id", None)
    if cid is None and getattr(m, "recipient", None):
        cid = m.recipient.chat_id
    return cid


def get_mid(m):
    return getattr(getattr(m, "body", None), "mid", None)


def get_forward_author(m):
    """Кто автор пересылки: для форварда это отправитель оригинала (m.link.sender),
    для обычного поста — тот, кто написал в группу."""
    link = getattr(m, "link", None)
    if link is not None and getattr(link, "sender", None):
        return link.sender
    return m.sender


def get_public_post_url(msg_obj):
    """Достаёт публичную ссылку на пост в канале из ответа сервера.
    Для постов каналов MAX возвращает stat.url — прямую ссылку на пост.
    Если не нашла — вернёт None, тогда подставится ссылка на канал целиком."""
    for holder in (
        msg_obj,
        getattr(msg_obj, "message", None),
        getattr(msg_obj, "body", None),
    ):
        if not holder:
            continue
        stat = getattr(holder, "stat", None)
        if stat is not None:
            url = getattr(stat, "url", None)
            if url:
                return url
        url = getattr(holder, "url", None)
        if url:
            return url
    return None


def get_mention(author):
    who = getattr(author, "mention_html", None)
    if who:
        return who
    first = getattr(author, "first_name", "") or ""
    last = getattr(author, "last_name", "") or ""
    name = f"{first} {last}".strip() or "Контакт"
    return f'<a href="max://user/{author.user_id}">{name}</a>'


def fix_hashtags(text):
    # "# продам" -> "#продам": убираем пробелы между решёткой и словом
    return re.sub(r"#\s+", "#", text)


def split_ad_info(text):
    # Ищем ИНН/ERID по границе слова, чтобы не ловить "финн", "винный" и т.п.
    info_lines = [
        ln for ln in text.splitlines() if re.search(r"\b(инн|erid)\b", ln, re.IGNORECASE)
    ]
    info = "\n".join(ln.strip() for ln in info_lines).strip()
    cleaned = text
    for ln in info_lines:
        cleaned = cleaned.replace(ln, "")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return info, cleaned


def build_post_text(m, is_ad, clean_text, author=None):
    # Экранируем пользовательский текст: без этого <, > и & ломают HTML-разметку поста
    clean_text = html.escape(clean_text)
    if author is None:
        author = m.sender
    t = f"👤 Контакт: {get_mention(author)}\n"
    if clean_text:
        t += f"\n🔥 Новое на барахолке:\n\n{clean_text}"
    t += (
        "\n\n💬 Если не получается написать — ответьте на сообщение продавца в группе"
        f'\n👉 Подробности и торги — в <a href="{GROUP_URL}">группе</a>'
    )
    if is_ad:
        t += f'\n\n<a href="{AD_INFO_URL}">Реклама</a>'
    return t


def get_message_text(m):
    # Текст может лежать в теле сообщения или в подписи вложения (пост = картинка + текст)
    body = m.body
    parts = []
    for field in ("text", "caption"):
        v = getattr(body, field, None)
        if v:
            parts.append(v)
    # подпись может лежать внутри вложения (payload), а не в теле сообщения
    attachments = getattr(body, "attachments", None) or []
    for att in attachments:
        for holder in (att, getattr(att, "payload", None)):
            if not holder:
                continue
            for field in ("caption", "text", "description"):
                v = getattr(holder, field, None)
                if v and v not in parts:
                    parts.append(v)
    return " ".join(parts).strip()


FORWARD_TEXT_PATHS = (
    lambda m: getattr(m.body, "forwarded", None),
    lambda m: getattr(m.body, "forward", None),
    lambda m: getattr(m, "forwarded", None),
    lambda m: getattr(m, "forward_info", None),
)


def get_forward_text(m):
    """Пытается достать текст пересланного сообщения. Главное место —
    m.link.message.text: MAX кладёт туда оригинал пересланной записи.
    Используется только для админа: обычным пересылки по-прежнему запрещены."""
    parts = []
    # Основной путь: текст оригинала из блока link (type='forward')
    link_msg = getattr(getattr(m, "link", None), "message", None)
    if link_msg:
        v = getattr(link_msg, "text", None)
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
    # Резервные пути на случай других версий maxapi
    for get in FORWARD_TEXT_PATHS:
        obj = get(m)
        if not obj:
            continue
        for field in ("text", "message", "caption", "content"):
            v = getattr(obj, field, None)
            if isinstance(v, str) and v.strip() and v.strip() not in parts:
                parts.append(v.strip())
    return " ".join(parts).strip()


def dump_message_structure(m):
    """Печатает полное содержимое сообщения в JSON: по дампу увидим всё,
    что MAX прислал в пересылке, и где там текст объявления."""
    for name, obj in (("message", m), ("body", m.body)):
        try:
            data = obj.model_dump(exclude_none=True)
            print(f"[DUMP] {name}.dump: {data}")
        except Exception as e:
            print(f"[DUMP] {name}.dump не удался: {e!r}")
        fs = getattr(obj, "model_fields_set", None)
        print(f"[DUMP] {name}.model_fields_set: {fs}")
    try:
        print(f"[DUMP] message.json: {m.model_dump_json()}")
    except Exception as e:
        print(f"[DUMP] message.json не удался: {e!r}")


def has_valid_tag(lowered):
    return TAG_RE.search(lowered) is not None


def has_image(m):
    """Есть ли на сообщении вложение-картинка (фото/баннер).
    У пересылки вложения лежат в m.link.message — проверяем и там."""
    attachments = getattr(m.body, "attachments", None) or []
    if not attachments:
        link_msg = getattr(getattr(m, "link", None), "message", None)
        attachments = getattr(link_msg, "attachments", None) or []
    return any(
        "image" in type(att).__name__.lower() or "photo" in type(att).__name__.lower()
        for att in attachments
    )


def find_stop_words(text):
    """Возвращает список стоп-слов, найденных в тексте (как в списке STOP_WORDS)."""
    if not STOP_CHECK_CAPTIONS:
        # подписи уже собраны в text, но на случай отдельной логики оставляем флаг
        pass
    found = []
    lowered = text.lower()
    for match in STOP_RE.finditer(lowered):
        w = match.group(0)
        if w not in found:
            found.append(w)
    return found


def is_allowed_link(link):
    """True — ссылка совпадает с одной из наших ТОЧНО (весь адрес целиком).
    Голый max.ru, чужие группы и каналы на max.ru — не совпадают, запрещены."""
    clean = link.strip().lower()
    if "://" in clean:
        clean = clean.split("://", 1)[1]
    if clean.startswith("www."):
        clean = clean[4:]
    clean = clean.rstrip("/")
    for allow in LINK_ALLOWLIST:
        ok = allow.strip().lower().split("://", 1)[-1]
        if ok.startswith("www."):
            ok = ok[4:]
        if clean == ok.rstrip("/"):
            return True
    return False


def find_links(text):
    """Возвращает список посторонних ссылок в тексте (наши — в белом списке).
    Наша — значит точное совпадение с одним из адресов LINK_ALLOWLIST."""
    found = []
    for match in LINK_RE.finditer(text):
        raw = match.group(0).strip().rstrip(".,;:!?)\"'")
        low = raw.lower()
        if is_allowed_link(low):
            continue  # наша ссылка — разрешено
        if low not in found:
            found.append(low)
    return found


def format_found(items, one, many):
    """«услуга» / «услуга», «акция» и ещё 2 — короткое перечисление для отказа."""
    shown = items[:3]
    rest = len(items) - len(shown)
    if rest > 0:
        listed = "«" + "», «".join(shown) + f"» и ещё {rest}"
    else:
        listed = "«" + "», «".join(shown) + "»"
    word = one if len(items) == 1 else many
    return f"{word} {listed}"


def stop_warning_text(found):
    listing = format_found(found, "найдено запрещённое слово", "найдены запрещённые слова")
    return (
        f"Ваше сообщение удалено: {listing}. "
        "Уберите его и пришлите объявление заново.\n\n"
        "Услуги и реклама у нас платные, публикуются только через владельца группы "
        f'<a href="{OWNER_URL}">{OWNER_NAME}</a>. '
        "Напишите ему в личку — расскажет про цены и условия размещения."
    )


def link_warning_text(found):
    listing = format_found(found, "найдена ссылка", "найдены ссылки")
    return (
        f"Ваше сообщение удалено: {listing}. "
        "Уберите её и пришлите объявление заново.\n\n"
        "Реклама и посторонние ссылки публикуются только через владельца группы "
        f'<a href="{OWNER_URL}">{OWNER_NAME}</a>. '
        "Напишите ему в личку — расскажет про цены и условия размещения."
    )


def cache_get(cache, user_id):
    """Достаёт значение из TTL-кэша. None — записи нет или она устарела."""
    v = cache.get(user_id)
    if not v:
        return None
    result, ts = v
    if time.time() - ts > CACHE_TTL:
        del cache[user_id]
        return None
    return result


async def is_group_member(user_id):
    """Проверяет, состоит ли пользователь в группе.
    True — состоит, False — не состоит, None — не удалось проверить."""
    if not user_id:
        return None
    result = cache_get(group_cache, user_id)
    if result is not None:
        return result
    try:
        members = await bot.get_chat_members(chat_id=GROUP_ID, user_ids=[user_id])
        result = bool(members.members)
        group_cache[user_id] = (result, time.time())
        return result
    except Exception as e:
        print(f"[CHECK] ошибка проверки участника группы: {e!r}")
    return None


async def is_channel_member(user_id):
    """Проверяет, подписан ли пользователь на канал.
    True — подписан, False — не подписан, None — не удалось проверить."""
    if not user_id:
        return None
    result = cache_get(member_cache, user_id)
    if result is not None:
        return result
    try:
        members = await bot.get_chat_members(chat_id=CHANNEL_ID, user_ids=[user_id])
        result = bool(members.members)
        member_cache[user_id] = (result, time.time())
        return result
    except Exception as e:
        print(f"[CHECK] ошибка проверки подписки: {e!r}")
    return None



def run_bg(coro):
    """Запускает фоновую задачу и держит на неё ссылку, чтобы её не убрал GC."""
    task = asyncio.create_task(coro)
    PENDING_TASKS.add(task)
    task.add_done_callback(PENDING_TASKS.discard)
    return task


# --- Просмотры рекламных постов канала ---

_VIEWS_DUMPED = False  # дамп ответа печатаем один раз, чтобы не спамить лог

def extract_views(obj, depth=0):
    """Ищет счётчик просмотров в ответе MAX: рекурсивно по атрибутам и ключам."""
    if obj is None or depth > 6:
        return None
    if isinstance(obj, dict):
        v = obj.get("views")
        if isinstance(v, (int, float)) and v >= 0:
            return int(v)
        for value in obj.values():
            found = extract_views(value, depth + 1)
            if found is not None:
                return found
        return None
    if isinstance(obj, (list, tuple)):
        for value in obj:
            found = extract_views(value, depth + 1)
            if found is not None:
                return found
        return None
    for name in ("views", "stat", "stats", "counter", "info", "body", "message"):
        if name == "views":
            v = getattr(obj, "views", None)
            if isinstance(v, (int, float)) and v >= 0:
                return int(v)
            continue
        value = getattr(obj, name, None)
        if value is not None:
            found = extract_views(value, depth + 1)
            if found is not None:
                return found
    return None


async def get_channel_views(channel_mid):
    """Пробует несколько способов узнать просмотры поста канала.
    Возвращает число или None, если API просмотры не отдаёт."""
    global _VIEWS_DUMPED
    for method in ("get_message_stats", "get_message_info", "get_message",
                   "get_message_by_mid", "get_stats"):
        fn = getattr(bot, method, None)
        if fn is None:
            continue
        for kwargs in (
            {"chat_id": CHANNEL_ID, "message_id": channel_mid},
            {"chat_id": CHANNEL_ID, "mid": channel_mid},
            {"message_id": channel_mid},
        ):
            try:
                res = await fn(**kwargs)
            except TypeError:
                continue  # не та сигнатура — пробуем следующую
            except Exception as e:
                print(f"[ADSTATS] {method}: ошибка запроса: {e!r}")
                break
            views = extract_views(res)
            if views is not None:
                return views
            if not _VIEWS_DUMPED:
                _VIEWS_DUMPED = True
                try:
                    data = res.model_dump(exclude_none=True) if hasattr(res, "model_dump") else repr(res)
                    print(f"[ADSTATS] ответ {method} без поля views: {data}")
                except Exception:
                    pass
            break
    print(f"[ADSTATS] просмотры поста mid={channel_mid} получить не удалось")
    return None


def month_views_for(entry, now_month, cum):
    """Показы поста именно за месяц now_month.
    Для месяца публикации — весь счётчик, для следующих — разница
    с показаниями на начало месяца (пост же живёт дальше)."""
    months = entry.setdefault("months", {})
    rec = months.get(now_month)
    if rec is None:
        rec = {"base": entry.get("last_views", 0), "value": 0}
        months[now_month] = rec
    rec["last"] = cum
    if entry.get("pub_month") == now_month:
        rec["value"] = cum
    else:
        rec["value"] = max(cum - rec.get("base", 0), rec.get("value", 0))
    entry["last_views"] = cum
    entry["last_poll"] = int(time.time())
    return rec["value"]


async def ad_views_tick(channel_mid=None):
    """Снимает просмотры рекламных постов и обновляет отчёт в чате маркировки."""
    posts = ad_stats.get("posts", {})
    now_month = current_month()
    targets = [str(channel_mid)] if channel_mid else list(posts)
    for mid in targets:
        entry = posts.get(mid)
        if not entry:
            continue
        cum = await get_channel_views(mid)
        if cum is None:
            continue  # пост удалён или API молчит — данные остаются прежними
        value = month_views_for(entry, now_month, cum)
        print(f"[ADSTATS] mid={mid}: {fmt_num(value)} показов за {now_month} (счётчик {fmt_num(cum)})")
    save_ad_stats()
    await refresh_ad_report()


def build_report_text(month):
    """Собирает текст отчёта: все рекламные посты месяца и их показы."""
    posts = ad_stats.get("posts", {})
    now = datetime.datetime.now(_TZ) if _TZ else datetime.datetime.now()
    rows = []
    total = 0
    for mid, entry in sorted(posts.items(), key=lambda kv: kv[1].get("date", "")):
        if month_key_of(entry.get("date", "")) != month and month not in entry.get("months", {}):
            continue
        rec = entry.get("months", {}).get(month) or {}
        value = rec.get("value")
        if value is None and month_key_of(entry.get("date", "")) == month:
            value = entry.get("last_views", 0)
        if value is None:
            continue
        total += value
        info = " ".join((entry.get("info") or "").split())
        rows.append(f"📅 {entry.get('date', '?')} — {info}\n📺 Показов: {fmt_num(value)}")
    header = f"📊 <b>Показы рекламы — {month_title(month)}</b>\nОбновлено: {now.strftime('%d.%m %H:%M')}\n"
    body = "\n\n".join(rows) if rows else "Пока нет рекламных постов."
    return header + "\n\n" + body + f"\n\n<b>Итого за месяц: {fmt_num(total)}</b>"


def build_alltime_text():
    """Сводка по всем рекламным постам за всё время, с разбивкой по месяцам."""
    posts = ad_stats.get("posts", {})
    rows = []
    grand = 0
    month_totals = {}  # месяц -> сумма показов по всем постам

    for mid, entry in sorted(posts.items(), key=lambda kv: kv[1].get("date", "")):
        months = entry.get("months", {})
        info = " ".join((entry.get("info") or "").split())
        # Показы месяца: из накопленной базы, иначе счётчик текущего замера
        parts = []
        total = 0
        for mkey in sorted(months):
            value = months[mkey].get("value", 0) or 0
            total += value
            month_totals[mkey] = month_totals.get(mkey, 0) + value
            parts.append(f"{month_title(mkey)}: {fmt_num(value)}")
        if not months:
            # Замеров по месяцам ещё не было — показываем текущий счётчик,
            # чтобы пост не выглядел нулевым до первого честного месяца
            value = entry.get("last_views", 0) or 0
            total = value
            mkey = month_key_of(entry.get("date", "")) or "—"
            if value:
                month_totals[mkey] = month_totals.get(mkey, 0) + value
                parts.append(f"{month_title(mkey)}: {fmt_num(value)} (предварительно)")
        grand += total
        if total or parts:
            detail = "\n".join(f"   • {p}" for p in parts)
            rows.append(f"📅 <b>{entry.get('date', '?')}</b> — {info}\n   Всего: {fmt_num(total)}\n{detail}")
        else:
            rows.append(f"📅 <b>{entry.get('date', '?')}</b> — {info}\n   Показов пока нет.")

    # Сводная строка по месяцам
    summary = []
    for mkey in sorted(month_totals):
        summary.append(f"{month_title(mkey)}: {fmt_num(month_totals[mkey])}")

    header = f"📊 <b>Реклама за всё время</b>\nПостов: {len(posts)}\n\n"
    body = "\n\n".join(rows) if rows else "Рекламных постов пока нет."
    sum_line = " | ".join(summary) if summary else "нет данных"
    return (
        header + body
        + f"\n\n<b>По месяцам:</b> {sum_line}"
        + f"\n<b>Итого показов за всё время: {fmt_num(grand)}</b>"
    )


def report_link_html():
    """HTML-ссылка на текущий месячный отчёт в чате маркировки.
    Если отчёта ещё нет — возвращает заглушку."""
    month = current_month()
    mid = ad_stats.get("report_msgs", {}).get(month)
    if not mid:
        return f'<i>Месячный отчёт за {month_title(month)} ещё не создан — бот пришлёт его при первом замере показов.</i>'
    return (
        f'🔗 <a href="https://max.ru/-{mid}">Месячный отчёт — {month_title(month)}</a>'
        " (живёт в чате маркировки, обновляется автоматически)"
    )


async def refresh_ad_report():
    """Создаёт в начале месяца сообщение-отчёт в чате маркировки
    и обновляет его правкой при каждом новом замере."""
    month = current_month()
    msgs = ad_stats.setdefault("report_msgs", {})
    text = build_report_text(month)
    mid = msgs.get(month)
    if mid:
        try:
            await bot.edit_message(message_id=mid, text=text, format="html")
            print(f"[ADSTATS] отчёт за {month} обновлён")
            return
        except Exception as e:
            print(f"[ADSTATS] правка отчёта не удалась ({e!r}) — создам новое сообщение")
    try:
        res = await bot.send_message(chat_id=AD_LOG_CHAT_ID, text=text, format="html")
        msg = getattr(res, "message", None) or res
        new_mid = getattr(getattr(msg, "body", None), "mid", None)
        if new_mid:
            msgs[month] = str(new_mid)
            save_ad_stats()
            print(f"[ADSTATS] отчёт за {month} создан, mid={new_mid}")
    except Exception as e:
        print(f"[ADSTATS] не удалось отправить отчёт: {e!r}")


async def views_poller():
    """Фоновый цикл: раз в VIEWS_POLL_INTERVAL снимает просмотры всех рекламных постов."""
    await asyncio.sleep(90)  # даём боту подняться и установить соединение
    while True:
        try:
            await ad_views_tick()
        except Exception:
            print("[ADSTATS] ошибка цикла просмотров:")
            print(traceback.format_exc())
        await asyncio.sleep(VIEWS_POLL_INTERVAL)


# --- Чистка истории группы по правилам + откат ---
# /чистка (админ): предупреждение с правилами, затем /чистка да.
# Удаляются: стоп-слова (целиком), пересылки (кроме ИНН/erid), фото/стикеры
# без текста, неучастники, сообщения бота. Сохраняются: закреп, админы,
# реклама с ИНН/erid, любые сообщения с хештегом #, фото с текстом без
# стоп-слов, простые сообщения участников без стоп-слов.
# Каждое удалённое пишется в purge_backup.json; /откат да восстанавливает
# резерв как новые сообщения от бота (MAX не умеет вернуть посты на место).

PURGE_CONFIRM_WINDOW = 120  # секунд на подтверждение после первой команды
PURGE_DELETE_DELAY = 0.35   # пауза между удалениями, чтобы не упереться в лимиты

PURGE_KEEP_MIDS = set()  # mid'ы, которые чистка сохранит всегда (страховка закрепа)
purge_armed = {"until": 0.0}  # до какого времени действует подтверждение чистки
purge_pinned_count = 0  # сколько закрепов нашлось к моменту первого /чистка
restore_armed = {"until": 0.0}  # до какого времени действует подтверждение отката

# Резерв на случай /откат: всё, что чистка удалила, пишется в purge_backup.json.
# Откат восстанавливает СОДЕРЖИМОЕ сообщений (текст, фото, автор, дата) — но как
# НОВЫЕ сообщения от бота: MAX не умеет возвращать удалённые посты на прежнее место.
PURGE_BACKUP_DB = _db_path("purge_backup.json")

def save_purge_backup(records):
    PURGE_BACKUP_DB.write_text(json.dumps(records, ensure_ascii=False))

def load_purge_backup():
    data = load_json_or(PURGE_BACKUP_DB, [])
    return data if isinstance(data, list) else []

_HISTORY_DUMPED = False  # дамп ответа с историей печатаем один раз

def extract_messages_list(obj, depth=0):
    """Ищет список сообщений в ответе MAX: рекурсивно по атрибутам и ключам."""
    if obj is None or depth > 5:
        return []
    if isinstance(obj, dict):
        for key in ("messages", "items", "list", "result"):
            v = obj.get(key)
            if isinstance(v, (list, tuple)) and v:
                return list(v)
        for v in obj.values():
            found = extract_messages_list(v, depth + 1)
            if found:
                return found
        return []
    if isinstance(obj, (list, tuple)):
        # список сообщений содержит объекты с mid или словари с ключом mid
        if any(
            (isinstance(x, dict) and (x.get("mid") or (x.get("body") or {}).get("mid")))
            or (not isinstance(x, (dict, list, str)) and getattr(x, "mid", None))
            or (not isinstance(x, (dict, list, str))
                and getattr(getattr(x, "body", None), "mid", None))
            for x in obj
        ):
            return list(obj)
        for v in obj:
            found = extract_messages_list(v, depth + 1)
            if found:
                return found
        return []
    for name in ("messages", "items", "list", "result", "data", "payload",
                 "body", "message"):
        value = getattr(obj, name, None)
        if value is not None:
            found = extract_messages_list(value, depth + 1)
            if found:
                return found
    return []


def mid_of(msg):
    """Достаёт mid сообщения из объекта или словаря любой вложенности."""
    if msg is None:
        return None
    if isinstance(msg, dict):
        v = msg.get("mid") or (msg.get("body") or {}).get("mid")
        return str(v) if v else None
    v = getattr(msg, "mid", None)
    if not v:
        v = getattr(getattr(msg, "body", None), "mid", None)
    if not v:
        v = getattr(getattr(msg, "message", None), "mid", None)
    return str(v) if v else None


def _hg(obj, *names):
    """Читает поле у объекта или словаря: первое непустое из names."""
    for n in names:
        if isinstance(obj, dict):
            v = obj.get(n)
        else:
            v = getattr(obj, n, None)
        if v:
            return v
    return None


def history_msg_text(msg):
    """Текст сообщения из истории: тело, подпись вложения или текст пересылки."""
    body = _hg(msg, "body", "message") or {}
    parts = []
    for field in ("text", "caption"):
        v = _hg(body, field)
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
    for att in (_hg(body, "attachments") or []):
        payload = _hg(att, "payload") or {}
        for field in ("caption", "text", "description"):
            v = _hg(att, field) or _hg(payload, field)
            if isinstance(v, str) and v.strip() and v.strip() not in parts:
                parts.append(v.strip())
    link_msg = _hg(msg, "link", "message")
    if link_msg:
        for field in ("text", "caption"):
            v = _hg(link_msg, field)
            if isinstance(v, str) and v.strip() and v.strip() not in parts:
                parts.append(v.strip())
    return " ".join(parts).strip()


def history_msg_sender(msg):
    """(имя, user_id, is_bot) отправителя сообщения из истории."""
    sender = _hg(msg, "sender") or {}
    name = " ".join(
        str(x) for x in (_hg(sender, "first_name"), _hg(sender, "last_name")) if x
    ).strip()
    uid = _hg(sender, "user_id")
    is_bot = bool(_hg(sender, "is_bot"))
    return (name or (str(uid) if uid else "Неизвестный")), uid, is_bot


def history_msg_ts(msg):
    """Время сообщения в секундах (MAX шлёт миллисекунды)."""
    ts = _hg(msg, "timestamp") or 0
    return ts / 1000 if ts > 1e12 else (ts or 0)


def history_msg_media(msg):
    """URL картинок и видео из вложений сообщения истории."""
    body = _hg(msg, "body", "message") or {}
    atts = _hg(body, "attachments") or []
    if not atts:
        link_msg = _hg(msg, "link", "message")
        atts = _hg(link_msg, "attachments") or []
    urls = []
    for att in atts:
        if isinstance(att, dict):
            kind = str(att.get("type") or att.get("kind") or "").lower()
        else:
            kind = type(att).__name__.lower()
        url = _hg(_hg(att, "payload") or {}, "url") or _hg(att, "url")
        if url and any(t in kind for t in ("image", "photo", "video", "media", "picture")):
            urls.append(url)
    return urls


def history_msg_forwarded(msg):
    """True — сообщение в истории является пересылкой."""
    if _hg(msg, "forwarded") or _hg(msg, "forward_info"):
        return True
    link = _hg(msg, "link")
    if link:
        t = _hg(link, "type")
        return bool(t) and "forward" in str(t).lower()
    return False


def find_pinned_mids(obj, depth=0, acc=None):
    """Ищет mid'ы закреплённых сообщений в ответе о чате: рекурсивно по ключам
    со словом pin в названии. Возвращает set строк-mid."""
    if acc is None:
        acc = set()
    if obj is None or depth > 6:
        return acc
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and "pin" in k.lower():
                for x in (v if isinstance(v, (list, tuple)) else [v]):
                    m = mid_of(x)
                    if not m and not isinstance(x, (dict, list, str)):
                        m = mid_of(_hg(x, "message"))
                    if m:
                        acc.add(m)
            find_pinned_mids(v, depth + 1, acc)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            find_pinned_mids(v, depth + 1, acc)
    else:
        for name in ("pin", "pins", "pinned", "pinned_messages", "pin_info"):
            val = getattr(obj, name, None)
            if val is not None:
                find_pinned_mids(val, depth + 1, acc)
    return acc


def purge_decision_sync(msg, pin_mids):
    """Правила чистки (синхронная часть). Возвращает:
    (True, причина) — оставить; (False, причина) — удалить;
    (None, 'member') — нужна проверка участия автора."""
    mid = mid_of(msg)
    if mid and (mid in pin_mids or mid in PURGE_KEEP_MIDS):
        return True, "закреп"
    name, uid, is_bot = history_msg_sender(msg)
    if is_bot:
        return False, "сообщение бота"
    if uid and uid in ADMIN_IDS:
        return True, "админ"
    text = history_msg_text(msg)
    if text and re.search(r"\b(инн|erid)\b", text, re.IGNORECASE):
        return True, "реклама с ИНН/erid"
    if "#" in text:
        return True, "хештег"
    if text and find_stop_words(text):
        return False, "стоп-слова"
    if history_msg_forwarded(msg):
        return False, "пересылка"
    media = history_msg_media(msg)
    if not text and not media:
        return False, "пустое/стикер"
    if media and not text:
        return False, "фото без текста"
    return None, "member"


async def fetch_history_batch():
    """Запрашивает порцию истории группы: перебирает возможные методы и
    сигнатуры maxapi. Возвращает список сообщений или пустой список."""
    global _HISTORY_DUMPED
    for method in ("get_messages", "get_history", "get_chat_messages",
                   "get_chat_history", "get_top_messages", "read_messages"):
        fn = getattr(bot, method, None)
        if fn is None:
            continue
        for kwargs in (
            {"chat_id": GROUP_ID, "limit": 50},
            {"chat_id": GROUP_ID, "count": 50},
            {"chat_id": GROUP_ID},
        ):
            try:
                res = await fn(**kwargs)
            except TypeError:
                continue  # не та сигнатура — пробуем следующую
            except Exception as e:
                print(f"[PURGE] {method}: ошибка запроса: {e!r}")
                break
            msgs = extract_messages_list(res)
            if msgs:
                return msgs
            if not _HISTORY_DUMPED:
                _HISTORY_DUMPED = True
                try:
                    data = (res.model_dump(exclude_none=True)
                            if hasattr(res, "model_dump") else repr(res))
                    print(f"[PURGE] ответ {method} без списка сообщений: {data}")
                except Exception:
                    pass
            break
    return []


async def get_pinned_mids():
    """Пробует узнать mid'ы закреплённых сообщений группы через методы о чате."""
    for method in ("get_chat_info", "get_chat", "get_chat_data", "get_chats"):
        fn = getattr(bot, method, None)
        if fn is None:
            continue
        for kwargs in ({"chat_id": GROUP_ID},):
            try:
                res = await fn(**kwargs)
            except TypeError:
                continue
            except Exception as e:
                print(f"[PURGE] {method}: ошибка запроса: {e!r}")
                break
            mids = find_pinned_mids(res)
            if mids:
                print(f"[PURGE] закреп найден через {method}: {sorted(mids)}")
                return mids
    print("[PURGE] закреплённые сообщения найти не удалось")
    return set()


async def purge_group_history():
    """Чистка истории группы по правилам: сохраняем закреп, сообщения админов,
    объявления с хештегом # и рекламу с ИНН/erid; удаляем стоп-слова, пересылки,
    фото без текста, пустые, сообщения бота и неучастников. Всё удалённое
    попадает в purge_backup.json — на случай /откат."""
    pin_mids = await get_pinned_mids()
    if not pin_mids:
        print("[PURGE] ВНИМАНИЕ: закреп не найден — если правила в закрепе, "
              "впиши его mid в PURGE_KEEP_MIDS и перезапусти бота ДО чистки!")
    else:
        print(f"[PURGE] сохраню закрепов: {len(pin_mids)} (plus PURGE_KEEP_MIDS: {len(PURGE_KEEP_MIDS)})")

    seen = set()
    backup = []
    stats_keep = {}
    stats_del = {}
    deleted = 0
    failed = 0
    empty_rounds = 0
    while empty_rounds < 2:
        msgs = await fetch_history_batch()
        new = []
        for msg in msgs:
            mid = mid_of(msg)
            if mid and mid not in seen:
                seen.add(mid)
                new.append((mid, msg))
        if not new:
            empty_rounds += 1
            if empty_rounds == 1:
                print("[PURGE] порция пуста — пробую ещё раз")
            continue
        empty_rounds = 0
        for mid, msg in new:
            keep, reason = purge_decision_sync(msg, pin_mids)
            if keep is None:
                _, uid, _ = history_msg_sender(msg)
                member = await is_group_member(uid) if uid else None
                if member is False:
                    keep, reason = False, "неучастник"
                else:
                    keep, reason = True, "обычное сообщение"
            if keep:
                stats_keep[reason] = stats_keep.get(reason, 0) + 1
                print(f"[PURGE] оставляю ({reason}): mid={mid}")
                continue
            stats_del[reason] = stats_del.get(reason, 0) + 1
            # Резерв ПЕРЕД удалением: пишем файл сразу, чтобы откат выжил
            # даже при падении посреди чистки
            name, uid, is_bot = history_msg_sender(msg)
            backup.append({
                "mid": mid,
                "sender": name,
                "uid": uid,
                "bot": is_bot,
                "ts": history_msg_ts(msg),
                "text": history_msg_text(msg),
                "media": history_msg_media(msg),
                "reason": reason,
            })
            save_purge_backup(backup)
            if await delete_msg(GROUP_ID, mid):
                deleted += 1
            else:
                failed += 1
                backup.pop()  # не удалилось — в резерв не попадает, чтобы откат не задублировал
                save_purge_backup(backup)
            await asyncio.sleep(PURGE_DELETE_DELAY)
        print(f"[PURGE] пройдено {len(seen)}: удалено {deleted}, оставлено "
              f"{sum(stats_keep.values())}, резерв {len(backup)}")
    print("[PURGE] чистка завершена.")
    for r, n in sorted(stats_del.items(), key=lambda kv: -kv[1]):
        print(f"[PURGE]   удалено ({r}): {n}")
    for r, n in sorted(stats_keep.items(), key=lambda kv: -kv[1]):
        print(f"[PURGE]   оставлено ({r}): {n}")
    print(f"[PURGE] резерв для /откат: {len(backup)} сообщений в {PURGE_BACKUP_DB.name}")
    print("[PURGE] не удалившиеся сообщения — обычно закрепы или права: их можно убрать руками")


async def restore_backup():
    """Восстанавливает сообщения из резерва последней чистки: пересылает их
    в группу заново (текст, фото, автор, дата). MAX не умеет вернуть удалённое
    на прежнее место, поэтому это новые сообщения от бота. После успешного
    отката резерв очищается, чтобы не надублировать."""
    records = load_purge_backup()
    if not records:
        print("[RESTORE] резерв пуст — откатывать нечего")
        return
    records.sort(key=lambda r: r.get("ts") or 0)
    print(f"[RESTORE] откат: восстанавливаю {len(records)} сообщений")
    restored = 0
    failed = 0
    for rec in records:
        text = (rec.get("text") or "").strip()
        media = rec.get("media") or []
        if rec.get("bot"):
            out = text
        else:
            date = ""
            ts = rec.get("ts")
            if ts:
                try:
                    dt = datetime.datetime.fromtimestamp(ts, _TZ) if _TZ else datetime.datetime.fromtimestamp(ts)
                    date = f" · {dt.strftime('%d.%m.%Y %H:%M')}"
                except Exception:
                    pass
            out = f"👤 {rec.get('sender', 'Неизвестный')}{date}\n{text}"
        out = html.escape(out) if out else ""
        paths = []
        for url in media[:5]:  # на всякий случай не больше 5 вложений на сообщение
            p = await download_photo(url)
            if p:
                paths.append(p)
        try:
            if paths:
                atts = [InputMedia(p) for p in paths]
                await bot.send_message(chat_id=GROUP_ID, text=out, format="html",
                                       attachments=atts)
            else:
                if not out:
                    continue  # нечего восстанавливать: ни текста, ни медиа
                await bot.send_message(chat_id=GROUP_ID, text=out, format="html")
            restored += 1
        except Exception as e:
            failed += 1
            print(f"[RESTORE] не удалось восстановить mid={rec.get('mid')}: {e!r}")
        finally:
            for p in paths:
                try:
                    os.unlink(p)
                except OSError:
                    pass
        await asyncio.sleep(0.3)
    save_purge_backup([])
    print(f"[RESTORE] откат завершён: восстановлено {restored}, не удалось {failed}")
    print("[RESTORE] резерв очищен — повторный /откат больше ничего не вернёт")


async def delete_msg(chat_id, mid):
    """Удаляет сообщение с перебором вариантов вызова delete_message:
    в разных версиях maxapi сигнатура отличается (message_ids списком,
    message_id одиночный, chat_id обязателен или подставляется сам).
    Возвращает True, если удалить удалось."""
    if not mid:
        return False
    variants = (
        {"chat_id": chat_id, "message_ids": [mid]},
        {"chat_id": chat_id, "message_id": mid},
        {"message_id": mid},
    )
    for params in variants:
        try:
            await bot.delete_message(**params)
            return True
        except TypeError:
            continue  # не та сигнатура — пробуем следующую
        except Exception as e:
            print(f"[DEL] не удалось удалить mid={mid}: {e!r}")
            return False
    print(f"[DEL] ни одна сигнатура delete_message не подошла, mid={mid}")
    return False


async def send_channel_link(m, group_mid, url, snippet=""):
    """Отправляет под постом в группе реплай со ссылкой на пост в канале.
    Классы ссылки в maxapi зависят от версии: перебираем варианты и печатаем,
    какие имена вообще есть в установленной библиотеке."""
    snip = html.escape(snippet.strip())
    if len(snip) > 30:
        snip = snip[:30].rsplit(" ", 1)[0].strip() + "…"
    label = f"Ссылка в канале: «{snip}»" if snip else "Ссылка в канале"
    text = f'👉 <a href="{url}">{label}</a>'

    # Диагностика: какие имена, связанные со ссылками, есть в этой версии maxapi
    import maxapi.types as _t
    link_names = [n for n in dir(_t) if "link" in n.lower()]
    print(f"[LINK] классы ссылок в maxapi.types: {link_names}")

    link_obj = None
    for cls_name in ("NewMessageLink", "MessageLink", "OutgoingLink", "ReplyLink"):
        cls = getattr(_t, cls_name, None)
        if cls is None:
            continue
        for kwargs in (
            {"type": "REPLY", "mid": group_mid},
            {"type": 1, "mid": group_mid},
            {"mid": group_mid},
            {"reply_to_mid": group_mid},
            {"reply_to": group_mid},
            {"message_id": group_mid},
        ):
            try:
                link_obj = cls(**kwargs)
                print(f"[LINK] объект собран: {cls_name} {kwargs}")
                break
            except Exception:
                continue
        if link_obj is not None:
            break

    if link_obj is not None:
        try:
            await bot.send_message(
                chat_id=GROUP_ID, text=text, format="html", link=link_obj,
            )
            print(f"[LINK] «{label}» отправлена реплаем, mid={group_mid}")
            return
        except TypeError as e:
            print(f"[LINK] параметр link не принят ({e!r}), отправлю без реплая")
        except Exception as e:
            print(f"[LINK] реплай не удался ({e!r}), пробую без реплая")
    try:
        await bot.send_message(chat_id=GROUP_ID, text=text, format="html")
        print(f"[LINK] «{label}» отправлена отдельным сообщением, mid={group_mid}")
    except Exception as e2:
        print(f"[LINK] не удалось отправить ссылку: {e2!r}")


async def delete_later(mid, delay=REMINDER_LIFETIME):
    await asyncio.sleep(delay)
    ok = await delete_msg(GROUP_ID, mid)
    if ok:
        print(f"[DEBUG] напоминание удалено, mid={mid}")
    else:
        print(f"[DEBUG] не удалось удалить напоминание, mid={mid}")


def save_pending(user, mid, ts):
    """Запоминает сообщение без хештега, чтобы удалить его после выхода поста с тегом."""
    if not user or not mid:
        return
    entry = pending_map.get(str(user), {"mids": [], "ts": 0})
    entry["mids"].append(str(mid))
    entry["mids"] = entry["mids"][-10:]  # держим не больше 10 последних
    entry["ts"] = ts_to_sec(ts) or time.time()
    pending_map[str(user)] = entry
    PENDING_DB.write_text(json.dumps(pending_map, ensure_ascii=False))


async def flush_pending(user, exclude_mid=None):
    """Удаляет сохранённые сообщения без тега этого пользователя из группы.
    exclude_mid — mid самого поста (если пост с тегом — это правка того же сообщения)."""
    entry = pending_map.pop(str(user), None)
    if not entry:
        return
    PENDING_DB.write_text(json.dumps(pending_map, ensure_ascii=False))
    # Сообщение старше суток не трогаем: человек мог удалить его сам
    if time.time() - entry.get("ts", 0) > PENDING_LIFETIME:
        return
    for mid in entry.get("mids", []):
        if exclude_mid and str(mid) == str(exclude_mid):
            continue
        if await delete_msg(GROUP_ID, mid):
            print(f"[PENDING] старое объявление без тега удалено, mid={mid}")
        else:
            print(f"[PENDING] не удалось удалить старое сообщение без тега, mid={mid}")


async def send_reminder(m, text):
    """Шлёт напоминание: сначала в личку, если личка недоступна — в группу с автоудалением.
    Возвращает True, если удалось отправить хотя бы куда-то."""
    user = m.sender.user_id if m.sender else None
    if not user:
        return False
    try:
        await bot.send_message(chat_id=user, text=text, format="html")
        print(f"[SUB] напоминание отправлено в личку user={user}")
        return True
    except Exception as e:
        print(f"[SUB] личка недоступна user={user}: {e!r}")
    # лички с ботом нет — пишем в группу и автоудаляем
    try:
        res = await bot.send_message(
            chat_id=GROUP_ID,
            text=f"{get_mention(m.sender)}\n{text}",
            format="html",
        )
        rem_msg = getattr(res, "message", None) or res
        rem_mid = getattr(getattr(rem_msg, "body", None), "mid", None)
        if rem_mid:
            run_bg(delete_later(rem_mid))
        print(f"[SUB] напоминание отправлено в группу user={user}")
        return True
    except Exception as e2:
        print(f"[SUB] напоминание в группу не отправилось: {e2!r}")
    return False


async def maybe_warn(m, text):
    """Шлёт предупреждение за стоп-слово или ссылку не чаще раза в STOP_COOLDOWN.
    Удаление поста происходит в вызывающем коде на каждое нарушение."""
    user = m.sender.user_id if m.sender else None
    if not user:
        return
    key = f"stop_{user}"
    last = reminds.get(key, 0)
    if not isinstance(last, (int, float)):
        last = 0
    if time.time() - last < STOP_COOLDOWN:
        print(f"[STOP] предупреждение в кулдауне — не отправляю user={user}")
        return
    reminds[key] = time.time()
    REMIND_DB.write_text(json.dumps(reminds, ensure_ascii=False))
    await send_reminder(m, text)


async def send_no_caption(m):
    """Строгий отказ за фото без подписи и за раздельный пост.
    Шлётся на КАЖДОЕ нарушение: сначала в личку, если недоступна — в группу."""
    await send_reminder(m, NO_CAPTION_TEXT)


async def send_forward_warning(m):
    """Строгий отказ за пересылку. Шлётся на КАЖДУЮ пересылку."""
    await send_reminder(m, FORWARD_TEXT)


async def send_services_warning(m):
    """Строгий отказ за услуги: напоминание не чаще раза в сутки."""
    today = today_key(m)
    user = m.sender.user_id if m.sender else None
    if user and reminds.get(f"svc_{user}", "") != today:
        reminds[f"svc_{user}"] = today
        REMIND_DB.write_text(json.dumps(reminds, ensure_ascii=False))
        await send_reminder(m, SERVICES_TEXT)


async def kick_nonmember(m, user):
    """Удаляет сообщение неучастника из группы и вежливо приглашает вступить в группу и канал.
    Сначала пытаемся написать в личку, при неудаче — в саму группу."""
    group_mid = get_mid(m)
    if await delete_msg(GROUP_ID, group_mid):
        print(f"[BAN] сообщение неучастника user={user} удалено из группы")
    else:
        print(f"[BAN] не удалось удалить сообщение неучастника user={user}")
        return  # нет прав на удаление — подсказку тоже не шлём

    if SILENT_DELETE:
        return

    # Подсказка не чаще раза в день на человека
    today = today_key(m)
    if reminds.get(f"kick_{user}", "") != today:
        reminds[f"kick_{user}"] = today
        REMIND_DB.write_text(json.dumps(reminds, ensure_ascii=False))
        # 1) пробуем личное сообщение
        sent_private = False
        try:
            await bot.send_message(chat_id=user, text=KICK_TEXT, format="html")
            sent_private = True
            print(f"[BAN] вежливое приглашение отправлено в личку user={user}")
        except Exception as e:
            print(f"[BAN] личка недоступна user={user}: {e!r}")

        # 2) если личка не сработала — пишем в группу
        if not sent_private:
            try:
                res = await bot.send_message(
                    chat_id=GROUP_ID,
                    text=f"{get_mention(m.sender)}\n{KICK_TEXT}",
                    format="html",
                )
                print(f"[BAN] вежливое приглашение отправлено в группу user={user}")
                rem_msg = getattr(res, "message", None) or res
                rem_mid = getattr(getattr(rem_msg, "body", None), "mid", None)
                if rem_mid:
                    run_bg(delete_later(rem_mid))
            except Exception as e:
                print(f"[BAN] приглашение не отправилось: {e!r}")


async def download_photo(url):
    try:
        timeout = aiohttp.ClientTimeout(total=PHOTO_TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    raw = await resp.read()
                    if len(raw) > MAX_PHOTO_BYTES:
                        print(f"[DEBUG] файл слишком большой ({len(raw)} байт), пропускаю")
                        return None
                    ctype = (resp.headers.get("Content-Type", "") or "").split(";")[0].strip()
                    ext_map = {
                        "image/jpeg": ".jpg",
                        "image/png": ".png",
                        "image/webp": ".webp",
                        "image/gif": ".gif",
                        "video/mp4": ".mp4",
                        "video/quicktime": ".mov",
                        "video/webm": ".webm",
                    }
                    suffix = ext_map.get(ctype, ".jpg")
                    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
                    tmp.write(raw)
                    tmp.close()
                    return tmp.name
    except Exception as e:
        print(f"[DEBUG] не удалось скачать файл: {e!r}")
    return None


async def log_ad(today, user, ad_info, group_mid=None):
    """Пишет рекламные данные (ИНН/ERID) в ads.json и лог-чат.
    С дедупликацией по mid: повторная правка одного поста не создаёт дубль."""
    try:
        ads = json.loads(read_text_smart(ADS_DB)) if ADS_DB.exists() else []
    except Exception:
        ads = []
    if group_mid is not None and any(a.get("mid") == str(group_mid) for a in ads):
        return  # этот пост уже записан
    entry = {"date": today, "user": user, "info": ad_info}
    if group_mid is not None:
        entry["mid"] = str(group_mid)
    ads.append(entry)
    ADS_DB.write_text(json.dumps(ads, ensure_ascii=False))
    try:
        await bot.send_message(
            chat_id=AD_LOG_CHAT_ID,
            text=f"📋 {today} | пользователь {user}\n{ad_info}",
        )
    except Exception as e:
        print(f"[AD] не удалось отправить рекламу в лог-чат: {e!r}")


async def reject_post(m, user, reason, warn_text):
    """Удаляет пост из группы и шлёт предупреждение (с кулдауном для стоп-слов/ссылок)."""
    group_mid = get_mid(m)
    if await delete_msg(GROUP_ID, group_mid):
        print(f"[STOP] {reason} user={user} удалён из группы")
    else:
        print(f"[STOP] не удалось удалить пост: {reason} user={user}")
    await maybe_warn(m, warn_text)



# --- Общая логика отправки поста в канал (используется и для создания, и для правок) ---
async def process_post(m, text):
    user = m.sender.user_id if m.sender else None
    admin = user and is_admin(user)
    # Вышел пост с хештегом — удаляем прошлые безтеговые сообщения этого автора
    await flush_pending(user, exclude_mid=get_mid(m))
    lowered = text.lower()
    is_ad = "#реклама" in lowered  # рекламная обработка — только для #реклама
    is_test = "тест" in lowered
    today = today_key(m)
    key = f"{user}|{today}|{text[:60]}"

    print(f"[DEBUG] пост принят! is_ad={is_ad}")

    # Текст с тегом БЕЗ фото. Если недавно от этого человека приходила фотография
    # без подписи — это раздельный пост: удаляем текст и шлём строгий отказ.
    # Тестовые посты и посты админа проходят без фото всегда.
    if not is_test and not has_image(m):
        if not admin and user and time.time() - last_photo_only.get(user, 0) <= SPLIT_WINDOW:
            group_mid = get_mid(m)
            if await delete_msg(GROUP_ID, group_mid):
                print(f"[SPLIT] текст с тегом после недавнего фото user={user} удалён из группы")
            else:
                print(f"[SPLIT] не удалось удалить текст с тегом user={user}")
            await send_no_caption(m)
            print("[DEBUG] пропущено: раздельный пост (текст с тегом после фото)")
            return
        # Честный текстовый пост — публикуем в канал штатно

    # Антидубликат: один и тот же пост не летит в канал дважды за день.
    # Оплаченную рекламу это не касается: заказчик платит за КАЖДЫЙ выход,
    # поэтому шлёт хоть 2, хоть 5 раз в день — столько раз и публикуем.
    if not admin and not (is_ad and ADS_SKIP_LIMITS) and key in posted:
        print("[DEBUG] пропущено: уже отправлялся сегодня")
        return

    day, n = counts.get(user, (today, 0))
    # Дневной лимит на рекламу тоже не действует: платят за каждый выход
    if not admin and not (is_ad and ADS_SKIP_LIMITS) and day == today and n >= DAILY_LIMIT:
        print("[DEBUG] пропущено: дневной лимит")
        return

    ad_info, clean_text = split_ad_info(text) if is_ad else ("", text)

    # Реклама без ИНН/ERID в канал не проходит: удаляем пост и отправляем к владельцу.
    # Админа не трогаем — он сам оформляет посты рекламодателям.
    if is_ad and AD_REQUIRE_INFO and not ad_info and not admin:
        group_mid = get_mid(m)
        if await delete_msg(GROUP_ID, group_mid):
            print(f"[AD] пост с #реклама без ИНН/ERID user={user} удалён из группы")
        else:
            print(f"[AD] не удалось удалить пост с #реклама без ИНН/ERID user={user}")
        await send_reminder(m, AD_INFO_TEXT)
        print("[DEBUG] пропущено: реклама без ИНН/ERID")
        return

    outgoing_text = build_post_text(m, is_ad, clean_text, author=get_forward_author(m))

    if is_ad and ad_info:
        await log_ad(today, user, ad_info, group_mid=get_mid(m))

    photo_paths = []
    # Вложения: у пересылки тело пустое, всё лежит в m.link.message.attachments
    src_attachments = getattr(m.body, "attachments", None) or []
    if not src_attachments:
        link_msg = getattr(getattr(m, "link", None), "message", None)
        src_attachments = getattr(link_msg, "attachments", None) or []
    for att in src_attachments:
        name = type(att).__name__.lower()
        url = getattr(getattr(att, "payload", None), "url", None)
        if url and ("image" in name or "photo" in name or "video" in name):
            path = await download_photo(url)
            if path:
                photo_paths.append(path)

    sent = False
    res = None
    try:
        if photo_paths:
            print(f"[DEBUG] отправка поста с медиа ({len(photo_paths)} шт.)...")
            atts = [InputMedia(p) for p in photo_paths]
            res = await bot.send_message(
                chat_id=CHANNEL_ID,
                text=outgoing_text,
                format="html",
                attachments=atts,
            )
            print("OK: пост с медиа отправлен в канал")
        else:
            print("[DEBUG] отправка текстового поста...")
            res = await bot.send_message(
                chat_id=CHANNEL_ID,
                text=outgoing_text,
                format="html",
            )
            print("OK: текст отправлен в канал")
        sent = True
    except Exception as e:
        print(f"ОШИБКА ОТПРАВКИ: {e!r}")
        # Если с медиа не вышло — пробуем хотя бы текст без вложений
        try:
            res = await bot.send_message(
                chat_id=CHANNEL_ID,
                text=outgoing_text,
                format="html",
            )
            print("OK: текст отправлен в канал (без медиа)")
            sent = True
        except Exception as e2:
            print(f"ОШИБКА ОТПРАВКИ БЕЗ МЕДИА: {e2!r}")
    finally:
        for p in photo_paths:
            try:
                os.unlink(p)
            except OSError:
                pass

    # Счётчик и база постов обновляются только после фактической отправки:
    # неудачная попытка не съедает дневной лимит.
    # Реклама не попадает ни в счётчик, ни в базу дублей — ей можно летать много раз.
    if sent and not is_test:
        if not (is_ad and ADS_SKIP_LIMITS):
            counts[user] = (today, n + 1 if day == today else 1)
            posted.add(key)
            DB.write_text(json.dumps(list(posted)))

        group_mid = get_mid(m)
        sent_msg = getattr(res, "message", None) or res
        channel_mid = getattr(getattr(sent_msg, "body", None), "mid", None)
        if group_mid and channel_mid:
            edits_map[str(group_mid)] = str(channel_mid)
            EDITS_DB.write_text(json.dumps(edits_map, ensure_ascii=False))
            print(f"[DEBUG] связка сохранена: {group_mid} -> {channel_mid}")

        # Рекламный пост регистрируем в учёте показов: по нему будет
        # собираться статистика для отчёта в ОРД
        if is_ad and ad_info and channel_mid:
            ad_stats.setdefault("posts", {})[str(channel_mid)] = {
                "group_mid": str(group_mid),
                "info": ad_info,
                "date": today,
                "pub_month": today[:7],
                "last_views": 0,
                "months": {},
            }
            save_ad_stats()
            run_bg(ad_views_tick(str(channel_mid)))

        # Ссылка «Ссылка в канале» под постом в группе: ведёт на конкретный пост,
        # а если сервер публичную ссылку не отдал — на канал целиком.
        # В текст вшита врезка из объявления, поэтому реплай понятен,
        # даже если уехал вниз чата. Лимит времени — час: люди редактируют медленно
        post_age = time.time() - ts_to_sec(getattr(m, "timestamp", 0))
        if CHANNEL_LINK_ENABLED and group_mid and post_age <= LINK_MAX_AGE:
            link_url = get_public_post_url(res) or CHANNEL_URL
            if link_url != CHANNEL_URL:
                print(f"[DEBUG] публичная ссылка на пост получена: {link_url}")
            else:
                print("[DEBUG] публичная ссылка на пост не пришла — ставлю ссылку на канал")
            snippet = clean_text.replace("\n", " ")[:30] if clean_text else "объявление"
            run_bg(send_channel_link(m, group_mid, link_url, snippet))
        elif CHANNEL_LINK_ENABLED and group_mid:
            print(f"[LINK] пост старый ({int(post_age)} сек.) — ссылку не отправляю")

        # Текстовый пост без фото запоминаем: если следующим придёт фото отдельно,
        # это раздельный пост — удалим пост из канала и сообщение из группы
        if photo_paths:
            last_tag_text.pop(user, None)
        elif user and group_mid:
            last_tag_text[user] = (time.time(), group_mid)

        # Мягкое напоминание о канале: если участник не подписан — раз в день,
        # сначала в личку, при недоступной личке — в группу с автоудалением
        if user and not admin:
            subscribed = await is_channel_member(user)
            if subscribed is False and reminds.get(f"sub_{user}", "") != today:
                reminds[f"sub_{user}"] = today
                REMIND_DB.write_text(json.dumps(reminds, ensure_ascii=False))
                await send_reminder(m, SUBSCRIBE_TEXT)


@dp.message_created()
async def on_post(event: MessageCreated):
    m = event.message
    user = m.sender.user_id if m.sender else None
    admin = user and is_admin(user)

    if getattr(m.sender, "is_bot", False):
        return

    text = fix_hashtags(get_message_text(m))

    print(f"[DEBUG] новое сообщение | chat_id={get_chat_id(m)} | user={user} | text={text[:50]!r}")

    # /стата — отчёт по рекламе за всё время: работает из любого чата, где бот видит админа
    if admin and text.strip().lower().startswith("/стата"):
        try:
            await bot.send_message(
                chat_id=get_chat_id(m) or user,
                text=build_alltime_text() + "\n\n" + report_link_html(),
                format="html",
            )
            print("[ADSTATS] выдан отчёт за всё время")
        except Exception as e:
            print(f"[ADSTATS] отчёт не отправился: {e!r}")
        return

    # /чистка — полная очистка истории группы, только для админа и с подтверждением
    if admin and text.strip().lower().startswith("/чистка"):
        rest = text.strip().lower().split("/чистка", 1)[1].strip()
        now_ts = time.time()
        if rest != "да":
            purge_armed["until"] = now_ts + PURGE_CONFIRM_WINDOW
            purge_pinned_count = len(await get_pinned_mids())
            try:
                await bot.send_message(
                    chat_id=get_chat_id(m) or user,
                    text=(
                        "⚠️ <b>Чистка истории группы</b>\n\n"
                        "❗ Удалится:\n"
                        "• текст и посты со стоп-словами — целиком\n"
                        "• все пересланные сообщения (кроме рекламы с ИНН/erid)\n"
                        "• фото и стикеры без текста\n"
                        "• сообщения неучастников группы\n"
                        "• служебные сообщения бота\n\n"
                        "✅ Останется:\n"
                        f"• закреп (найдено {purge_pinned_count} шт.)\n"
                        "• все сообщения админов\n"
                        "• вся реклама с ИНН/erid\n"
                        "• все сообщения с хештегом #\n"
                        "• фото с текстом без тега и простые сообщения без стоп-слов\n\n"
                        "Всё удалённое пишется в резерв — его вернёт <code>/откат да</code>.\n"
                        f"Если уверен — пришли <code>/чистка да</code> в течение "
                        f"{PURGE_CONFIRM_WINDOW // 60} минут."
                    ),
                    format="html",
                )
            except Exception as e:
                print(f"[PURGE] предупреждение не отправилось: {e!r}")
            print("[PURGE] запрошена чистка — жду подтверждения /чистка да")
            return
        if now_ts > purge_armed["until"]:
            try:
                await bot.send_message(
                    chat_id=get_chat_id(m) or user,
                    text="Время подтверждения истекло. Пришли /чистка, затем /чистка да.",
                    format="html",
                )
            except Exception as e:
                print(f"[PURGE] ответ не отправился: {e!r}")
            print("[PURGE] подтверждение просрочено")
            return
        purge_armed["until"] = 0.0
        try:
            await bot.send_message(
                chat_id=get_chat_id(m) or user,
                text="Начинаю чистку истории группы. Прогресс — в логах бота.",
                format="html",
            )
        except Exception as e:
            print(f"[PURGE] стартовое сообщение не отправилось: {e!r}")
        run_bg(purge_group_history())
        return

    # /откат — вернуть сообщения, удалённые последней чисткой (только админ)
    if admin and text.strip().lower().startswith("/откат"):
        rest = text.strip().lower().split("/откат", 1)[1].strip()
        now_ts = time.time()
        if rest != "да":
            restore_armed["until"] = now_ts + PURGE_CONFIRM_WINDOW
            records = load_purge_backup()
            if not records:
                try:
                    await bot.send_message(
                        chat_id=get_chat_id(m) or user,
                        text="Резерв пуст: чистка ещё ничего не удаляла, откатывать нечего.",
                        format="html",
                    )
                except Exception as e:
                    print(f"[RESTORE] ответ не отправился: {e!r}")
                print("[RESTORE] откат запрошен, но резерв пуст")
                return
            try:
                await bot.send_message(
                    chat_id=get_chat_id(m) or user,
                    text=(
                        f"↩️ <b>Откат чистки</b>\n\n"
                        f"В резерве {len(records)} удалённых сообщений — они вернутся "
                        "в группу как НОВЫЕ сообщения от бота (с автором, датой, "
                        "текстом и фото). Порядок — от старых к новым.\n\n"
                        "Повторный откат невозможен: после восстановления резерв "
                        "очищается.\n\n"
                        f"Подтверди: <code>/откат да</code> в течение "
                        f"{PURGE_CONFIRM_WINDOW // 60} минут."
                    ),
                    format="html",
                )
            except Exception as e:
                print(f"[RESTORE] предупреждение не отправилось: {e!r}")
            print("[RESTORE] запрошен откат — жду подтверждения /откат да")
            return
        if now_ts > restore_armed["until"]:
            try:
                await bot.send_message(
                    chat_id=get_chat_id(m) or user,
                    text="Время подтверждения истекло. Пришли /откат, затем /откат да.",
                    format="html",
                )
            except Exception as e:
                print(f"[RESTORE] ответ не отправился: {e!r}")
            print("[RESTORE] подтверждение просрочено")
            return
        restore_armed["until"] = 0.0
        try:
            await bot.send_message(
                chat_id=get_chat_id(m) or user,
                text="Начинаю откат. Прогресс — в логах бота.",
                format="html",
            )
        except Exception as e:
            print(f"[RESTORE] стартовое сообщение не отправилось: {e!r}")
        run_bg(restore_backup())
        return

    if get_chat_id(m) != GROUP_ID:
        print("[DEBUG] пропущено: chat_id не совпал")
        return

    if user and not admin:
        in_group = await is_group_member(user)
        if in_group is False:
            # Отправителя нет в группе — удаляем его сообщение из чата и приглашаем вступить
            await kick_nonmember(m, user)
            return

    if not text:
        # Текст пустой: либо форвард, либо фото/баннер без подписи.
        today = today_key(m)

        if has_image(m):
            # Фото/баннер без подписи (в том числе вторая часть раздельного поста):
            # удаляем из группы и строго отчитываем — на каждое нарушение.
            group_mid = get_mid(m)
            if await delete_msg(GROUP_ID, group_mid):
                print(f"[NOCAP] сообщение с фото без подписи user={user} удалено из группы")
            else:
                # Не смогли удалить — всё равно шлём отказ, чтобы человек не плевал баннеры дальше
                print(f"[NOCAP] не удалось удалить сообщение с фото без подписи user={user}")

            if user:
                last_photo_only[user] = time.time()

                # Раздельный пост: если пару минут назад этот человек уже отправил
                # текст с тегом (он ушёл в канал) — удаляем и его: текст и фото раздельно
                info = last_tag_text.pop(user, None)
                if info and time.time() - info[0] <= SPLIT_WINDOW:
                    _, tag_group_mid = info
                    ch_mid = edits_map.pop(str(tag_group_mid), None)
                    EDITS_DB.write_text(json.dumps(edits_map, ensure_ascii=False))
                    if ch_mid and await delete_msg(CHANNEL_ID, ch_mid):
                        print("[SPLIT] пост, отправленный текстом отдельно, удалён из канала")
                    if await delete_msg(GROUP_ID, tag_group_mid):
                        print(f"[SPLIT] текст с тегом user={user} удалён из группы (фото пришло отдельно)")

            await send_no_caption(m)
            print("[DEBUG] пропущено: фото без текста (баннер)")
            return

        # Пустое сообщение без фото: пересылка, стикер или видео без подписи.
        # Пересылки из других групп замусоривают группу — удаляем и строго отчитываем.
        group_mid = get_mid(m)
        if await delete_msg(GROUP_ID, group_mid):
            print(f"[FWD] пустое сообщение без фото user={user} удалено из группы")
        else:
            print(f"[FWD] не удалось удалить пустое сообщение без фото user={user}")

        await send_forward_warning(m)
        print("[DEBUG] пропущено: нет текста (форвард или пустое сообщение)")
        return

    lowered = text.lower()
    is_ad = "#реклама" in lowered

    # Услуги и регулярная торговля — только через владельца: пост с #услуги не публикуем.
    # Реклама с ИНН/ERID проверяется только на маркировку — услуги её не трогают.
    if not is_ad and "#услуги" in lowered:
        group_mid = get_mid(m)
        if SERVICES_DELETE:
            if await delete_msg(GROUP_ID, group_mid):
                print(f"[SERV] пост с #услуги user={user} удалён из группы")
            else:
                print(f"[SERV] не удалось удалить пост с #услуги user={user}")
        await send_services_warning(m)
        print("[DEBUG] пропущено: #услуги — только через владельца")
        return

    # Стоп-слова: перекрывают любые теги, кроме оформленной рекламы.
    # Реклама с ИНН/ERID проходит только проверку маркировки.
    if not is_ad:
        found = find_stop_words(text)
        if found:
            await reject_post(m, user, f"пост со стоп-словами {found[:3]}", stop_warning_text(found))
            return

        found = find_links(text)
        if found:
            await reject_post(m, user, f"пост со ссылкой {found[:3]}", link_warning_text(found))
            return

    if not has_valid_tag(lowered):
        if len(text) >= 20 and user:
            # Просто текст без тега: остаётся в группе, мягкая подсказка.
            # НИКОГДА не удаляем — даже если недавно человек присылал фото.
            save_pending(user, get_mid(m), getattr(m, "timestamp", 0))
            today = today_key(m)
            if reminds.get(str(user), "") != today:
                reminds[str(user)] = today
                REMIND_DB.write_text(json.dumps(reminds, ensure_ascii=False))

                # Проверяем подписку на канал
                subscribed = await is_channel_member(user)
                extra = ""
                if subscribed is False:
                    extra = f'\n\n📲 И подпишись на канал, чтобы не пропускать объявления: {CHANNEL_URL}'
                    print(f"[CHECK] user={user} не в канале — добавляю призыв подписаться")

                await send_reminder(
                    m,
                    (
                        "Чтобы объявление автоматически улетело в канал — "
                        f"начни пост с хештега: {TAG_HINT}. Подробности — в закрепе группы 📌{extra}"
                    ),
                )
        print("[DEBUG] пропущено: нет нужного тега")
        return

    await process_post(m, text)


@dp.message_edited()
async def on_edit(event: MessageEdited):
    m = event.message
    text = fix_hashtags(get_message_text(m))
    group_mid = get_mid(m)

    print(f"[EDIT] сообщение отредактировано | mid={group_mid} | text={text[:50]!r}")

    if get_chat_id(m) != GROUP_ID or not group_mid:
        return

    admin = bool(m.sender) and is_admin(getattr(m.sender, "user_id", None))

    channel_mid = edits_map.get(str(group_mid))
    lowered = text.lower()
    has_tag = has_valid_tag(lowered)
    is_ad = "#реклама" in lowered

    # В канале поста ещё нет. Если хештег появился при правке — отправляем как новый пост
    if channel_mid is None:
        if has_tag and text and not admin:
            # Услуги через владельца: правка с #услуги в канал не уходит
            if not is_ad and "#услуги" in lowered:
                print("[EDIT] правка с #услуги — не публикуем")
                await send_services_warning(m)
                return
            if not is_ad:
                found = find_stop_words(text)
                if found:
                    await reject_post(m, m.sender.user_id if m.sender else None,
                                      f"правка со стоп-словами {found[:3]}", stop_warning_text(found))
                    return
                found = find_links(text)
                if found:
                    await reject_post(m, m.sender.user_id if m.sender else None,
                                      f"правка со ссылкой {found[:3]}", link_warning_text(found))
                    return
            print("[EDIT] в правке появился хештег — отправляем в канал")
            await process_post(m, text)
        return

    try:
        if not admin:
            if not is_ad:
                if "#услуги" in lowered:
                    if await delete_msg(CHANNEL_ID, channel_mid):
                        print("[EDIT] пост удалён из канала (услуги)")
                    del edits_map[str(group_mid)]
                    EDITS_DB.write_text(json.dumps(edits_map, ensure_ascii=False))
                    await send_services_warning(m)
                    return
                found = find_stop_words(text)
                if found:
                    if await delete_msg(CHANNEL_ID, channel_mid):
                        print(f"[STOP] пост удалён из канала (стоп-слова {found[:3]})")
                    del edits_map[str(group_mid)]
                    EDITS_DB.write_text(json.dumps(edits_map, ensure_ascii=False))
                    await reject_post(m, m.sender.user_id if m.sender else None,
                                      f"правка со стоп-словами {found[:3]}", stop_warning_text(found))
                    return
                found = find_links(text)
                if found:
                    if await delete_msg(CHANNEL_ID, channel_mid):
                        print(f"[STOP] пост удалён из канала (ссылки {found[:3]})")
                    del edits_map[str(group_mid)]
                    EDITS_DB.write_text(json.dumps(edits_map, ensure_ascii=False))
                    await reject_post(m, m.sender.user_id if m.sender else None,
                                      f"правка со ссылкой {found[:3]}", link_warning_text(found))
                    return
            else:
                # Реклама проверяется только на ИНН/ERID: стёр маркировку — снимаем
                ad_info_check, _ = split_ad_info(text)
                if not ad_info_check:
                    if await delete_msg(CHANNEL_ID, channel_mid):
                        print("[EDIT] реклама удалена из канала (ИНН/ERID стёрт)")
                    del edits_map[str(group_mid)]
                    EDITS_DB.write_text(json.dumps(edits_map, ensure_ascii=False))
                    await send_reminder(m, AD_INFO_TEXT)
                    return

        if not has_tag or not text:
            if await delete_msg(CHANNEL_ID, channel_mid):
                print("[EDIT] пост удалён из канала (тег убран)")
            del edits_map[str(group_mid)]
            EDITS_DB.write_text(json.dumps(edits_map, ensure_ascii=False))
            return

        if "тест" in lowered:
            return

        is_ad_final = is_ad
        ad_info, clean_text = split_ad_info(text) if is_ad_final else ("", text)
        new_text = build_post_text(m, is_ad_final, clean_text)

        await bot.edit_message(message_id=channel_mid, text=new_text, format="html")
        print("[EDIT] пост в канале обновлён")

        # Реклама, добавленная правкой, тоже обязана попасть в лог маркировки
        if is_ad_final and ad_info:
            await log_ad(
                today_key(m),
                m.sender.user_id if m.sender else None,
                ad_info,
                group_mid=group_mid,
            )
            # Реквизиты в учёте показов обновляем, чтобы в отчёте был актуальный ИНН/erid
            entry = ad_stats.get("posts", {}).get(str(channel_mid))
            if entry:
                entry["info"] = ad_info
                save_ad_stats()
    except Exception as e:
        print(f"[EDIT] ошибка: {e!r}")


async def main():
    run_bg(views_poller())  # фоновый учёт показов рекламных постов
    print("Бот запущен, слушаю сообщения...")
    try:
        await dp.start_polling(bot)
    except Exception:
        print("КРИТИЧЕСКАЯ ОШИБКА ЗАПУСКА:")
        print(traceback.format_exc())


asyncio.run(main())
