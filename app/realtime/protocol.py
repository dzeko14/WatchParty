import asyncio
from typing import Annotated, Any, Literal, assert_never

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

import app.models.message
from app.models.room import Room
from app.models.user import User
from app.realtime.manager import manager
from app.schemas.message import MessageRead

MAX_MESSAGE_CHAR_LIMIT = 2000


class Typing(BaseModel):
    type: Literal["typing"]


class Message(BaseModel):
    type: Literal["message"]
    text: str = Field(min_length=1, max_length=MAX_MESSAGE_CHAR_LIMIT)


MassageType = Annotated[Typing | Message, Field(discriminator="type")]
massage_type_adapter: TypeAdapter[MassageType] = TypeAdapter(MassageType)


async def handle(
    websocket: WebSocket,
    session: AsyncSession,
    queue: asyncio.Queue[dict[str, Any]],
    user: User,
    room: Room,
) -> None:
    frame = await websocket.receive()
    frame_type = frame["type"]
    if frame_type == "websocket.disconnect":
        raise WebSocketDisconnect()

    try:
        raw_json = str(frame.get("text", ""))
        message_type = massage_type_adapter.validate_json(raw_json)
    except ValidationError as e:
        err = e.errors()[0]
        queue.put_nowait({"type": "error", "text": err["type"]})
        return
    match message_type:
        case Typing():
            manager.broadcast(
                room_id=room.id,
                message={
                    "type": "typing",
                    "user_id": str(user.id),
                    "name": user.display_name,
                },
                skip_user_id=user.id,
            )
        case Message():
            message = app.models.message.Message(
                user_id=user.id, room_id=room.id, text=message_type.text
            )
            session.add(message)
            await session.commit()
            message_read = MessageRead.model_validate(message)
            message_read.name = user.display_name
            manager.broadcast(
                room_id=room.id,
                message={"type": "message", **message_read.model_dump(mode="json")},
            )
        case _:
            assert_never(message_type)
