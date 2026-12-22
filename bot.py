#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
БОТ ПРИЁМА ЗАЯВОК — авто из Беларуси
====================================
Спрашивает: машина → бюджет → город → контакт → срок.
Присылает карточку лида тебе в личку и в группу.
Никаких сторонних библиотек: только стандартный Python 3.8+.

Запуск:
    python3 bot.py            # рабочий режим
    python3 bot.py --selftest # проверка логики без интернета

Настройки — в файле config.json рядом со скриптом.
"""
import json
import os
import sys
import time
import threading
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
DATA_DIR = os.path.join(BASE, "data")
LEADS_JSON = os.path.join(DATA_DIR, "leads.json")
LEADS_CSV = os.path.join(DATA_DIR, "leads.csv")
STATE_JSON = os.path.join(DATA_DIR, "state.json")

HELLO = (
    "Здравствуйте! Это заявка на подбор авто из Беларуси.\n\n"
    "Пять коротких вопросов — минута. Дальше с вами свяжется специалист."
)
ASK_CAR = "1 из 5. Какая машина нужна?\n\nНапример: Skoda Octavia 1.4, автомат, 2019–2021"
ASK_BUDGET = "2 из 5. Бюджет?"
ASK_CITY = "3 из 5. В каком городе получать машину?"
ASK_CONTACT = "4 из 5. Как с вами связаться?\n\nНик в Telegram или телефон — как удобнее."
ASK_WHEN = "5 из 5. Когда планируете покупку?"
ASK_CONFIRM = (
    "Проверьте, всё верно:\n\n{card}\n\n"
    "Нажимая «Отправить», вы соглашаетесь на передачу этих данных "
    "специалисту по подбору авто для ответа на заявку."
)
DONE = (
    "Готово, заявка принята.\n\n"
    "Специалист ответит в течение дня. Если хотите что-то добавить — "
    "просто напишите сообщением."
)

BUDGETS = ["до 1 млн", "1–1,5 млн", "1,5–2 млн", "2–3 млн", "больше 3 млн", "свой вариант"]
WHENS = ["сейчас", "в течение месяца", "пока смотрю"]

FIELD_NAMES = {"car": "Машина", "budget": "Бюджет", "city": "Город",
               "contact": "Контакт", "when": "Срок"}
STEPS = ["car", "budget", "city", "contact", "when"]


# ------------------------------------------------------------------ конфиг
def load_config():
    cfg = {"bot_token": "", "owner_id": 0, "group_id": 0, "spam_seconds": 20}
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    cfg["bot_token"] = os.environ.get("BOT_TOKEN", cfg.get("bot_token", ""))
    if os.environ.get("OWNER_ID"):
        cfg["owner_id"] = int(os.environ["OWNER_ID"])
    if os.environ.get("GROUP_ID"):
        cfg["group_id"] = int(os.environ["GROUP_ID"])
    return cfg


# ------------------------------------------------------------------ файлы
def _ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, data):
    _ensure_dirs()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_state():
    return _read_json(STATE_JSON, {})


def save_state(state):
    _write_json(STATE_JSON, state)


def next_lead_id():
    leads = _read_json(LEADS_JSON, [])
    return "P-%02d" % (len(leads) + 1)


def save_lead(lead):
    leads = _read_json(LEADS_JSON, [])
    leads.append(lead)
    _write_json(LEADS_JSON, leads)
    _ensure_dirs()
    new_file = not os.path.exists(LEADS_CSV)
    with open(LEADS_CSV, "a", encoding="utf-8-sig", newline="") as f:
        if new_file:
            f.write("id;дата;машина;бюджет;город;контакт;срок;статус\n")
        f.write(";".join([lead["id"], lead["time"], lead["car"].replace(";", ","),
                          lead["budget"], lead["city"].replace(";", ","),
                          lead["contact"].replace(";", ","), lead["when"], "новый"]) + "\n")
    return leads


# ------------------------------------------------------------------ карточка
def format_card(d):
    """одна строка для быстрого чтения + расшифровка"""
    line = "%s · %s · %s · бюджет %s · %s · %s" % (
        d.get("id", "P-?"), d.get("city", "—"), d.get("contact", "—"),
        d.get("budget", "—"), d.get("car", "—"), d.get("when", "—"))
    full = (
        "{id}\n\n"
        "Машина: {car}\n"
        "Бюджет: {budget}\n"
        "Город: {city}\n"
        "Контакт: {contact}\n"
        "Срок: {when}\n"
        "{source_line}Время: {time}"
    ).format(source_line=("Источник: %s\n" % d["source"]) if d.get("source") else "",
             **{k: d.get(k, "—") for k in
                ("id", "car", "budget", "city", "contact", "when", "time")})
    return line, full


def now_str():
    return time.strftime("%d.%m %H:%M")


def lead_targets(cfg):
    """кому уходит карточка: владельцу в личку и в группу"""
    targets = []
    if cfg.get("owner_id"):
        targets.append(cfg["owner_id"])
    if cfg.get("group_id") and cfg["group_id"] not in targets:
        targets.append(cfg["group_id"])
    return targets


# ------------------------------------------------------------------ телеграм
class Tg:
    """минимальный клиент Bot API на стандартной библиотеке"""

    def __init__(self, token):
        self.token = token
        self.api = "https://api.telegram.org/bot%s/" % token

    def call(self, method, **params):
        data = json.dumps(params).encode("utf-8")
        req = urllib.request.Request(self.api + method, data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            print("  ошибка вызова %s: %s" % (method, e))
            return {"ok": False}

    def get_updates(self, offset, timeout=25):
        res = self.call("getUpdates", offset=offset, timeout=timeout,
                        allowed_updates=["message", "callback_query"])
        return res.get("result", []) if res.get("ok") else []

    def send(self, chat_id, text, keyboard=None):
        params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
        if keyboard:
            params["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("sendMessage", **params)

    def answer(self, callback_id, text=""):
        return self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)


def kb(options, prefix):
    return [[{"text": o, "callback_data": "%s:%d" % (prefix, i)}] for i, o in enumerate(options)]


# ------------------------------------------------------------------ логика
class Bot:
    def __init__(self, tg, cfg):
        self.tg = tg
        self.cfg = cfg
        self.state = load_state()

    # ---------- вспомогательное
    def _user(self, uid):
        u = self.state.setdefault(str(uid), {})
        u.setdefault("step", None)
        u.setdefault("data", {})
        u.setdefault("last_seen", 0)
        return u

    def _reset(self, uid):
        self.state[str(uid)] = {"step": None, "data": {}, "last_seen": time.time()}

    def _ask(self, chat_id, uid):
        u = self._user(uid)
        step = u["step"]
        if step == "car":
            self.tg.send(chat_id, ASK_CAR)
        elif step == "budget":
            self.tg.send(chat_id, ASK_BUDGET, kb(BUDGETS, "b"))
        elif step == "city":
            self.tg.send(chat_id, ASK_CITY)
        elif step == "contact":
            self.tg.send(chat_id, ASK_CONTACT)
        elif step == "when":
            self.tg.send(chat_id, ASK_WHEN, kb(WHENS, "w"))
        elif step == "confirm":
            d = u["data"]
            d.setdefault("id", next_lead_id())
            card = "\n".join("%s: %s" % (FIELD_NAMES[k], d.get(k, "—")) for k in STEPS)
            self.tg.send(chat_id, ASK_CONFIRM.format(card=card),
                         [[{"text": "Отправить", "callback_data": "send"}],
                          [{"text": "Заполнить заново", "callback_data": "restart"}]])

    def _advance(self, uid, chat_id):
        u = self._user(uid)
        try:
            i = STEPS.index(u["step"])
            u["step"] = STEPS[i + 1] if i + 1 < len(STEPS) else "confirm"
        except ValueError:
            u["step"] = "car"
        save_state(self.state)
        self._ask(chat_id, uid)

    # ---------- вход
    def handle_update(self, upd):
        if "message" in upd:
            self.on_message(upd["message"])
        elif "callback_query" in upd:
            self.on_callback(upd["callback_query"])

    def on_message(self, msg):
        chat_id = msg["chat"]["id"]
        uid = msg["from"]["id"]
        text = (msg.get("text") or "").strip()
        cmd = text.split("@")[0].lower()

        if cmd in ("/start", "/new", "/zayavka"):
            payload = text.split(maxsplit=1)[1].strip().lower() if len(text.split()) > 1 else ""
            self._reset(uid)
            if payload:
                self.state[str(uid)]["data"]["source"] = payload[:32]
            self.tg.send(chat_id, HELLO)
            u = self._user(uid)
            u["step"] = "car"
            save_state(self.state)
            self._ask(chat_id, uid)
            return

        if cmd == "/cancel":
            self._reset(uid)
            save_state(self.state)
            self.tg.send(chat_id, "Отменил. Начать заново — /start")
            return

        if cmd == "/myid":
            self.tg.send(chat_id, "Ваш chat_id: %s\nchat_id этой группы: %s"
                         % (uid, chat_id))
            return

        if cmd in ("/last", "/stats") and uid == self.cfg.get("owner_id"):
            self.owner_report(chat_id, cmd)
            return

        u = self._user(uid)
        if not u["step"]:
            self.tg.send(chat_id, "Чтобы оставить заявку — /start")
            return
        if u["step"] == "confirm":
            self.tg.send(chat_id, "Нажмите «Отправить» выше или «Заполнить заново».")
            return
        if not text:
            self.tg.send(chat_id, "Нужен текстовый ответ. Напишите, пожалуйста.")
            return

        u["data"][u["step"]] = text[:300]
        self._advance(uid, chat_id)

    def on_callback(self, cb):
        chat_id = cb["message"]["chat"]["id"]
        uid = cb["from"]["id"]
        data = cb.get("data", "")
        self.tg.answer(cb["id"])
        u = self._user(uid)

        if data == "restart":
            self._reset(uid)
            u = self._user(uid)
            u["step"] = "car"
            save_state(self.state)
            self.tg.send(chat_id, "Начнём заново.")
            self._ask(chat_id, uid)
            return

        if data.startswith("b:") and u["step"] == "budget":
            i = int(data.split(":")[1])
            if BUDGETS[i] == "свой вариант":
                self.tg.send(chat_id, "Напишите бюджет суммой или диапазоном.")
                return
            u["data"]["budget"] = BUDGETS[i]
            self._advance(uid, chat_id)
            return

        if data.startswith("w:") and u["step"] == "when":
            u["data"]["when"] = WHENS[int(data.split(":")[1])]
            self._advance(uid, chat_id)
            return

        if data == "send" and u["step"] == "confirm":
            self.finish(chat_id, uid)
            return

    # ---------- финал
    def finish(self, chat_id, uid):
        u = self._user(uid)
        d = u["data"]
        d["id"] = d.get("id") or next_lead_id()
        d["time"] = now_str()
        d["tg"] = "@" + (u.get("username") or "")
        d["tg_chat"] = uid

        if time.time() - u.get("last_seen", 0) < self.cfg.get("spam_seconds", 20):
            self.tg.send(chat_id, "Заявка уже отправлена. Подождите немного.")
            return
        u["last_seen"] = time.time()

        save_lead(d)
        line, full = format_card(d)

        for t in lead_targets(self.cfg):
            self.tg.send(t, "НОВАЯ ЗАЯВКА\n\n" + full)

        self.tg.send(chat_id, DONE)
        self._reset(uid)
        save_state(self.state)
        print("  лид %s: %s" % (d["id"], line))

    def owner_report(self, chat_id, cmd):
        leads = _read_json(LEADS_JSON, [])
        if not leads:
            self.tg.send(chat_id, "Заявок пока нет.")
            return
        if cmd == "/last":
            tail = leads[-5:]
            txt = "Последние %d:\n\n" % len(tail)
            txt += "\n\n".join("%s · %s · %s · %s" % (l["id"], l["city"], l["contact"], l["budget"])
                               for l in tail)
            self.tg.send(chat_id, txt)
        else:
            today = time.strftime("%d.%m")
            t = [l for l in leads if l["time"].startswith(today)]
            self.tg.send(chat_id, "Всего заявок: %d\nСегодня: %d\nПоследняя: %s"
                         % (len(leads), len(t), leads[-1]["id"]))

    # ---------- цикл
    def run(self):
        print("бот запущен, жду сообщения…")
        offset = 0
        while True:
            updates = self.tg.get_updates(offset)
            for upd in updates:
                offset = upd["update_id"] + 1
                try:
                    self.handle_update(upd)
                except Exception as e:
                    print("  ошибка обработки: %s" % e)


# ------------------------------------------------------------------ самопроверка
def selftest():
    """прогон диалога без интернета: проверяем шаги и формат карточки"""
    os.makedirs(DATA_DIR, exist_ok=True)
    for f in (LEADS_JSON, LEADS_CSV, STATE_JSON):
        if os.path.exists(f):
            os.remove(f)

    log = []

    class FakeTg:
        def send(self, chat_id, text, keyboard=None):
            log.append(("send", chat_id, text))

        def answer(self, *a, **k):
            pass

        def get_updates(self, *a, **k):
            return []

    bot = Bot(FakeTg(), {"owner_id": 111, "group_id": 222, "spam_seconds": 0})

    def msg(text):
        bot.handle_update({"message": {"chat": {"id": 999}, "from": {"id": 999}, "text": text}})

    def btn(data):
        bot.handle_update({"callback_query": {"id": "1", "from": {"id": 999},
                                              "message": {"chat": {"id": 999}},
                                              "data": data}})

    msg("/start")                                  # → вопрос 1: машина
    msg("Skoda Octavia 1.4, автомат, 2019")        # → вопрос 2: бюджет
    btn("b:2")                                     # 1,5–2 млн → вопрос 3: город
    msg("Казань")                                  # → вопрос 4: контакт
    msg("@sergey_tg")                              # → вопрос 5: срок
    btn("w:0")                                     # сейчас → подтверждение
    btn("send")                                    # отправка

    ok = True
    leads = _read_json(LEADS_JSON, [])
    if len(leads) != 1:
        print("ОШИБКА: заявка не сохранена")
        ok = False
    else:
        line, full = format_card(leads[0])
        print("\nКарточка лида:\n" + full)
        print("\nСтрока для быстрого чтения:\n" + line)
        for field in ("car", "budget", "city", "contact", "when", "id", "time"):
            if not leads[0].get(field):
                print("ОШИБКА: пустое поле", field)
                ok = False
    notified = [l for l in log if l[0] == "send" and l[1] in (111, 222)]
    if len(notified) != 2:
        print("ОШИБКА: уведомления ушли не всем адресатам:", [l[1] for l in notified])
        ok = False
    print("\nшагов диалога: %d, сообщений отправлено: %d" % (len(STEPS) + 1, len(log)))
    print("САМОПРОВЕРКА:", "ОК" if ok else "ЕСТЬ ОШИБКИ")
    for f in (LEADS_JSON, LEADS_CSV, STATE_JSON):
        if os.path.exists(f):
            os.remove(f)
    return 0 if ok else 1


# ------------------------------------------------------------------ заявки с сайта
_ip_hits = {}
_ip_lock = threading.Lock()


def _clean(v, limit=200):
    return str(v or "").replace("\r", " ").replace("\n", " ").strip()[:limit]


def site_lead(bot, payload, ip=""):
    """заявка с сайта: проверка, сохранение, карточка в личку и в группу.
    Возвращает (http-код, ответ для браузера)."""
    now = time.time()
    with _ip_lock:
        hits = [t for t in _ip_hits.get(ip, []) if now - t < 600]
        if len(hits) >= 5:
            return 429, {"ok": False, "error": "too many requests"}
        _ip_hits[ip] = hits + [now]
        if len(_ip_hits) > 500:
            _ip_hits.clear()

    if payload.get("company"):            # ловушка для роботов: на сайте поле скрыто
        return 200, {"ok": True, "id": "—"}

    name = _clean(payload.get("name"), 60)
    contact = _clean(payload.get("contact"), 120)
    city = _clean(payload.get("city"), 60)
    if not name or not contact or not city:
        return 400, {"ok": False, "error": "нужны имя, контакт и город"}

    d = {
        "id": next_lead_id(),
        "car": _clean(payload.get("model"), 120) or "не указано",
        "budget": _clean(payload.get("budget"), 40) or "не указано",
        "city": city,
        "contact": "%s · %s" % (contact, name),
        "when": _clean(payload.get("when"), 40) or "не указано",
        "source": "site",
        "time": now_str(),
    }
    save_lead(d)
    line, full = format_card(d)
    text = "НОВАЯ ЗАЯВКА С САЙТА\n\n" + full
    for t in lead_targets(bot.cfg):
        bot.tg.send(t, text)
    print("  лид с сайта %s: %s" % (d["id"], line))
    return 200, {"ok": True, "id": d["id"]}


def start_health_server(bot=None):
    """HTTP-порт: держит бесплатный хостинг живым и принимает заявки с сайта.
    Включается сам, если задана переменная PORT."""
    port = os.environ.get("PORT")
    if not port:
        return
    import http.server
    import json as _json

    class H(http.server.BaseHTTPRequestHandler):
        def _cors(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Max-Age", "86400")

        def _json(self, code, obj):
            body = _json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            body = b"bot is alive"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._cors()
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not self.path.startswith("/lead"):
                return self._json(404, {"ok": False, "error": "not found"})
            if bot is None:
                return self._json(503, {"ok": False, "error": "bot not ready"})
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if size > 8000:
                    return self._json(413, {"ok": False, "error": "too big"})
                payload = _json.loads(self.rfile.read(size).decode("utf-8") or "{}")
                if not isinstance(payload, dict):
                    raise ValueError("bad payload")
            except Exception:
                return self._json(400, {"ok": False, "error": "bad json"})
            ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()
            code, out = site_lead(bot, payload, ip)
            return self._json(code, out)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("0.0.0.0", int(port)), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("health-порт %s открыт" % port)
    print("приём заявок с сайта: POST /lead")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    cfg = load_config()
    if not cfg.get("bot_token"):
        print("Нет токена. Положите его в config.json (поле bot_token) "
              "или в переменную окружения BOT_TOKEN.")
        sys.exit(1)
    bot = Bot(Tg(cfg["bot_token"]), cfg)
    start_health_server(bot)
    bot.run()
