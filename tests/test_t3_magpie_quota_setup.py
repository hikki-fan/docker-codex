"""Startup registration without touching live T3 settings."""

from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


SETUP = Path(__file__).resolve().parents[1] / "docker/t3-magpie-quota-setup.py"
SPEC = spec_from_file_location("quota_setup", SETUP)
quota_setup = module_from_spec(SPEC)
SPEC.loader.exec_module(quota_setup)


class QuotaSetupTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.settings = self.home / "userdata/settings.json"
        self.settings.parent.mkdir()
        self.adapter = self.enterContext(patch.object(quota_setup, "start_adapter"))

    def test_first_install_and_restart_preserve_existing_settings(self):
        existing = {"providerInstances": {"grok": {"enabled": True}},
                    "usageLimitSources": {"existing": {"enabled": False}}}
        self.settings.write_text(json.dumps(existing))
        quota_setup.setup(self.home)
        original = self.settings.read_bytes()
        settings = json.loads(original)
        source = settings["usageLimitSources"][quota_setup.SOURCE_ID]
        key = self.settings.parent / quota_setup.SOURCE_ID / "key"
        self.assertEqual(settings["providerInstances"], existing["providerInstances"])
        self.assertEqual(settings["usageLimitSources"]["existing"], {"enabled": False})
        self.assertEqual(source["managementKey"], key.read_text().strip())
        self.assertEqual(source["url"], quota_setup.SOURCE_URL)
        for path in (key, self.settings):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        # T3 migrates the inline key to its secret store after loading settings.
        source["managementKey"] = "redacted-placeholder"
        source["enabled"] = False
        self.settings.write_text(json.dumps(settings))
        saved = self.settings.read_bytes()
        quota_setup.setup(self.home)
        self.assertEqual(self.settings.read_bytes(), saved)
        self.assertEqual(self.adapter.call_count, 2)

    def test_failed_start_does_not_register_source(self):
        self.settings.write_text("{}")
        self.adapter.side_effect = OSError("port unavailable")
        with self.assertRaises(OSError):
            quota_setup.setup(self.home)
        self.assertEqual(self.settings.read_text(), "{}")

    def test_existing_source_id_is_not_repointed(self):
        original = json.dumps({"usageLimitSources": {quota_setup.SOURCE_ID: {
            "kind": "cliproxy", "url": "https://other.example"}}})
        self.settings.write_text(original)
        with self.assertRaises(ValueError):
            quota_setup.setup(self.home)
        self.adapter.assert_not_called()
        self.assertEqual(self.settings.read_text(), original)
