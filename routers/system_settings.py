import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from auth_security import require_admin
from dashboard_database import system_settings

router = APIRouter(prefix="/settings", tags=["System settings"], dependencies=[Depends(require_admin)])
DEFAULT_SETTINGS = {
    "storeName": "Dashboard Store",
    "supportEmail": "",
    "lowStockThreshold": 5,
}


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    storeName: str | None = Field(default=None, min_length=1, max_length=100)
    supportEmail: str | None = Field(default=None, max_length=254)
    lowStockThreshold: int | None = Field(default=None, ge=0, le=100000)

    @field_validator("storeName", "supportEmail")
    @classmethod
    def trim_values(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @field_validator("supportEmail")
    @classmethod
    def validate_support_email(cls, value: str | None) -> str | None:
        if value and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Enter a valid support email")
        return value


def current_settings() -> dict:
    stored = system_settings.find_one({"_id": "dashboard"}) or {}
    return {**DEFAULT_SETTINGS, **{key: value for key, value in stored.items() if key != "_id"}}


@router.get("")
def get_settings():
    return {"settings": current_settings()}


@router.patch("")
def update_settings(payload: SettingsUpdate):
    updates = payload.model_dump(exclude_unset=True, exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="Provide at least one setting to update")
    if "storeName" in updates and not updates["storeName"]:
        raise HTTPException(status_code=422, detail="Store name cannot be blank")
    system_settings.update_one({"_id": "dashboard"}, {"$set": updates}, upsert=True)
    return {"settings": current_settings()}
