import json
from unittest.mock import ANY

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.message import Message
from app.realtime.protocol import MAX_MESSAGE_CHAR_LIMIT
from app.tests.helpers import add_room_with_members, add_user, join, token_for


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("hello", "json_invalid"),
        (json.dumps({"type": "dance"}), "union_tag_invalid"),
        (json.dumps({"text": "hi"}), "union_tag_not_found"),
        (json.dumps({"type": "message"}), "missing"),
        (json.dumps({"type": "message", "text": ""}), "string_too_short"),
        (
            json.dumps({"type": "message", "text": "9" * (MAX_MESSAGE_CHAR_LIMIT + 1)}),
            "string_too_long",
        ),
        (b'{"type": "message", "text": "hi"}', "json_invalid"),
    ],
    ids=[
        "not json",
        "unknown type",
        "no type",
        "no text",
        "empty",
        "too long",
        "binary",
    ],
)
async def test_a_bad_message_is_rejected(
    db_override: None, session: AsyncSession, message: str | bytes, code: str
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    bob = await add_user(session=session, n=2, name="Bob")

    await add_room_with_members(session=session, host=ann, members=[bob])

    async with (
        join(f"/rooms/AAAAAAA/ws?token={token_for(bob)}") as b,
        join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a,
    ):
        ann_joined = await b.receive_json(timeout=1)
        assert ann_joined == {
            "type": "joined",
            "name": "Ann",
            "user_id": str(ann.id),
        }

        if isinstance(message, str):
            await a.send_text(message)
        elif isinstance(message, bytes):
            await a.send_bytes(message)

        ann_received = await a.receive_json(timeout=1)
        assert ann_received["type"] == "error"
        assert ann_received["text"] == code

        await a.send_json({"type": "message", "text": "still here"})
        b_response = await b.receive_json(timeout=1)
        assert b_response == {
            "type": "message",
            "id": ANY,
            "user_id": str(ann.id),
            "name": ann.display_name,
            "text": "still here",
            "created_at": ANY,
        }

        row_amount = await session.scalar(select(func.count()).select_from(Message))
        assert row_amount == 1


async def test_the_longest_text_is_saved(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    await add_room_with_members(session=session, host=ann, members=[])

    async with join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a:
        await a.send_json({"type": "message", "text": "9" * MAX_MESSAGE_CHAR_LIMIT})
        a_response = await a.receive_json(timeout=1)

        assert a_response == {
            "type": "message",
            "id": ANY,
            "user_id": str(ann.id),
            "name": ann.display_name,
            "text": ("9" * MAX_MESSAGE_CHAR_LIMIT),
            "created_at": ANY,
        }

    row_amount = await session.scalar(select(func.count()).select_from(Message))
    assert row_amount == 1


async def test_others_see_who_is_typing(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    bob = await add_user(session=session, n=2, name="Bob")

    await add_room_with_members(session=session, host=ann, members=[bob])

    async with (
        join(f"/rooms/AAAAAAA/ws?token={token_for(bob)}") as b,
        join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a,
    ):
        ann_joined = await b.receive_json(timeout=1)
        assert ann_joined == {
            "type": "joined",
            "name": "Ann",
            "user_id": str(ann.id),
        }

        await a.send_json({"type": "typing"})
        bob_response = await b.receive_json(timeout=1)
        assert bob_response == {
            "type": "typing",
            "user_id": str(ann.id),
            "name": "Ann",
        }

    row_amount = await session.scalar(select(func.count()).select_from(Message))
    assert row_amount == 0


async def test_typing_is_not_sent_to_the_same_person(
    db_override: None,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    await add_room_with_members(session=session, host=ann, members=[])

    async with (
        join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a1,
        join(f"/rooms/AAAAAAA/ws?token={token_for(ann)}") as a2,
    ):
        await a1.send_json({"type": "typing"})
        await a1.send_json({"type": "message", "text": "hi"})

        a1_response = await a1.receive_json(timeout=1)
        a2_response = await a2.receive_json(timeout=1)
        assert a1_response == {
            "type": "message",
            "id": ANY,
            "user_id": str(ann.id),
            "name": ann.display_name,
            "text": "hi",
            "created_at": ANY,
        }
        assert a2_response == {
            "type": "message",
            "id": ANY,
            "user_id": str(ann.id),
            "name": ann.display_name,
            "text": "hi",
            "created_at": ANY,
        }
