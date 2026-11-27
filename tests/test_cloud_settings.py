"""Public configuration migration and validation without credentials/network."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from cloud_settings import CloudSettings, CloudSettingsError, parse_address


class MemoryDatabase:
    def __init__(self):
        self.values = {}

    def setting(self, key, default=None):
        return deepcopy(self.values.get(key, default))

    def set_setting(self, key, value):
        self.values[key] = deepcopy(value)


class CloudSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "unmounted"
        self.db = MemoryDatabase()
        self.env = {"FNOS_HOST": "192.168.1.49", "FNOS_PORT": "5666", "FNOS_SCHEME": "http",
                    "FNOS_ALLOW_HTTP": "1", "FNOS_REMOTE_ROOT": "/vol1/1000/Shared",
                    "FNOS_MAPPING_ID": "a" * 32, "FNOS_BAIDU_UK": "123456",
                    "FNOS_CONFIG_DIR": "/private/cli-auth", "FNOS_BIN": "/private/fnos-cli",
                    "FNOS_PROFILE": "existing", "SECRET_TOKEN": "never-public"}
        self.settings = CloudSettings(self.db, self.root, Path(self.temp.name), env=self.env)

    def test_legacy_env_and_backend_are_read_without_credential_or_filesystem_changes(self):
        self.db.values["download_backend"] = "fnos"
        result = self.settings.config()
        self.assertEqual(result["fnos"], {"address": "http://192.168.1.49:5666",
                         "remote_root": "/vol1/1000/Shared", "mapping_id": "a" * 32, "expected_uk": "123456"})
        self.assertEqual(result["providers"][0]["default_channel"], "fnos")
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("never-public", json.dumps(result))
        self.assertEqual(self.db.values, {"download_backend": "fnos"})
        self.assertFalse(self.root.exists())
        runtime = self.settings.fnos_env()
        for name in ("FNOS_CONFIG_DIR", "FNOS_BIN", "FNOS_PROFILE"):
            self.assertEqual(runtime[name], self.env[name])

    def test_unsupported_channels_are_visible_but_cannot_be_enabled(self):
        providers = self.settings.config()["providers"]
        self.assertEqual([p["id"] for p in providers], ["baidu", "quark", "115"])
        for provider in providers:
            for channel in provider["channels"]:
                if channel["supported"]:
                    self.assertEqual(provider["id"], "baidu")
                else:
                    self.assertTrue(channel["note"])
                    with self.assertRaises(CloudSettingsError):
                        self.settings.set_default(provider["id"], channel["id"])
        self.assertIsNone(providers[1]["default_channel"])
        self.assertEqual(self.db.values, {})
        self.settings.set_default("baidu", "bdpan")
        self.assertEqual(self.db.values["download_backend"], "bdpan")

    def test_new_origin_clears_binding_and_persists_over_environment(self):
        result = self.settings.update_fnos({"address": "https://New-Fnos.example:5667/", "expected_uk": "123456"})
        self.assertEqual(result["address"], "https://new-fnos.example:5667")
        self.assertEqual(result["expected_uk"], "")
        self.assertEqual(self.settings.fnos_env()["FNOS_ALLOW_HTTP"], "0")
        self.settings.set_account_uk(999)
        restarted = CloudSettings(self.db, self.root, Path(self.temp.name), env=self.env)
        self.assertEqual(restarted.config()["fnos"]["expected_uk"], "999")
        self.assertEqual(restarted.fnos_env()["FNOS_HOST"], "new-fnos.example")

    def test_same_origin_keeps_binding_and_manual_account_replacement_is_rejected(self):
        result = self.settings.update_fnos({"address": "http://192.168.1.49:5666/", "expected_uk": "123456"})
        self.assertEqual(result["expected_uk"], "123456")
        for uk in ("999", "", 123456, None, True):
            with self.subTest(uk=uk), self.assertRaises(CloudSettingsError):
                self.settings.update_fnos({"expected_uk": uk})
        self.assertEqual(self.settings.config()["fnos"]["expected_uk"], "123456")

    def test_empty_setup_can_save_address_before_mapping_or_authorization(self):
        settings = CloudSettings(self.db, self.root, Path(self.temp.name), env={})
        self.assertEqual(settings.config()["fnos"]["address"], "")
        settings.update_fnos({"address": "http://192.168.1.50:5666"})
        self.assertEqual(settings.fnos_env()["FNOS_ALLOW_HTTP"], "1")
        self.assertEqual(settings.config()["fnos"]["mapping_id"], "")
        self.assertFalse(self.root.exists())

    def test_fields_cannot_override_executable_credentials_or_profile(self):
        for key in ("command", "auth_dir", "FNOS_BIN", "profile", "password", "access_token", "local_root"):
            with self.subTest(key=key), self.assertRaises(CloudSettingsError):
                self.settings.update_fnos({key: "/bad"})
        self.assertEqual(self.db.values, {})

    def test_prepare_validates_and_clears_binding_without_mutating_persisted_connection(self):
        candidate = self.settings.prepare_fnos({"address": "http://other.invalid:5666"})
        self.assertEqual(candidate["expected_uk"], "")
        self.assertEqual(candidate["address"], "http://other.invalid:5666")
        self.assertEqual(self.db.values, {})
        self.assertEqual(self.settings.config()["fnos"]["expected_uk"], "123456")
        with self.assertRaises(CloudSettingsError):
            self.settings.prepare_fnos({"address": "http://other.invalid:5666/path"})
        self.assertEqual(self.db.values, {})

    def test_address_validation_rejects_credentials_parameters_and_relative_paths(self):
        for value in ("192.168.1.49:5666", "ftp://fnos:5666", "http://user:secret@fnos:5666",
                      "http://fnos:5666/api", "http://fnos:5666?", "http://fnos:5666#",
                      "http://fnos:5666?token=private", "http://fnos:99999", "http://fnos:0",
                      "http://fnos:5666\n", "http://fnos\\other:5666", " http://fnos:5666"):
            with self.subTest(value=value), self.assertRaises(CloudSettingsError):
                parse_address(value)
        canonical, connection = parse_address("http://[fd00::1]:5666")
        self.assertEqual(canonical, "http://[fd00::1]:5666")
        self.assertEqual(connection.host, "fd00::1")

    def test_invalid_directory_or_marker_is_rejected_atomically(self):
        for key, value in (("remote_root", "/"), ("remote_root", "/vol1"), ("remote_root", "/vol0/123"),
                           ("remote_root", "/vol1/a/../b"), ("remote_root", "/vol1//a"),
                           ("mapping_id", "a" * 31), ("mapping_id", "A" * 32), ("mapping_id", None)):
            with self.subTest(key=key, value=value), self.assertRaises(CloudSettingsError):
                self.settings.update_fnos({key: value})
        self.assertEqual(self.db.values, {})

    def test_public_snapshots_cannot_mutate_preferences_or_provider_registry(self):
        snapshot = self.settings.config()
        snapshot["fnos"]["expected_uk"] = "malicious"
        snapshot["providers"][0]["channels"][0]["supported"] = False
        self.assertEqual(self.settings.config()["fnos"]["expected_uk"], "123456")
        self.assertTrue(self.settings.config()["providers"][0]["channels"][0]["supported"])

    def test_binding_requires_configured_origin_and_valid_numeric_account(self):
        settings = CloudSettings(self.db, self.root, Path(self.temp.name), env={})
        with self.assertRaises(CloudSettingsError):
            settings.set_account_uk(123)
        for uk in (None, True, False, 0, "0", "01", "abc", "-1"):
            with self.subTest(uk=uk), self.assertRaises(CloudSettingsError):
                self.settings.set_account_uk(uk)


if __name__ == "__main__":
    unittest.main()
