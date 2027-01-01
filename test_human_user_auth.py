import os
import unittest
from uuid import uuid4

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault(
    "USER_JWT_SECRET",
    "unit-test-secret-that-is-long-enough-for-hmac-signing",
)

from backend.models import AppUser
from backend.security.user_auth import (
    hash_password,
    verify_password,
    issue_user_token,
    authenticate_user_token,
)


class FakeDB:
    def __init__(self, user):
        self.user = user

    def get(self, model, key):
        if model is AppUser:
            return self.user if self.user.id == key else None
        return type("Org", (), {"is_active": True})()


class HumanAuthTests(unittest.TestCase):
    def setUp(self):
        self.user = AppUser(
            id=uuid4(),
            organization_id=uuid4(),
            email="person@example.test",
            password_hash=hash_password("Long-password-for-tests-123!"),
            role="user",
            is_active=True,
        )
        self.db = FakeDB(self.user)

    def test_password_hash_and_verify(self):
        self.assertTrue(verify_password("Long-password-for-tests-123!", self.user.password_hash))
        self.assertFalse(verify_password("wrong-password", self.user.password_hash))

    def test_signed_token_round_trip(self):
        token = issue_user_token(self.user)
        identity = authenticate_user_token(token, self.db)
        self.assertEqual(identity.user_id, self.user.id)
        self.assertEqual(identity.organization_id, self.user.organization_id)
        self.assertEqual(identity.role, "user")

    def test_tampered_token_rejected(self):
        token = issue_user_token(self.user)
        tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
        with self.assertRaises(ValueError):
            authenticate_user_token(tampered, self.db)


if __name__ == "__main__":
    unittest.main()
