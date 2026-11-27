import asyncio
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.api.deps import SessionDep, user_from_token
from app.models.message import Message
from app.models.room import Room, RoomMember
from app.realtime.manager import manager, send_loop
from app.schemas.message import MessageRead

router = APIRouter(prefix="/rooms", tags=["rooms_web_socket"])

logger = logging.getLogger(__name__)


@router.websocket("/{code}/ws")
async def room_socket(
    websocket: WebSocket, session: SessionDep, code: str, token: str = ""
) -> None:
    await websocket.accept()
    user = await user_from_token(token=token, session=session)

    if user is None:
        await websocket.close(code=4001, reason="No user with such id")
        return
    room = await session.scalar(select(Room).where(Room.code == code))
    if room is None:
        await websocket.close(code=4004, reason="There is no room with such code")
        return
    room_membership_user_id = await session.scalar(
        select(RoomMember.user_id).where(
            RoomMember.user_id == user.id, RoomMember.room_id == room.id
        )
    )
    if room_membership_user_id is None:
        await websocket.close(code=4003, reason="User is not a member of a room")
        return
    await session.commit()

    if not any(u["user_id"] == str(user.id) for u in manager.online(room_id=room.id)):
        manager.broadcast(
            room_id=room.id,
            message={
                "type": "joined",
                "name": user.display_name,
                "user_id": str(user.id),
            },
        )

    queue = manager.connect(
        room_id=room.id, websocket=websocket, user_id=user.id, name=user.display_name
    )

    try:
        queue.put_nowait({"type": "ready", "online": manager.online(room_id=room.id)})
        async with asyncio.TaskGroup() as tg:
            tg.create_task(send_loop(websocket=websocket, queue=queue))
            while True:
                request_text = await websocket.receive_text()
                message = Message(user_id=user.id, room_id=room.id, text=request_text)
                session.add(message)
                await session.commit()
                message_read = MessageRead.model_validate(message)
                message_read.name = user.display_name
                manager.broadcast(
                    room_id=room.id,
                    message={"type": "message", **message_read.model_dump(mode="json")},
                )
    except* WebSocketDisconnect:
        pass
    except* (asyncio.QueueShutDown, TimeoutError) as e:
        reason = type(e.exceptions[0]).__name__
        logger.warning(
            "dropped a slow worker: user %s, room %s, %s",
            str(user.id),
            str(room.id),
            reason,
        )
    finally:
        manager.disconnect(room_id=room.id, websocket=websocket)
        if not any(
            u["user_id"] == str(user.id) for u in manager.online(room_id=room.id)
        ):
            manager.broadcast(
                room_id=room.id,
                message={
                    "type": "left",
                    "name": str(user.display_name),
                    "user_id": str(user.id),
                },
            )
