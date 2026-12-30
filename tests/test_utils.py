import asyncio
import gc
import logging

import pytest

import zigpy_znp.commands as c
import zigpy_znp.types as t
from zigpy_znp.utils import combine_concurrent_calls, deduplicate_commands


def test_command_deduplication_simple():
    c1 = c.SYS.Ping.Rsp(partial=True)
    c2 = c.UTIL.TimeAlive.Rsp(Seconds=12)

    assert deduplicate_commands([]) == ()
    assert deduplicate_commands([c1]) == (c1,)
    assert deduplicate_commands([c1, c1]) == (c1,)
    assert deduplicate_commands([c1, c2]) == (c1, c2)
    assert deduplicate_commands([c2, c1, c2]) == (c2, c1)


def test_command_deduplication_complex():
    result = deduplicate_commands(
        [
            c.SYS.Ping.Rsp(Capabilities=t.MTCapabilities.SYS),
            # Duplicating matching commands shouldn't do anything
            c.SYS.Ping.Rsp(partial=True),
            c.SYS.Ping.Rsp(partial=True),
            # Matching against different command types should also work
            c.UTIL.TimeAlive.Rsp(Seconds=12),
            c.UTIL.TimeAlive.Rsp(Seconds=10),
            c.AppConfig.BDBCommissioningNotification.Callback(
                partial=True, Status=c.app_config.BDBCommissioningStatus.InProgress
            ),
            c.AppConfig.BDBCommissioningNotification.Callback(
                partial=True,
                Status=c.app_config.BDBCommissioningStatus.InProgress,
                Mode=c.app_config.BDBCommissioningProcedure.NwkFormation,
            ),
            c.AppConfig.BDBCommissioningNotification.Callback(
                partial=True,
                Status=c.app_config.BDBCommissioningStatus.InProgress,
                Mode=c.app_config.BDBCommissioningProcedure.NwkFormation,
                RemainingModes=c.app_config.BDBCommissioningMode.InitiatorTouchLink,
            ),
            c.AppConfig.BDBCommissioningNotification.Callback(
                partial=True,
                RemainingModes=c.app_config.BDBCommissioningMode.InitiatorTouchLink,
            ),
        ]
    )

    assert set(result) == {
        c.SYS.Ping.Rsp(partial=True),
        c.UTIL.TimeAlive.Rsp(Seconds=12),
        c.UTIL.TimeAlive.Rsp(Seconds=10),
        c.AppConfig.BDBCommissioningNotification.Callback(
            partial=True, Status=c.app_config.BDBCommissioningStatus.InProgress
        ),
        c.AppConfig.BDBCommissioningNotification.Callback(
            partial=True,
            RemainingModes=c.app_config.BDBCommissioningMode.InitiatorTouchLink,
        ),
    }


