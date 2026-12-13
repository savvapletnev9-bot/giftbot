# Точка входа для хостинга (bothost и т.п.): запускает gift_bot.py
import asyncio

from gift_bot import main

if __name__ == "__main__":
    asyncio.run(main())
