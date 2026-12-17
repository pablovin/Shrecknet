"""`GET /users/`: every signed-in role may read the list, Game Masters too, who choose a player from it."""
from types import SimpleNamespace

import pytest

from app.api.deps import get_current_user
from app.main import app
from app.models import User
from app.models.user import UserRole


@pytest.mark.asyncio
@pytest.mark.parametrize("role", list(UserRole))
async def test_every_role_may_list_the_users(client, session_maker, role):
    assert (await client.get("/users/")).status_code == 401
    async with session_maker() as db:
        db.add(User(id=1, username="one", full_name="One", email="one@example.com", hashed_password="secret"))
        await db.commit()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, role=role)
    try:
        result = await client.get("/users/")
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert result.status_code == 200, result.text
    assert [user["username"] for user in result.json()] == ["one"]


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [UserRole.GM, UserRole.PLAYER])
async def test_the_pending_list_stays_with_administrators(client, role):
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=1, role=role)
    try:
        assert (await client.get("/users/pending")).status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user, None)
