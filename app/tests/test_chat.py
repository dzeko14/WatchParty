import uuid
from unittest.mock import ANY

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token
from app.models.message import Message
from app.realtime.manager import QUEUE_SIZE, manager
from app.schemas.message import MessageRead
from app.tests.helpers import (
    add_room_with_members,
    add_user,
    close_code,
    join,
    token_for,
    ws_connect,
)


@pytest.mark.parametrize(
    "query",
    [
        "/rooms/AAAAAAA/ws",
        "/rooms/AAAAAAA/ws?token=not-a-jwt",
        f"/rooms/AAAAAAA/ws?token={create_access_token(str(uuid.UUID(int=99)))}",
    ],
    ids=["no token", "wrong token", "valid token for non existing user"],
)
async def test_bad_token_is_closed(
    db_override: None, session: AsyncSession, query: str
) -> None:
    u = await add_user(session=session, n=1, name="Ann")

    await add_room_with_members(session=session, host=u, members=[])

    code = await close_code(query)
    assert code == 4001


async def test_unknown_room_is_closed(
    db_override: None,
    session: AsyncSession,
) -> None:
    u = await add_user(session=session, n=1, name="Ann")

    await add_room_with_members(session=session, host=u, members=[])

    code = await close_code(f"/rooms/ZZZZZZZ/ws?token={token_for(u)}")
    assert code == 4004


