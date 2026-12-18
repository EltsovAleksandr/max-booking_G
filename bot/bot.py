import os
import sys
import time
from datetime import date

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv
load_dotenv()

from backend.database import SessionLocal
from backend.models import Owner, Booking, Slot

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
MINIAPP_URL = os.getenv("MINIAPP_URL", "https://example.github.io/your-repo/")
BASE_URL = os.getenv("MAX_BOT_API_URL", "https://platform-api.max.ru").rstrip("/")


class MaxBotClient:
    def __init__(self, token: str):
        self.token = token
        self.http = httpx.Client(timeout=45, headers={"Authorization": token})

    def get_updates(self, marker=None):
        # TODO: сверить эндпоинт и формат ответа обновлений с документацией
        params = {"limit": 50}
        if marker is not None:
            params["marker"] = marker
        r = self.http.get(self.base_url + "/updates", params=params)
        r.raise_for_status()
        return r.json()

    def send_text(self, chat_id: int, text: str):
        # TODO: сверить эндпоинт отправки сообщений и формат кнопок.
        # MVP: текстовое сообщение со ссылками; кнопки клавиатуры — следующий шаг.
        r = self.http.post(self.base_url + "/messages",
                           params={"chat_id": chat_id},
                           json={"text": text})
        r.raise_for_status()
        return r.json()

    base_url = property(lambda self: BASE_URL)


def extract_message(update: dict):
    """Достаёт (chat_id, user_id, text) из обновления.

    TODO: сверить структуру update с документацией. Ожидание:
    {"message": {"sender": {"user_id": ...}, "recipient": {"chat_id": ...},
                 "body": {"text": "..."}}}
    """
    if update.get("update_type") == "bot_started":
        return update.get("chat_id"), (update.get("user") or {}).get("user_id"), "/start"
    msg = update.get("message") or {}
    if (msg.get("recipient") or {}).get("chat_type") != "dialog":
        return None, None, ""
    sender = (msg.get("sender") or {})
    recipient = (msg.get("recipient") or {})
    text = ((msg.get("body") or {}).get("text")) or ""
    chat_id = recipient.get("chat_id")
    user_id = sender.get("user_id")
    return chat_id, user_id, text


def find_owner(db, user_id):
    return db.query(Owner).filter(Owner.max_user_id == user_id).first()


def handle_start(bot, chat_id, user_id, db):
    owner = find_owner(db, user_id)
    lines = [
        "Привет! Здесь можно записаться к вашему бизнесу, а владельцам — принимать записи.",
        "",
    ]
    if owner:
        lines.append(f"Вы зарегистрированы как владелец «{owner.business_name or owner.name}».")
        lines.append(f"Открыть кабинет: {MINIAPP_URL}")
        lines.append("")
        lines.append("Клиенту: напишите «Записаться» или «Мои записи».")
    else:
        lines.append("Записаться на услугу: " + MINIAPP_URL)
        lines.append("У вас бизнес? Напишите боту: Я владелец")
    bot.send_text(chat_id, "\n".join(lines))


def handle_become_owner(bot, chat_id, user_id, db):
    owner = find_owner(db, user_id)
    if owner:
        bot.send_text(chat_id, f"Вы уже зарегистрированы как владелец. Кабинет: {MINIAPP_URL}")
        return
    owner = Owner(max_user_id=user_id, name="Владелец", business_name=None)
    db.add(owner)
    db.commit()
    bot.send_text(chat_id,
        "Готово! Теперь вы владелец.\n\n"
        f"Откройте кабинет: {MINIAPP_URL}\n"
        "1. Задайте название бизнеса.\n"
        "2. Добавьте услуги.\n"
        "3. Откройте слоты на нужную дату.\n"
        "4. Отправьте клиентам ссылку бота или QR-код из кабинета MAX для партнёров.\n\n"
        "Запись для ваших клиентов бесплатна в рамках пилота.")


def handle_book(bot, chat_id, user_id):
    bot.send_text(chat_id, "Открыть запись: " + MINIAPP_URL)


def handle_my_bookings(bot, chat_id, user_id, db):
    rows = (db.query(Booking, Slot)
              .join(Slot, Booking.slot_id == Slot.id)
              .filter(Booking.client_max_user_id == user_id)
              .order_by(Slot.date, Slot.time)
              .all())
    if not rows:
        bot.send_text(chat_id, "У вас пока нет записей. Напишите «Записаться».")
        return
    lines = ["Ваши записи:"]
    for b, s in rows:
        lines.append(f"• {s.date.strftime('%d.%m.%Y')} в {s.time}")
    lines.append("")
    lines.append("Отменить/перенести — пока через бизнес. Скоро добавим кнопку отмены.")
    bot.send_text(chat_id, "\n".join(lines))


def process_update(bot, update, db):
    chat_id, user_id, text = extract_message(update)
    if chat_id is None or user_id is None:
        return
    t = (text or "").strip()
    low = " ".join(t.lower().split())
    if t.startswith("/start") or t == "старт":
        handle_start(bot, chat_id, user_id, db)
    elif low in ("я владелец", "владелец", "/owner"):
        handle_become_owner(bot, chat_id, user_id, db)
    elif "мои записи" in low or low == "записи":
        handle_my_bookings(bot, chat_id, user_id, db)
    elif "запис" in low:
        handle_book(bot, chat_id, user_id)
    elif low in ("помощь", "/help", "help"):
        bot.send_text(chat_id, "Команды: /start, «Записаться», «Мои записи», «Я владелец».")


def run():
    if not BOT_TOKEN:
        print("BOT_TOKEN не задан. Заполните .env и перезапустите.")
        return
    bot = MaxBotClient(BOT_TOKEN)
    print("Бот запущен, жду обновления...")
    marker = None
    while True:
        try:
            data = bot.get_updates(marker)
            marker = data.get("marker", marker)
            for upd in data.get("updates", []):
                db = SessionLocal()
                try:
                    process_update(bot, upd, db)
                finally:
                    db.close()
        except KeyboardInterrupt:
            print("Остановлено")
            return
        except Exception as e:
            print("Ошибка polling:", e)
            time.sleep(3)


if __name__ == "__main__":
    run()
