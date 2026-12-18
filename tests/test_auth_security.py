import os
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from bson import ObjectId
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

import auth_security
from dashboard_app import app
from routers import authentication, dashboard_overview, dashboard_pages, messages, recent_transactions, system_settings


class MemoryUsers:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.indexes = []

    def create_index(self, key, unique=False):
        self.indexes.append((key, unique))

    def find_one(self, query):
        return next((row.copy() for row in self.rows if all(row.get(key) == value for key, value in query.items())), None)

    def insert_one(self, document):
        row = {"_id": ObjectId(), **document}
        self.rows.append(row)
        return SimpleNamespace(inserted_id=row["_id"])

    def count_documents(self, query):
        return sum(all(row.get(key) == value for key, value in query.items()) for row in self.rows)


class AuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {"JWT_SECRET": "test-signing-secret-with-at-least-32-characters"})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_password_hash_is_not_plain_text_and_verifies(self):
        password = "correct horse battery staple"
        password_hash = auth_security.hash_password(password)
        self.assertNotIn(password, password_hash)
        self.assertTrue(auth_security.verify_password(password, password_hash))
        self.assertFalse(auth_security.verify_password("wrong password", password_hash))

    def test_short_or_malformed_password_hash_is_rejected(self):
        with self.assertRaises(ValueError):
            auth_security.hash_password("short")
        self.assertFalse(auth_security.verify_password("anything", "invalid$hash"))

    def test_signed_token_round_trip_and_tampering(self):
        user_id = ObjectId()
        token = auth_security.create_access_token(str(user_id))
        self.assertEqual(auth_security.decode_access_token(token), user_id)

        tampered = f"{token[:-1]}{'A' if token[-1] != 'A' else 'B'}"
        with self.assertRaises(HTTPException) as error:
            auth_security.decode_access_token(tampered)
        self.assertEqual(error.exception.status_code, 401)

    def test_expired_token_is_rejected(self):
        with patch("auth_security.time.time", return_value=1):
            token = auth_security.create_access_token(str(ObjectId()))
        with self.assertRaises(HTTPException) as error:
            auth_security.decode_access_token(token)
        self.assertEqual(error.exception.status_code, 401)

    def test_missing_token_and_non_admin_are_rejected(self):
        with self.assertRaises(HTTPException) as missing:
            auth_security.require_admin(None)
        self.assertEqual(missing.exception.status_code, 401)

        user_id = ObjectId()
        token = auth_security.create_access_token(str(user_id))
        with patch.object(auth_security, "auth_users", MemoryUsers([{
            "_id": user_id, "email": "viewer@example.com", "role": "viewer", "active": True,
        }])):
            credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
            with self.assertRaises(HTTPException) as forbidden:
                auth_security.require_admin(credentials)
        self.assertEqual(forbidden.exception.status_code, 403)

    def test_admin_token_is_rechecked_against_active_user_record(self):
        user_id = ObjectId()
        token = auth_security.create_access_token(str(user_id))
        user = {"_id": user_id, "email": "admin@example.com", "role": "admin", "active": True}
        with patch.object(auth_security, "auth_users", MemoryUsers([user])):
            credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
            self.assertEqual(auth_security.require_admin(credentials)["email"], user["email"])

        with patch.object(auth_security, "auth_users", MemoryUsers([])):
            credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
            with self.assertRaises(HTTPException) as revoked:
                auth_security.require_admin(credentials)
        self.assertEqual(revoked.exception.status_code, 401)

    def test_first_admin_is_seeded_once_without_overwriting_existing_password(self):
        fake_users = MemoryUsers()
        with patch.dict(os.environ, {
            "INITIAL_ADMIN_EMAIL": "Admin@Example.com",
            "INITIAL_ADMIN_PASSWORD": "first-strong-password",
        }), patch.object(auth_security, "auth_users", fake_users):
            auth_security.initialize_authentication()
            first_hash = fake_users.rows[0]["passwordHash"]
            auth_security.initialize_authentication()

        self.assertEqual(len(fake_users.rows), 1)
        self.assertEqual(fake_users.rows[0]["email"], "admin@example.com")
        self.assertTrue(auth_security.verify_password("first-strong-password", first_hash))
        self.assertEqual(fake_users.indexes, [("email", True), ("email", True)])

    def test_business_routers_all_require_admin_jwt(self):
        for router in (
            dashboard_pages.router,
            recent_transactions.router,
            dashboard_overview.router,
            messages.router,
            system_settings.router,
        ):
            with self.subTest(router=router.prefix):
                self.assertTrue(any(
                    dependency.dependency is auth_security.require_admin
                    for dependency in router.dependencies
                ))

    def test_swagger_marks_business_routes_protected_and_login_public(self):
        schema = app.openapi()
        schemes = schema["components"]["securitySchemes"]
        self.assertIn("HTTPBearer", schemes)
        for path, method in (
            ("/api/transactions", "get"),
            ("/api/dashboard/metrics", "get"),
            ("/api/resources/{resource}", "post"),
            ("/api/messages/conversations", "get"),
            ("/api/messages/{customer_id}", "post"),
            ("/api/settings", "get"),
            ("/api/settings", "patch"),
        ):
            with self.subTest(path=path, method=method):
                self.assertEqual(schema["paths"][path][method]["security"], [{"HTTPBearer": []}])
        self.assertNotIn("security", schema["paths"]["/api/auth/login"]["post"])

    def test_login_returns_short_lived_bearer_token(self):
        user_id = ObjectId()
        user = {
            "_id": user_id,
            "email": "admin@example.com",
            "passwordHash": auth_security.hash_password("admin-password-strong"),
            "role": "admin",
            "active": True,
            "createdAt": datetime.now(timezone.utc),
        }
        with patch.object(authentication, "auth_users", MemoryUsers([user])):
            result = authentication.login(authentication.LoginRequest(
                email="ADMIN@example.com",
                password="admin-password-strong",
            ))

        self.assertEqual(result["tokenType"], "bearer")
        self.assertEqual(result["expiresIn"], auth_security.ACCESS_TOKEN_TTL_SECONDS)
        self.assertEqual(auth_security.decode_access_token(result["accessToken"]), user_id)


if __name__ == "__main__":
    unittest.main()
