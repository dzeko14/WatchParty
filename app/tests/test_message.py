from unittest.mock import ANY

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.tests.helpers import add_message, add_room_with_members, add_user, headers_for


async def test_history_comes_newest_first_page_by_page(
    client: AsyncClient,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    bob = await add_user(session=session, n=2, name="Bob")
    cat = await add_user(session=session, n=3, name="Cat")

    room_1 = await add_room_with_members(session=session, host=ann, members=[bob])
    room_2 = await add_room_with_members(
        session=session, host=cat, code="BBBBBBB", members=[]
    )
    room_1_messages = [
        await add_message(
            session=session,
            room=room_1,
            user=ann if i % 2 == 0 else bob,
            text="some text",
            minute=i,
        )
        for i in range(5)
    ]

    await add_message(
        session=session, room=room_2, user=cat, text="some text", minute=10
    )

    r1 = await client.get(
        f"/rooms/{room_1.code}/messages", headers=headers_for(bob), params={"limit": 2}
    )
    assert r1.status_code == 200
    assert r1.json() == [
        {
            "id": str(room_1_messages[4].id),
            "user_id": str(room_1_messages[4].user_id),
            "name": "Ann",
            "text": room_1_messages[4].text,
            "created_at": "2026-01-01T00:04:00Z",
        },
        {
            "id": str(room_1_messages[3].id),
            "user_id": str(room_1_messages[3].user_id),
            "name": "Bob",
            "text": room_1_messages[3].text,
            "created_at": ANY,
        },
    ]
    r2 = await client.get(
        f"/rooms/{room_1.code}/messages",
        headers=headers_for(bob),
        params={"limit": 2, "before": str(room_1_messages[3].id)},
    )
    assert r2.status_code == 200
    assert r2.json() == [
        {
            "id": str(room_1_messages[2].id),
            "user_id": str(room_1_messages[2].user_id),
            "name": "Ann",
            "text": room_1_messages[2].text,
            "created_at": ANY,
        },
        {
            "id": str(room_1_messages[1].id),
            "user_id": str(room_1_messages[1].user_id),
            "name": "Bob",
            "text": room_1_messages[1].text,
            "created_at": ANY,
        },
    ]
    r3 = await client.get(
        f"/rooms/{room_1.code}/messages",
        headers=headers_for(bob),
        params={"limit": 2, "before": str(room_1_messages[1].id)},
    )
    assert r3.status_code == 200
    assert r3.json() == [
        {
            "id": str(room_1_messages[0].id),
            "user_id": str(room_1_messages[0].user_id),
            "name": "Ann",
            "text": room_1_messages[0].text,
            "created_at": ANY,
        },
    ]


async def test_pages_skip_nothing_when_times_are_equal(
    client: AsyncClient,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")

    room_1 = await add_room_with_members(session=session, host=ann, members=[])

    room_1_messages = [
        await add_message(
            session=session, room=room_1, user=ann, text="some text", minute=0
        )
        for _ in range(5)
    ]

    seen: list[str] = []
    params: dict[str, str | int] = {"limit": 2}
    for _ in range(10):
        r = await client.get(
            f"/rooms/{room_1.code}/messages", headers=headers_for(ann), params=params
        )
        assert r.status_code == 200
        page = r.json()
        seen += [m["id"] for m in page]
        if len(page) < 2:
            break
        params["before"] = page[-1]["id"]

    assert sorted(seen) == sorted(str(m.id) for m in room_1_messages)


async def test_history_is_for_members_only(
    client: AsyncClient,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    cat = await add_user(session=session, n=3, name="Cat")

    room_1 = await add_room_with_members(session=session, host=ann, members=[])
    await add_message(session=session, room=room_1, user=ann, text="secret", minute=0)

    r = await client.get(f"/rooms/{room_1.code}/messages", headers=headers_for(cat))
    assert r.status_code == 403
    assert "secret" not in r.text

    r = await client.get("/rooms/ZZZZZZZ/messages", headers=headers_for(ann))
    assert r.status_code == 404
    assert "secret" not in r.json()

    r = await client.get(f"/rooms/{room_1.code}/messages")
    assert r.status_code == 401
    assert "secret" not in r.json()


async def test_limit_out_of_range_is_422(
    client: AsyncClient,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    room_1 = await add_room_with_members(session=session, host=ann, members=[])
    await add_message(session=session, room=room_1, user=ann, text="secret", minute=0)

    r = await client.get(
        f"/rooms/{room_1.code}/messages", headers=headers_for(ann), params={"limit": 0}
    )
    assert r.status_code == 422

    r = await client.get(
        f"/rooms/{room_1.code}/messages",
        headers=headers_for(ann),
        params={"limit": 101},
    )
    assert r.status_code == 422


async def test_default_page_is_50(
    client: AsyncClient,
    session: AsyncSession,
) -> None:
    ann = await add_user(session=session, n=1, name="Ann")
    room_1 = await add_room_with_members(session=session, host=ann, members=[])

    for _ in range(51):
        await add_message(
            session=session, room=room_1, user=ann, text="secret", minute=0
        )

    r = await client.get(f"/rooms/{room_1.code}/messages", headers=headers_for(ann))
    assert r.status_code == 200
    assert len(r.json()) == 50
