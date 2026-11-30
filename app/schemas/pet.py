import uuid

from pydantic import BaseModel, ConfigDict


class PetRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    # The id documents are attached by (presign-upload's pet_id); patient_id is
    # the readable one for people.
    id: uuid.UUID
    patient_id: str
    name: str
    species: str


class PetCreate(BaseModel):
    name: str
    species: str


class PetUpdate(BaseModel):
    # Both optional — PATCH semantics, only provided fields are changed.
    name: str | None = None
    species: str | None = None
