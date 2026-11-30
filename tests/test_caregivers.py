"""Caregivers API (/v1/caregivers) on in-memory SQLite, with two people."""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.auth.dependencies import get_current_db_user
from app.db.models.caregiver import PetCaregiver
from app.db.models.document import Document
from app.db.models.pet import Pet
from app.db.models.user import User
from app.db.session import get_db
from app.main import app


def _user(email: str, first: str) -> User:
    return User(id=uuid.uuid4(), cognito_username=email, cognito_sub=email, email=email, first_name=first)


@pytest.fixture
def people():
    engine = create_async_engine(
        "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def db():
        async with sessions() as session:
            yield session

    owner = _user("owner@example.com", "Asha")
    friend = _user("Friend@Example.com", "Ravi")
    who = {"user": owner}

    async def create_tables():
        async with engine.begin() as conn:
            for model in (User, Pet, PetCaregiver, Document):
                await conn.run_sync(model.__table__.create)
        async with sessions() as session:
            session.add_all([owner, friend])
            await session.commit()

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_db_user] = lambda: who["user"]
    with TestClient(app) as client:
        client.portal.call(create_tables)

        def as_(user):
            who["user"] = user
            return client

        yield as_, owner, friend
    app.dependency_overrides.clear()


def test_invite_accept_and_share(people):
    as_, owner, friend = people
    pet = as_(owner).post("/v1/pets", json={"name": "Mithra", "species": "Dog"}).json()

    sent = as_(owner).post(
        "/v1/caregivers", json={"pet_id": pet["id"], "email": " FRIEND@example.com ", "access": "view"}
    )
    assert sent.status_code == 201
    invite = sent.json()
    assert invite["status"] == "pending" and invite["email"] == "friend@example.com"
    assert (
        as_(owner)
        .post("/v1/caregivers", json={"pet_id": pet["id"], "email": "friend@example.com"})
        .status_code
        == 409
    )

    waiting = as_(friend).get("/v1/caregivers").json()
    assert [i["pet_name"] for i in waiting["invitations"]] == ["Mithra"]
    assert waiting["invitations"][0]["owner_name"] == "Asha"
    assert waiting["shared"] == []

    accepted = as_(friend).post(f"/v1/caregivers/{invite['id']}/accept")
    assert accepted.json()["status"] == "accepted"
    assert as_(friend).get("/v1/caregivers").json()["shared"][0]["pet_patient_id"] == pet["patient_id"]

    mine = as_(owner).get("/v1/caregivers").json()
    assert mine["invited"][0]["caregiver_name"] == "Ravi"
    # Shared pets aren't the friend's own pets.
    assert as_(friend).get("/v1/pets").json() == []


def test_only_the_invitee_can_accept_and_only_contributors_upload(people, monkeypatch):
    # Presigning signs locally; any credentials will do.
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    as_, owner, friend = people
    pet = as_(owner).post("/v1/pets", json={"name": "Tom", "species": "Cat"}).json()
    invite = as_(owner).post("/v1/caregivers", json={"pet_id": pet["id"], "email": "someone@else.com"}).json()
    assert as_(friend).post(f"/v1/caregivers/{invite['id']}/accept").status_code == 404
    assert as_(friend).delete(f"/v1/caregivers/{invite['id']}").status_code == 404

    invite = (
        as_(owner).post("/v1/caregivers", json={"pet_id": pet["id"], "email": "friend@example.com"}).json()
    )
    as_(friend).post(f"/v1/caregivers/{invite['id']}/accept")
    upload = {"filename": "a.pdf", "content_type": "application/pdf", "pet_id": pet["id"]}
    assert as_(friend).post("/v1/documents/presign-upload", json=upload).status_code == 404

    changed = as_(owner).patch(f"/v1/caregivers/{invite['id']}", json={"access": "contribute"})
    assert changed.json()["access"] == "contribute"
    assert as_(friend).post("/v1/documents/presign-upload", json=upload).status_code == 200


def test_owner_removes_and_invitee_declines(people):
    as_, owner, friend = people
    pet = as_(owner).post("/v1/pets", json={"name": "Duchess", "species": "Cat"}).json()
    invite = (
        as_(owner).post("/v1/caregivers", json={"pet_id": pet["id"], "email": "friend@example.com"}).json()
    )
    assert as_(friend).delete(f"/v1/caregivers/{invite['id']}").status_code == 204
    assert as_(owner).get("/v1/caregivers").json()["invited"] == []

    invite = (
        as_(owner).post("/v1/caregivers", json={"pet_id": pet["id"], "email": "friend@example.com"}).json()
    )
    assert as_(owner).delete(f"/v1/caregivers/{invite['id']}").status_code == 204
    assert as_(friend).get("/v1/caregivers").json()["invitations"] == []


def test_bad_email_and_inviting_yourself_are_refused(people):
    as_, owner, _ = people
    pet = as_(owner).post("/v1/pets", json={"name": "Bruno", "species": "Dog"}).json()
    assert as_(owner).post("/v1/caregivers", json={"pet_id": pet["id"], "email": "nope"}).status_code == 422
    assert (
        as_(owner)
        .post("/v1/caregivers", json={"pet_id": pet["id"], "email": "Owner@example.com"})
        .status_code
        == 400
    )