async def test_member_of_another_room_is_closed(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")

    await add_room_with_members(session=session, host=ann, members=[])

    bob = await add_user(session=session, n=2, name="Bob")

    await add_room_with_members(session=session, host=bob, members=[], code="BBBBBBB")

    code = await close_code(f"/rooms/AAAAAAA/ws?token={token_for(bob)}")
    assert code == 4003


async def test_member_gets_own_message_back(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")

    await add_room_with_members(session=session, host=ann, members=[])

    async with join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as ws:
        await ws.send_json({"type": "message", "text": "hi"})
        response = await ws.receive_json(timeout=1)
        assert response == {
            "type": "message",
            "user_id": str(ann.id),
            "name": "Ann",
            "text": "hi",
            "created_at": ANY,
            "id": ANY,
        }


async def test_open_socket_holds_no_db_transaction(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")

    await add_room_with_members(session=session, host=ann, members=[])

    async with join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as ws:
        await ws.send_text("hi")
        await ws.receive_json(timeout=1)
        stuck = await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE state = 'idle in transaction'"
            )
        )
    assert stuck == 0


async def test_message_reaches_everyone_in_the_room(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    bob = await add_user(session=session, n=2, name="Bob")

    await add_room_with_members(session=session, host=ann, members=[bob])

    async with (
        join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a,
        join(f"/rooms/AAAAAAA/ws?token={token_for(bob)}") as b,
    ):
        await a.send_json({"type": "message", "text": "hi"})
        b_result = await b.receive_json(timeout=1)
        a_result = await a.receive_json(timeout=0.2)
        assert a_result == {"type": "joined", "name": "Bob", "user_id": str(bob.id)}
        a_result = await a.receive_json(timeout=0.2)
        expect_result = {
            "type": "message",
            "user_id": str(ann.id),
            "name": "Ann",
            "text": "hi",
            "created_at": ANY,
            "id": ANY,
        }
        assert b_result == expect_result
        assert a_result == expect_result


async def test_other_room_hears_nothing(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    cat = await add_user(session=session, n=3, name="Cat")

    await add_room_with_members(session=session, host=ann, members=[])
    await add_room_with_members(session=session, host=cat, members=[], code="BBBBBBB")

    async with (
        join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a,
        join(f"/rooms/BBBBBBB/ws?token={token_for(cat)}") as b,
    ):
        await a.send_text("hi")
        with pytest.raises(TimeoutError):
            await b.receive_json(timeout=0.2)


async def test_a_closed_socket_does_not_break_the_room(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    bob = await add_user(session=session, n=2, name="Bob")
    cat = await add_user(session=session, n=3, name="Cat")

    await add_room_with_members(session=session, host=ann, members=[bob, cat])

    async with join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}"):
        pass

    async with (
        join(f"/rooms/AAAAAAA/ws?token={token_for(bob)}") as b,
        join(f"/rooms/AAAAAAA/ws?token={token_for(cat)}") as c,
    ):
        await b.send_json({"type": "message", "text": "hi"})
        c_result = await c.receive_json(timeout=1)
        assert c_result == {
            "type": "message",
            "user_id": str(bob.id),
            "name": "Bob",
            "text": "hi",
            "id": ANY,
            "created_at": ANY,
        }


async def test_room_is_forgotten_when_the_last_socket_closes(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    room = await add_room_with_members(session=session, host=ann, members=[])

    async with join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}"):
        assert len(manager.rooms[room.id]) == 1

    assert room.id not in manager.rooms


async def test_room_is_forgotten_when_the_handler_fails(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    room = await add_room_with_members(session=session, host=ann, members=[])

    async with join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a:
        assert len(manager.rooms[room.id]) == 1
        await a.send_bytes(b"not text")

    assert room.id not in manager.rooms


async def test_a_client_that_falls_behind_is_dropped(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    bob = await add_user(session=session, n=2, name="Bob")
    room = await add_room_with_members(session=session, host=ann, members=[bob])

    async with join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a:
        for i in range(QUEUE_SIZE + 1):
            manager.broadcast(room.id, {"type": "message", "text": str(i)})

        async with join(f"/rooms/AAAAAAA/ws?token={token_for(bob)}") as b:
            await a.send_text("still here?")
            with pytest.raises(TimeoutError):
                await b.receive_json(timeout=0.2)


async def test_ready_lists_who_is_online(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    bob = await add_user(session=session, n=2, name="Bob")
    await add_room_with_members(session=session, host=ann, members=[bob])

    async with ws_connect(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a:
        ann_response = await a.receive_json(timeout=0.2)
        assert ann_response == {
            "type": "ready",
            "online": [{"user_id": str(ann.id), "name": "Ann"}],
        }

        async with ws_connect(f"/rooms/AAAAAAA/ws?token={token_for(bob)}") as b:
            bob_response = await b.receive_json(timeout=0.2)
            assert bob_response == {
                "type": "ready",
                "online": [
                    {"user_id": str(ann.id), "name": "Ann"},
                    {"user_id": str(bob.id), "name": "Bob"},
                ],
            }


async def test_others_hear_joined_and_left(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    bob = await add_user(session=session, n=2, name="Bob")
    await add_room_with_members(session=session, host=ann, members=[bob])

    async with join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a:
        async with join(f"/rooms/AAAAAAA/ws?token={token_for(bob)}") as b1:
            ann_response = await a.receive_json(timeout=0.2)
            assert ann_response == {
                "type": "joined",
                "name": "Bob",
                "user_id": str(bob.id),
            }
            async with ws_connect(f"/rooms/AAAAAAA/ws?token={token_for(bob)}") as b2:
                bob_response = await b2.receive_json(timeout=0.2)
                assert bob_response == {
                    "type": "ready",
                    "online": [
                        {"user_id": str(ann.id), "name": "Ann"},
                        {"user_id": str(bob.id), "name": "Bob"},
                    ],
                }
                with pytest.raises(TimeoutError):
                    await b1.receive_json(timeout=0.2)
            with pytest.raises(TimeoutError):
                await b1.receive_json(timeout=0.2)
        ann_response = await a.receive_json(timeout=0.2)
        assert ann_response == {"type": "left", "name": "Bob", "user_id": str(bob.id)}


async def test_a_dropped_client_is_announced_once(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    bob = await add_user(session=session, n=2, name="Bob")
    room = await add_room_with_members(session=session, host=ann, members=[bob])

    async with (
        join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a,
        join(f"/rooms/AAAAAAA/ws?token={token_for(bob)}"),
    ):
        ann_response = await a.receive_json(timeout=0.2)
        assert ann_response == {"type": "joined", "name": "Bob", "user_id": str(bob.id)}

        [bob_queue] = [
            c.queue for c in manager.rooms[room.id].values() if c.user_id == bob.id
        ]
        for _ in range(QUEUE_SIZE):
            bob_queue.put_nowait({"text": "some text to fill"})

        manager.broadcast(room.id, {"type": "message", "text": "new"})
        got = [await a.receive_json(timeout=1) for _ in range(2)]
        assert {"type": "message", "text": "new"} in got
        assert {"type": "left", "name": "Bob", "user_id": str(bob.id)} in got
        with pytest.raises(TimeoutError):
            await a.receive_json(timeout=0.2)


async def test_a_message_is_saved_and_sent_with_its_id(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    await add_room_with_members(session=session, host=ann, members=[])

    async with join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a:
        await a.send_json({"type": "message", "text": "hi"})
        got = await a.receive_json(timeout=0.2)

    all_messages = (await session.scalars(select(Message))).all()
    assert len(all_messages) == 1
    message = MessageRead.model_validate(all_messages[0])
    message.name = ann.display_name
    assert {"type": "message", **message.model_dump(mode="json")} == got
