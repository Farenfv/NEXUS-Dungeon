import asyncio

from app.gpu import GpuScheduler


def test_cancelled_waiting_writer_wakes_blocked_text():
    async def check():
        scheduler = GpuScheduler()
        entered = asyncio.Event()
        async def write():
            async with scheduler.exclusive():
                pass
        async def read():
            async with scheduler.text():
                entered.set()
        async with scheduler.text():
            writer = asyncio.create_task(write())
            await asyncio.sleep(0)
            reader = asyncio.create_task(read())
            await asyncio.sleep(0)
            assert scheduler.status()["exclusive_waiting"] == 1
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)
            try:
                await asyncio.wait_for(entered.wait(), .1)
            finally:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
        assert scheduler.status() == {"text_jobs": 0, "exclusive": False, "exclusive_waiting": 0, "label": ""}
    asyncio.run(check())
