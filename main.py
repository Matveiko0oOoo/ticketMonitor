"""
Minimal top-level entry point.
Delegates entirely to app.bot.main so the package structure stays clean
and the Dockerfile ENTRYPOINT stays simple: `python main.py`.
"""
from app.bot import main
import asyncio

if __name__ == "__main__":
    asyncio.run(main())