async def test_combine_concurrent_calls():
    class TestFuncs:
        def __init__(self):
            self.slow_calls = 0
            self.slow_error_calls = 0

        async def slow(self, n=None):
            await asyncio.sleep(0.1)
            self.slow_calls += 1
            return (self.slow_calls, n)

        async def slow_error(self, n=None):
            await asyncio.sleep(0.1)
            self.slow_error_calls += 1
            raise RuntimeError()

        combined_slow = combine_concurrent_calls(slow)
        combined_slow_error = combine_concurrent_calls(slow_error)

    f = TestFuncs()

    assert f.slow_calls == 0

    await f.slow()
    assert f.slow_calls == 1

    await f.combined_slow()
    assert f.slow_calls == 2

    results = await asyncio.gather(*[f.combined_slow() for _ in range(5)])
    assert results == [(3, None)] * 5
    assert f.slow_calls == 3

    results = await asyncio.gather(*[f.combined_slow() for _ in range(5)])
    assert results == [(4, None)] * 5
    assert f.slow_calls == 4

    # Unique keyword arguments
    results = await asyncio.gather(*[f.combined_slow(n=i) for i in range(5)])
    assert results == [(5 + i, 0 + i) for i in range(5)]
    assert f.slow_calls == 9

    # Non-unique keyword arguments
    results = await asyncio.gather(*[f.combined_slow(i // 2) for i in range(5)])
    assert results == [(10, 0), (10, 0), (11, 1), (11, 1), (12, 2)]
    assert f.slow_calls == 12

    # Mixed keyword and non-keyword
    results = await asyncio.gather(
        f.combined_slow(0),
        f.combined_slow(n=0),
        f.combined_slow(1),
        f.combined_slow(n=1),
        f.combined_slow(n=1),
    )
    assert results == [(13, 0), (13, 0), (14, 1), (14, 1), (14, 1)]
    assert f.slow_calls == 14

    assert f.slow_error_calls == 0

    with pytest.raises(RuntimeError):
        await f.slow_error()

    assert f.slow_error_calls == 1

    for coro in asyncio.as_completed([f.combined_slow_error() for _ in range(5)]):
        with pytest.raises(RuntimeError):
            await coro

    assert f.slow_error_calls == 2


async def test_combine_concurrent_calls_cancellation():
    """Cancelling one caller must not cancel the call shared with the other callers."""

    calls = 0

    @combine_concurrent_calls
    async def slow(n):
        nonlocal calls
        await asyncio.sleep(0.1)
        calls += 1
        return n

    # The caller that started the shared call is cancelled: the joiner still gets
    # the result
    first = asyncio.create_task(slow(1))
    joiner = asyncio.create_task(slow(1))
    await asyncio.sleep(0.01)

    first.cancel()

    assert await joiner == 1
    assert first.cancelled()
    assert calls == 1

    # A caller that joined an existing call is cancelled: the first caller still gets
    # the result
    first = asyncio.create_task(slow(2))
    joiner = asyncio.create_task(slow(2))
    await asyncio.sleep(0.01)

    joiner.cancel()

    assert await first == 2
    assert joiner.cancelled()
    assert calls == 2

    # A new call is started once the shared one has finished
    assert await slow(2) == 2
    assert calls == 3


async def test_combine_concurrent_calls_all_callers_cancelled():
    """A shared call is cancelled once every caller waiting for it was cancelled."""

    started = 0
    cancelled = 0
    gate = asyncio.Event()

    @combine_concurrent_calls
    async def slow(n):
        nonlocal started, cancelled
        started += 1

        try:
            await gate.wait()
        except asyncio.CancelledError:
            cancelled += 1
            raise

        return n

    # Both callers are cancelled: the shared call is cancelled too
    callers = [asyncio.create_task(slow(1)) for _ in range(2)]
    await asyncio.sleep(0.01)

    for caller in callers:
        caller.cancel()

    await asyncio.gather(*callers, return_exceptions=True)
    await asyncio.sleep(0.01)

    assert all(caller.cancelled() for caller in callers)
    assert (started, cancelled) == (1, 1)

    # A caller that comes right after the last one was cancelled gets a new call, not
    # the one being cancelled
    caller = asyncio.create_task(slow(2))
    await asyncio.sleep(0.01)

    caller.cancel()
    late = asyncio.create_task(slow(2))
    await asyncio.sleep(0.01)

    gate.set()

    assert await late == 2
    assert caller.cancelled()
    assert (started, cancelled) == (3, 2)


async def test_combine_concurrent_calls_cancelled_caller_error():
    """A shared call's error reaches the remaining caller and is not logged."""

    loop = asyncio.get_running_loop()
    unhandled = []
    old_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda loop, context: unhandled.append(context))

    @combine_concurrent_calls
    async def slow_error(n):
        await asyncio.sleep(0.1)
        raise RuntimeError("failed")

    try:
        first = asyncio.create_task(slow_error(1))
        joiner = asyncio.create_task(slow_error(1))
        await asyncio.sleep(0.01)

        first.cancel()

        with pytest.raises(RuntimeError):
            await joiner

        await asyncio.sleep(0.01)
    finally:
        loop.set_exception_handler(old_handler)

    assert first.cancelled()
    assert unhandled == []


async def test_combine_concurrent_calls_cancelled_call_error(caplog):
    """An error a cancelled shared call ends with is logged, not left unretrieved."""

    @combine_concurrent_calls
    async def cleanup_error(n):
        try:
            await asyncio.sleep(10)
        finally:
            raise RuntimeError("cleanup failed")

    caller = asyncio.create_task(cleanup_error(1))
    await asyncio.sleep(0.01)

    with caplog.at_level(logging.DEBUG):
        caller.cancel()

        with pytest.raises(asyncio.CancelledError):
            await caller

        await asyncio.sleep(0.01)
        gc.collect()

    assert "Combined call failed after it was cancelled" in caplog.text
    assert "exception was never retrieved" not in caplog.text


async def test_combine_concurrent_calls_caller_cancelled_after_error():
    """A call's error is retrieved when its caller was cancelled after it failed."""

    loop = asyncio.get_running_loop()
    unhandled = []
    old_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda loop, context: unhandled.append(context))

    gate = asyncio.Event()

    @combine_concurrent_calls
    async def gated_error(n):
        await gate.wait()
        raise RuntimeError("failed")

    try:
        caller = asyncio.create_task(gated_error(1))
        await asyncio.sleep(0.01)

        # The call fails, and its caller is cancelled before it resumes
        gate.set()
        await asyncio.sleep(0)
        caller.cancel()

        with pytest.raises(asyncio.CancelledError):
            await caller

        await asyncio.sleep(0.01)
        gc.collect()
    finally:
        loop.set_exception_handler(old_handler)

    assert unhandled == []
