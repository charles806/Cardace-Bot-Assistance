from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.types import Update


class OwnerOnly(BaseMiddleware):
    def __init__(self, owner_id: int):
        self.owner_id = owner_id

    async def __call__(self, handler: Callable[[Update, dict[str, Any]], Awaitable[Any]],
                       event: Update, data: dict[str, Any]) -> Any:
        message = event.message
        if message is None or message.chat.type != ChatType.PRIVATE:
            return None
        actor = message.from_user
        if (actor is None or actor.is_bot or message.sender_chat is not None
                or actor.id != self.owner_id or message.chat.id != self.owner_id):
            return message.answer("Access denied.")
        data['actor_id'] = actor.id
        return await handler(event, data)
