"""Надіслати ранкове зведення операторам зараз — щоб перевірити.

    docker compose ... exec -T bot python scripts/send_digest.py
"""

import asyncio

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from fxcore.config import settings
from services.bot import digest


async def main() -> None:
    bot = Bot(settings.telegram_bot_token,
              default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        print("Отправлено" if await digest.send_once(bot)
              else "Не отправлено: нет группы операторов")
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
