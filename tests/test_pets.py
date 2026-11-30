"""Pets API (/v1/pets) on in-memory SQLite."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_db_user
from app.db.models.pet import Pet
from app.db.models.user import User
from app.db.session import get_db
from app.main import app


@pytest.fixture
def client():
    engine = create_async_engine(
        "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def db():
        async with sessions() as session:
            yield session

    user = User(id=uuid.uuid4(), cognito_username="o@example.com", cognito_sub="sub", email="o@example.com")

    async def create_tables():
        async with engine.begin() as conn:
            await conn.run_sync(User.__table__.create)
            await conn.run_sync(Pet.__table__.create)
        async with sessions() as session:
            session.add(user)
            await session.commit()

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_db_user] = lambda: user
    with TestClient(app) as test_client:
        test_client.portal.call(create_tables)
        yield test_client
    app.dependency_overrides.clear()


def test_created_pet_returns_the_id_documents_attach_to(client):
    created = client.post("/v1/pets", json={"name": "Mithra", "species": "Dog"})
    assert created.status_code == 201
    body = created.json()
    # A real UUID, usable as presign-upload's pet_id.
    assert uuid.UUID(body["id"])
    assert body["patient_id"].startswith("ARYA-")
    assert body["name"] == "Mithra"

    listed = client.get("/v1/pets").json()
    assert [p["id"] for p in listed] == [body["id"]]


def test_pets_can_be_renamed_and_deleted(client):
    pid = client.post("/v1/pets", json={"name": "Tom", "species": "Dog"}).json()["patient_id"]
    renamed = client.patch(f"/v1/pets/{pid}", json={"name": "Tommy"})
    assert renamed.json()["name"] == "Tommy"
    assert client.delete(f"/v1/pets/{pid}").status_code == 204
    assert client.get("/v1/pets").json() == []
