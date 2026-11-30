"""Caregivers: people an owner invites to help care for a pet.

There's no email service: an invitation is matched to whoever signs in with the
invited email, and shows up for them in GET /v1/caregivers to accept.
"""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import CurrentDbUser
from app.db.models.caregiver import PetCaregiver
from app.db.models.pet import Pet
from app.db.models.user import User
from app.db.session import get_db
from app.schemas.caregiver import CaregiverCreate, CaregiverRead, CaregiversOverview, CaregiverUpdate

router = APIRouter(prefix="/caregivers", tags=["caregivers"])


def _name(user: User | None) -> str | None:
    if user is None:
        return None
    full = " ".join(p for p in (user.first_name, user.last_name) if p)
    return full or user.email


def _email(user: User) -> str | None:
    return user.email.strip().lower() if user.email else None


async def _read(db: AsyncSession, row: PetCaregiver) -> CaregiverRead:
    pet = await db.get(Pet, row.pet_id)
    owner = await db.get(User, pet.owner_id)
    caregiver = await db.get(User, row.caregiver_id) if row.caregiver_id else None
    return CaregiverRead(
        id=row.id,
        pet_id=pet.id,
        pet_patient_id=pet.patient_id,
        pet_name=pet.name,
        pet_species=pet.species,
        email=row.email,
        access=row.access,
        status=row.status,
        caregiver_name=_name(caregiver),
        owner_name=_name(owner),
    )


async def _row(db: AsyncSession, caregiver_id: uuid.UUID) -> tuple[PetCaregiver, Pet]:
    row = await db.get(PetCaregiver, caregiver_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Caregiver not found")
    return row, await db.get(Pet, row.pet_id)


@router.get("", response_model=CaregiversOverview)
async def overview(current_user: CurrentDbUser, db: AsyncSession = Depends(get_db)) -> CaregiversOverview:
    invited = await db.execute(
        select(PetCaregiver)
        .join(Pet, Pet.id == PetCaregiver.pet_id)
        .where(Pet.owner_id == current_user.id)
        .order_by(PetCaregiver.created_at)
    )
    mine = [
        PetCaregiver.caregiver_id == current_user.id,
    ]
    email = _email(current_user)
    if email:
        mine.append((PetCaregiver.email == email) & (PetCaregiver.status == "pending"))
    for_me = await db.execute(select(PetCaregiver).where(or_(*mine)).order_by(PetCaregiver.created_at))
    received = [r for r in for_me.scalars().all() if r.invited_by != current_user.id]
    return CaregiversOverview(
        invited=[await _read(db, r) for r in invited.scalars().all()],
        invitations=[await _read(db, r) for r in received if r.status == "pending"],
        shared=[await _read(db, r) for r in received if r.status == "accepted"],
    )


@router.post("", response_model=CaregiverRead, status_code=status.HTTP_201_CREATED)
async def invite(
    payload: CaregiverCreate, current_user: CurrentDbUser, db: AsyncSession = Depends(get_db)
) -> CaregiverRead:
    pet = await db.get(Pet, payload.pet_id)
    if pet is None or pet.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Pet not found")
    if payload.email == _email(current_user):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You already care for this pet")
    existing = await db.execute(
        select(PetCaregiver).where(
            PetCaregiver.pet_id == pet.id, func.lower(PetCaregiver.email) == payload.email
        )
    )
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Already invited")
    row = PetCaregiver(
        pet_id=pet.id,
        invited_by=current_user.id,
        email=payload.email,
        access=payload.access,
        status="pending",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return await _read(db, row)


@router.patch("/{caregiver_id}", response_model=CaregiverRead)
async def change_access(
    caregiver_id: uuid.UUID,
    payload: CaregiverUpdate,
    current_user: CurrentDbUser,
    db: AsyncSession = Depends(get_db),
) -> CaregiverRead:
    row, pet = await _row(db, caregiver_id)
    if pet.owner_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Caregiver not found")
    row.access = payload.access
    await db.commit()
    return await _read(db, row)


@router.post("/{caregiver_id}/accept", response_model=CaregiverRead)
async def accept(
    caregiver_id: uuid.UUID, current_user: CurrentDbUser, db: AsyncSession = Depends(get_db)
) -> CaregiverRead:
    row, _ = await _row(db, caregiver_id)
    if row.status != "pending" or row.email != _email(current_user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
    row.status = "accepted"
    row.caregiver_id = current_user.id
    row.accepted_at = datetime.now(UTC)
    await db.commit()
    return await _read(db, row)


@router.delete("/{caregiver_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove(
    caregiver_id: uuid.UUID, current_user: CurrentDbUser, db: AsyncSession = Depends(get_db)
) -> Response:
    """The owner cancels an invitation or removes a caregiver; the invitee declines
    or stops caring for the pet."""
    row, pet = await _row(db, caregiver_id)
    is_invitee = row.caregiver_id == current_user.id or (
        row.status == "pending" and row.email == _email(current_user)
    )
    if pet.owner_id != current_user.id and not is_invitee:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Caregiver not found")
    await db.delete(row)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def can_contribute(db: AsyncSession, pet: Pet, user: User) -> bool:
    """The owner, or a caregiver who accepted with "contribute" access."""
    if pet.owner_id == user.id:
        return True
    row = await db.execute(
        select(PetCaregiver).where(
            PetCaregiver.pet_id == pet.id,
            PetCaregiver.caregiver_id == user.id,
            PetCaregiver.status == "accepted",
            PetCaregiver.access == "contribute",
        )
    )
    return row.scalar_one_or_none() is not None
