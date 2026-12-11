import asyncio

import pytest

from app.services.limits import cancel_background_task


@pytest.mark.parametrize("consume_first_cancellation", [False, True])
async def test_background_shutdown_reissues_lost_cancellation(
    consume_first_cancellation: bool,
) -> None:
    started = asyncio.Event()
    swallowed = asyncio.Event()

    async def worker() -> None:
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            if not consume_first_cancellation:
                raise
            swallowed.set()
        await asyncio.sleep(3600)

    task = asyncio.create_task(worker())
    await started.wait()
    await asyncio.wait_for(cancel_background_task(task), 1)
    assert task.cancelled()
    assert swallowed.is_set() == consume_first_cancellation
    await cancel_background_task(task)
