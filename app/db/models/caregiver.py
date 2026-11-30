import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class PetCaregiver(Base):
    """Someone the owner asked to help care for a pet.

    Invited by email: the invitation waits (status "pending") until a user signed in
    with that email accepts it, which sets caregiver_id. access is "view" (read the
    pet's records) or "contribute" (also add to them).
    """

    __tablename__ = "pet_caregivers"
    __table_args__ = (UniqueConstraint("pet_id", "email", name="uq_pet_caregiver_email"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    pet_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pets.id", ondelete="CASCADE"), index=True, nullable=False
    )
    invited_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # Stored lower-cased; matched against users.email the same way.
    email: Mapped[str] = mapped_column(String(320), index=True, nullable=False)
    access: Mapped[str] = mapped_column(String(20), nullable=False, default="view")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    caregiver_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
