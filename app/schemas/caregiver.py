import re
import uuid
from typing import Literal

from pydantic import BaseModel, field_validator

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

Access = Literal["view", "contribute"]


class CaregiverCreate(BaseModel):
    pet_id: uuid.UUID
    email: str
    access: Access = "view"

    @field_validator("email")
    @classmethod
    def _normal_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not _EMAIL_RE.match(value) or len(value) > 320:
            raise ValueError("Enter a valid email address")
        return value


class CaregiverUpdate(BaseModel):
    access: Access


class CaregiverRead(BaseModel):
    id: uuid.UUID
    pet_id: uuid.UUID
    pet_patient_id: str
    pet_name: str
    pet_species: str
    email: str
    access: Access
    status: Literal["pending", "accepted"]
    # The caregiver's name once they've accepted; the owner's name for invitations
    # and pets shared with the current user.
    caregiver_name: str | None = None
    owner_name: str | None = None


class CaregiversOverview(BaseModel):
    # Everyone the current user has asked to help with their pets.
    invited: list[CaregiverRead]
    # Invitations waiting for the current user to accept.
    invitations: list[CaregiverRead]
    # Pets other people share with the current user.
    shared: list[CaregiverRead]
