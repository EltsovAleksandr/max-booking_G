"""Точка входа бота. Обработка /start запланирована на шаг 1.4."""
import os
from pathlib import Path

from dotenv import load_dotenv


def main():
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    if not os.getenv("BOT_TOKEN"):
        raise SystemExit("Укажи BOT_TOKEN в .env")
    print("Токен задан. Подключение к MAX пока не реализовано.")


if __name__ == "__main__":
    main()
