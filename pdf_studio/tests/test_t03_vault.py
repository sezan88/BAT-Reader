import glob
import os
import sys
import tempfile
import unittest

import keyring
import keyring.backend

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.security import SecretVault, VaultCorruptError, VaultUnavailableError


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self):
        self.store = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        self.store.pop((service, username), None)


class FailingKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def get_password(self, service, username):
        raise RuntimeError("keyring unavailable")

    def set_password(self, service, username, password):
        raise RuntimeError("keyring unavailable")

    def delete_password(self, service, username):
        raise RuntimeError("keyring unavailable")


class TestT03SecretVault(unittest.TestCase):
    def setUp(self):
        self._orig_kr = keyring.get_keyring()

    def tearDown(self):
        keyring.set_keyring(self._orig_kr)

    def test_working_keyring_and_no_plaintext(self):
        keyring.set_keyring(MemoryKeyring())
        with tempfile.TemporaryDirectory() as td:
            v = SecretVault(vault_dir=td)
            self.assertTrue(v.available)
            v.set_secret("api_key", "super_secret_123")
            self.assertEqual(v.get_secret("api_key"), "super_secret_123")
            raw = open(os.path.join(td, "secrets.enc"), "rb").read()
            self.assertNotIn(b"super_secret_123", raw)

    def test_failing_keyring_unavailable(self):
        keyring.set_keyring(FailingKeyring())
        with tempfile.TemporaryDirectory() as td:
            v = SecretVault(vault_dir=td)
            self.assertFalse(v.available)
            self.assertEqual(v.get_secret("api_key", "def"), "def")
            with self.assertRaises(VaultUnavailableError):
                v.set_secret("api_key", "val")
            with self.assertRaises(VaultUnavailableError):
                SecretVault.save_oauth_token("{}")
            self.assertEqual(SecretVault.load_oauth_token(), "")

    def test_corrupt_vault_quarantined_and_refuses_overwrite(self):
        keyring.set_keyring(MemoryKeyring())
        with tempfile.TemporaryDirectory() as td:
            v = SecretVault(vault_dir=td)
            v.set_secret("k", "v")
            with open(os.path.join(td, "secrets.enc"), "wb") as f:
                f.write(b"not-valid-fernet")
            with self.assertRaises(VaultCorruptError):
                v.set_secret("k2", "v2")
            corrupts = glob.glob(os.path.join(td, "secrets.enc.corrupt-*"))
            self.assertEqual(len(corrupts), 1)


if __name__ == "__main__":
    unittest.main()
