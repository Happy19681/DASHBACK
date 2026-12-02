"""Password hashing and short-lived HS256 bearer tokens for dashboard access."""

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone

from bson import ObjectId
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from dashboard_database import auth_users

JWT_ISSUER = "dashboard-api"
ACCESS_TOKEN_TTL_SECONDS = 30 * 60
PASSWORD_ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128
EMAIL_PATTERN = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
bearer_scheme = HTTPBearer(auto_error=False)


def _jwt_key() -> bytes:
    secret = os.getenv("JWT_SECRET", "")
    key = secret.encode("utf-8")
    if len(key) < 32:
        raise RuntimeError("JWT_SECRET must contain at least 32 characters")
    return key


def validate_email(email: str) -> str:
    normalized = email.strip().lower()
    if len(normalized) > 254 or not EMAIL_PATTERN.fullmatch(normalized):
        raise ValueError("Enter a valid email address")
    return normalized


def hash_password(password: str) -> str:
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password must be between {MIN_PASSWORD_LENGTH} and {MAX_PASSWORD_LENGTH} characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return "$".join((
        "pbkdf2_sha256",
        str(PASSWORD_ITERATIONS),
        base64.urlsafe_b64encode(salt).decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="),
    ))


_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def verify_password(password: str, password_hash: str) -> bool:
    try:
        algorithm, iteration_text, salt_text, digest_text = password_hash.split("$", 3)
        iterations = int(iteration_text)
        if algorithm != "pbkdf2_sha256" or not 100_000 <= iterations <= 1_200_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text + "=" * (-len(salt_text) % 4))
        expected = base64.urlsafe_b64decode(digest_text + "=" * (-len(digest_text) % 4))
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual, expected)
    except (AttributeError, ValueError, UnicodeEncodeError, binascii.Error):
        return False


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(data: str) -> bytes:
    if not data or not re.fullmatch(r"[A-Za-z0-9_-]+", data):
        raise ValueError("Invalid JWT encoding")
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def create_access_token(user_id: str) -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    claims = {
        "iss": JWT_ISSUER,
        "sub": str(user_id),
        "iat": now,
        "exp": now + ACCESS_TOKEN_TTL_SECONDS,
    }
    encoded_header = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    encoded_claims = _b64url_encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{encoded_header}.{encoded_claims}"
    signature = hmac.new(_jwt_key(), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(signature)}"


def decode_access_token(token: str) -> ObjectId:
    unauthorized = HTTPException(
        status_code=401,
        detail="Your session is invalid or has expired. Sign in again.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        if len(token) > 4096:
            raise ValueError("JWT is too large")
        encoded_header, encoded_claims, encoded_signature = token.split(".")
        header = json.loads(_b64url_decode(encoded_header))
        claims = json.loads(_b64url_decode(encoded_claims))
        if header != {"alg": "HS256", "typ": "JWT"}:
            raise ValueError("Unsupported JWT header")
        signing_input = f"{encoded_header}.{encoded_claims}"
        expected = hmac.new(_jwt_key(), signing_input.encode("ascii"), hashlib.sha256).digest()
        supplied = _b64url_decode(encoded_signature)
        if not hmac.compare_digest(expected, supplied):
            raise ValueError("Invalid JWT signature")

        now = int(time.time())
        issued_at = claims["iat"]
        expires_at = claims["exp"]
        subject = claims["sub"]
        if (
            claims.get("iss") != JWT_ISSUER
            or type(issued_at) is not int
            or type(expires_at) is not int
            or not isinstance(subject, str)
            or not ObjectId.is_valid(subject)
            or issued_at > now + 30
            or expires_at <= now
            or expires_at <= issued_at
            or expires_at - issued_at > ACCESS_TOKEN_TTL_SECONDS
        ):
            raise ValueError("Invalid JWT claims")
        return ObjectId(subject)
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError, binascii.Error):
        raise unauthorized from None


def require_admin(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=401,
            detail="Sign in to access this dashboard.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = decode_access_token(credentials.credentials)
    user = auth_users.find_one({"_id": user_id, "active": True})
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Your session is invalid or has expired. Sign in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Administrator access is required.")
    return user


def public_user(user: dict) -> dict:
    return {
        "id": str(user["_id"]),
        "email": user["email"],
        "role": user["role"],
        "createdAt": user["createdAt"].isoformat(),
    }


def initialize_authentication() -> None:
    """Validate auth settings and create the first admin once, when configured."""
    _jwt_key()
    auth_users.create_index("email", unique=True)

    admin_email = os.getenv("INITIAL_ADMIN_EMAIL", "").strip()
    admin_password = os.getenv("INITIAL_ADMIN_PASSWORD", "")
    if bool(admin_email) != bool(admin_password):
        raise RuntimeError("Set both INITIAL_ADMIN_EMAIL and INITIAL_ADMIN_PASSWORD")

    if admin_email:
        try:
            admin_email = validate_email(admin_email)
            password_hash = hash_password(admin_password)
        except ValueError as error:
            raise RuntimeError(str(error)) from error

        existing = auth_users.find_one({"email": admin_email})
        if existing is None:
            now = datetime.now(timezone.utc)
            auth_users.insert_one({
                "email": admin_email,
                "passwordHash": password_hash,
                "role": "admin",
                "active": True,
                "createdAt": now,
            })
        elif existing.get("role") != "admin":
            raise RuntimeError("INITIAL_ADMIN_EMAIL already belongs to a non-admin account")

    if auth_users.count_documents({"role": "admin", "active": True}) == 0:
        raise RuntimeError(
            "No active administrator exists. Set INITIAL_ADMIN_EMAIL and INITIAL_ADMIN_PASSWORD."
        )
