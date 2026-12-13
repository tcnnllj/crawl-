from __future__ import annotations

import asyncio
import inspect
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class _ModelCallScope:
    before_call: Callable[[], Any]
    cancel_event: asyncio.Event | None


_model_call_scope: ContextVar[_ModelCallScope | None] = ContextVar("model_call_scope", default=None)


@asynccontextmanager
async def model_call_scope(before_call: Callable[[], Any], cancel_event: asyncio.Event | None = None):
    """Share call accounting with nested tools while isolating concurrent runs."""
    token = _model_call_scope.set(_ModelCallScope(before_call, cancel_event))
    try:
        yield
    finally:
        _model_call_scope.reset(token)


async def await_or_cancel(awaitable, cancel_event: asyncio.Event | None):
    if cancel_event is None:
        return await awaitable
    operation = asyncio.create_task(awaitable)
    cancellation = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait({operation, cancellation}, return_when=asyncio.FIRST_COMPLETED)
        if cancellation in done:
            raise asyncio.CancelledError
        return operation.result()
    finally:
        for child in (operation, cancellation):
            if not child.done():
                child.cancel()
        await asyncio.gather(operation, cancellation, return_exceptions=True)


async def complete_model(model, request):
    scope = _model_call_scope.get()
    if scope is None:
        return await model.complete(request)
    await asyncio.sleep(0)
    if scope.cancel_event is not None and scope.cancel_event.is_set():
        raise asyncio.CancelledError
    reservation = scope.before_call()
    if inspect.isawaitable(reservation):
        await reservation
    if scope.cancel_event is not None and scope.cancel_event.is_set():
        raise asyncio.CancelledError
    return await await_or_cancel(model.complete(request), scope.cancel_event)
