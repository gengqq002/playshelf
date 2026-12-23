"""PS5Upload parse-split can give PS5 finalized add-ons a base-game type."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import server
from component_installer import package_role


class Ps5DlcHeaderTests(unittest.TestCase):
    size = 42
    head = {
        "title_id": "PPSA12345", "content_id": "UP0000-PPSA12345_00-EXAMPLE000000001",
        "category": "ac", "package_type": "PS5GD", "app_ver": "01.000.000",
        "fingerprint": "a" * 64, "platform": "ps5", "kind": {"kind": "ps5_finalized", "format_version": 3},
        "content_type": 0x21, "content_flags": 0x02020000,
    }

    def parse(self, **changes):
        return server.StoreApp._parsed_package({"total_size": self.size, "head": {**self.head, **changes}}, self.size)

    def test_both_addons_get_independent_preflight_install_and_receipt_identities(self):
        engine = server.EngineClient()
        engine.request = Mock()
        for suffix in ("1", "2"):
            cid = self.head["content_id"][:-1] + suffix
            package = self.parse(content_id=cid)
            self.assertEqual(package_role(package), "dlc")
            engine.preflight("console", package, self.size)
            query = parse_qs(urlsplit(engine.request.call_args.args[0]).query)
            self.assertEqual((query["package_type"], query["content_id"]), (["PS5AC"], [cid]))
            engine.install("console", "local.pkg", package)
            body = engine.request.call_args.args[1]
            self.assertEqual((body["category"], body["content_id"]), ("ac", cid))
            job = {"engine_job": suffix, "install_attempted": True, "file": {"size": self.size}}
            receipt = {"job": suffix, "ps5_addr": "console", "title_id": package["title_id"], "content_id": cid,
                       "package_type": "PS5AC", "route": "stream", "phase": "done", "verdict": "installed", "code": 0,
                       "metrics": {"sony_rc": 0, "total_bytes": self.size, "served_bytes": self.size}}
            check = server.StoreApp._successful_install_receipt
            self.assertTrue(check(job, "console", package, receipt))
            for changes in ({"package_type": "PS5GD"}, {"content_id": cid[:-1] + "9"}, {"route": "path"}):
                self.assertFalse(check(job, "console", package, {**receipt, **changes}))
        self.assertEqual(self.head["package_type"], "PS5GD")

    def test_only_corroborated_ps5_addon_header_is_normalized(self):
        for change in [
                {"content_type": 0x20}, {"content_type": "33"}, {"content_type": True},
                {"content_flags": None}, {"content_flags": True}, {"content_flags": 0x40000000},
                {"content_flags": 0x00100000}, {"content_flags": -1}, {"content_flags": 2**32},
                {"platform": "ps4"}, {"kind": None}, {"kind": {"kind": "ps5_finalized", "format_version": 4}},
                {"kind": {"kind": "other", "format_version": 3}}, {"category": "gd"}, {"category": "gp"},
                {"title_id": "PPSA54321"}, {"content_id": "UP0000-PPSA12345_00-SHORT"}, {"package_type": "PS5DP"}]:
            with self.subTest(change=change):
                package = self.parse(**change)
                self.assertEqual(package["package_type"], change.get("package_type", "PS5GD"))
                self.assertNotEqual(package_role(package), "dlc")
        self.assertEqual(package_role(self.parse(package_type="PS5AC")), "dlc")
        self.assertEqual(package_role(self.parse(category="gd", content_type=0x20)), "base")
        self.assertEqual(package_role(self.parse(category="gp", package_type="PS5DP", content_type=0x20)), "update")

    def test_retained_raw_header_rechecks_only_the_original_source_and_submission(self):
        app = object.__new__(server.StoreApp)
        app.db, app.engine, app.plans, app._phase, app._poll_install = (Mock() for _ in range(5))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "source.pkg")
            path.write_bytes(b"X" * self.size)
            app.job_paths = Mock(return_value=(None, path, None))
            app.engine.parse.return_value = {"total_size": self.size, "head": self.head}
            job = {"engine_job": "job", "install_attempted": True, "download_verified": True, "local_path": str(path),
                   "file_identity": server.file_identity(path), "file": {"size": self.size}, "console_address": "console"}
            app.db.get_job.return_value = {**job, "package": self.head}
            app._recheck_install("task")
            app._poll_install.assert_called_once_with("task", "console", self.parse())
            app.engine.install.assert_not_called()
            for change in ({"content_flags": None}, {"fingerprint": "b" * 64},
                           {"content_id": self.head["content_id"][:-1] + "2"}):
                with self.subTest(change=change), self.assertRaises(server.StoreError):
                    app.db.get_job.return_value = {**job, "package": {**self.head, **change}}
                    app._recheck_install("task")
            self.assertEqual(app._poll_install.call_count, 1)
