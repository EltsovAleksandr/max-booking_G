import os
import tempfile
import unittest
from unittest.mock import Mock, patch


class BotRoutingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        with patch.dict(os.environ, BOOKING_DB=os.path.join(temp.name, "bot.sqlite3")):
            from bot import bot as module
        cls.module = module

    @staticmethod
    def update(text):
        return {
            "message": {
                "sender": {"user_id": 1},
                "recipient": {"chat_id": 10, "chat_type": "dialog"},
                "body": {"text": text},
            },
        }

    def test_my_bookings_not_redirected_to_booking(self):
        for text in ("Мои записи", "  МОИ   ЗАПИСИ  ", "Записи"):
            with self.subTest(text=text):
                bot = Mock()
                db = Mock()
                db.query.return_value.join.return_value.filter.return_value.order_by.return_value.all.return_value = []
                self.module.process_update(bot, self.update(text), db)
                bot.send_text.assert_called_once_with(
                    10, "У вас пока нет записей. Напишите «Записаться»."
                )

    def test_owner_registration_describes_free_pilot(self):
        bot = Mock()
        db = Mock()
        db.query.return_value.filter.return_value.first.return_value = None
        self.module.process_update(bot, self.update("Я владелец"), db)
        db.add.assert_called_once()
        db.commit.assert_called_once()
        bot.send_text.assert_called_once()
        text = bot.send_text.call_args.args[1]
        self.assertIn("бесплатна в рамках пилота", text)
        self.assertNotIn("14 дней", text)

    def test_book_still_opens_miniapp(self):
        bot = Mock()
        with patch.object(self.module, "MINIAPP_URL", "https://example.invalid/"):
            self.module.process_update(bot, self.update("Записаться"), Mock())
        bot.send_text.assert_called_once_with(10, "Открыть запись: https://example.invalid/")
