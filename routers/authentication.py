from pydantic import BaseModel, Field, SecretStr, field_validator
from fastapi import APIRouter, Depends, HTTPException

from auth_security import (
    ACCESS_TOKEN_TTL_SECONDS,
    _DUMMY_PASSWORD_HASH,
    create_access_token,
    public_user,
    require_admin,
    validate_email,
    verify_password,
)
from dashboard_database import auth_users

router = APIRouter(prefix="/auth", tags=["Authentication"])


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        try:
            return validate_email(value)
        except ValueError as error:
            raise ValueError("Enter a valid email address") from error


@router.post("/login")
def login(payload: LoginRequest):
    password = payload.password.get_secret_value()
    user = auth_users.find_one({"email": payload.email})
    password_hash = user.get("passwordHash", _DUMMY_PASSWORD_HASH) if user else _DUMMY_PASSWORD_HASH
    password_matches = verify_password(password, password_hash)
    if user is None or not user.get("active", False) or not password_matches:
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")

    return {
        "accessToken": create_access_token(str(user["_id"])),
        "tokenType": "bearer",
        "expiresIn": ACCESS_TOKEN_TTL_SECONDS,
        "user": public_user(user),
    }


@router.get("/me")
def get_current_user(user: dict = Depends(require_admin)):
    return {"user": public_user(user)}
