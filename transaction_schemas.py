from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


TransactionStatus = Literal["Success", "Pending", "Refunded"]


class TransactionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customerId: str = Field(min_length=24, max_length=24)
    productId: str = Field(min_length=24, max_length=24)
    status: TransactionStatus = "Success"
    quantity: int = Field(ge=1, le=100000)
    date: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @field_validator("customerId", "productId")
    @classmethod
    def validate_reference_id(cls, value: str) -> str:
        value = value.strip()
        if len(value) != 24:
            raise ValueError("Choose an existing record")
        return value


class TransactionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customerId: str | None = Field(default=None, min_length=24, max_length=24)
    productId: str | None = Field(default=None, min_length=24, max_length=24)
    status: TransactionStatus | None = None
    quantity: int | None = Field(default=None, ge=1, le=100000)
    date: datetime | None = None

    @field_validator("customerId", "productId")
    @classmethod
    def validate_reference_id(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if len(value) != 24:
            raise ValueError("Choose an existing record")
        return value


class BulkDeleteRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=100)


