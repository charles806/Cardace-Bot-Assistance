import time
import unittest

from cryptography.fernet import Fernet

from app.email.credentials import CredentialEncryptionError, TokenCipher
from app.email.oauth import (
    OAuthStateError,
    build_authorization_url,
    build_oauth_state,
    normalize_email,
    token_expired,
    verify_oauth_state,
)


class TokenCipherTests(unittest.TestCase):
    def setUp(self):
        self.cipher = TokenCipher(Fernet.generate_key().decode())

    def test_roundtrip(self):
        tokens = {"access_token": "a", "refresh_token": "r", "expiry": 123.5}
        self.assertEqual(self.cipher.decrypt(self.cipher.encrypt(tokens)), tokens)

    def test_ciphertext_is_not_plaintext(self):
        encrypted = self.cipher.encrypt({"refresh_token": "secret-value"})
        self.assertNotIn("secret-value", encrypted)

    def test_invalid_key_is_rejected(self):
        with self.assertRaises(CredentialEncryptionError):
            TokenCipher("not-a-fernet-key")

    def test_wrong_key_cannot_decrypt(self):
        encrypted = self.cipher.encrypt({"refresh_token": "r"})
        other = TokenCipher(Fernet.generate_key().decode())
        with self.assertRaises(CredentialEncryptionError):
            other.decrypt(encrypted)

    def test_state_key_is_domain_separated(self):
        key = Fernet.generate_key()
        cipher = TokenCipher(key.decode())
        self.assertNotEqual(cipher.state_signing_key, key)


class OAuthStateTests(unittest.TestCase):
    def setUp(self):
        self.key = TokenCipher(Fernet.generate_key().decode()).state_signing_key

    def test_roundtrip_binds_owner_and_email(self):
        state = build_oauth_state(42, "User@Example.com", self.key)
        parsed = verify_oauth_state(state, self.key)
        self.assertEqual(parsed.owner_id, 42)
        self.assertEqual(parsed.email, "user@example.com")

    def test_tampered_state_is_rejected(self):
        state = build_oauth_state(42, "user@example.com", self.key)
        encoded, signature = state.split(".")
        with self.assertRaises(OAuthStateError):
            verify_oauth_state(encoded + "x." + signature, self.key)

    def test_expired_state_is_rejected(self):
        state = build_oauth_state(42, "user@example.com", self.key, ttl_seconds=60)
        with self.assertRaises(OAuthStateError):
            verify_oauth_state(state, self.key, now=int(time.time()) + 61)

    def test_other_key_is_rejected(self):
        state = build_oauth_state(42, "user@example.com", self.key)
        other = TokenCipher(Fernet.generate_key().decode()).state_signing_key
        with self.assertRaises(OAuthStateError):
            verify_oauth_state(state, other)

    def test_state_is_unique(self):
        first = build_oauth_state(42, "user@example.com", self.key)
        second = build_oauth_state(42, "user@example.com", self.key)
        self.assertNotEqual(first, second)

    def test_invalid_email_is_rejected(self):
        with self.assertRaises(ValueError):
            build_oauth_state(42, "not-an-email", self.key)


class OAuthUrlTests(unittest.TestCase):
    def test_authorization_url_requests_offline_readonly_access(self):
        url = build_authorization_url(
            "client-id",
            "https://example.com/gmail/oauth/callback",
            "signed-state",
            login_hint="User@Example.com",
        )
        self.assertIn("access_type=offline", url)
        self.assertIn("prompt=consent", url)
        self.assertIn("gmail.readonly", url)
        self.assertIn("login_hint=user%40example.com", url)

    def test_email_normalization(self):
        self.assertEqual(normalize_email("  A@B.CO "), "a@b.co")
        with self.assertRaises(ValueError):
            normalize_email("bad")

    def test_token_expiry(self):
        self.assertTrue(token_expired({}))
        self.assertTrue(token_expired({"expiry": time.time() - 1}))
        self.assertFalse(token_expired({"expiry": time.time() + 3600}))


if __name__ == "__main__":
    unittest.main()
