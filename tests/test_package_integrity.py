import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import package_integrity as integrity


class FihIntegrityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / ".original.pkg.part"
        header = bytearray(256)
        header[:8] = bytes.fromhex("7f46494801000300")
        struct.pack_into("<QQ", header, 0x10, 256, 32)
        self.path.write_bytes(header + bytes(32))
        with zipfile.ZipFile(self.path, mode="a") as archive:
            archive.writestr("metadata.dat", b"fixture bytes to verify")
        self.proof = {"method": "ps5_fih_full", "ok": True, "checks": 12, "verified_bytes": 32,
                      "content_id": "TEST01234"}
        self.progress = {"done": 32, "total": 32}

    def stub(self, events, code=0):
        real_popen = subprocess.Popen
        output = [json.dumps(event) for event in events]
        script = ("import sys; from pathlib import Path; "
                  "assert Path(sys.argv[1]).open('rb').read(4) == b'\\x7fFIH'; "
                  f"print('\\n'.join({output!r})); sys.exit({code})")
        return patch.object(integrity.subprocess, "Popen", side_effect=lambda argv, **kw:
                            real_popen([sys.executable, "-c", script, argv[1]], **kw))

    def test_accepts_complete_full_check_and_keeps_partial(self):
        received = []
        with self.stub([self.progress, self.proof]):
            proof = integrity.verify_fih(self.path, progress=lambda done, total: received.append((done, total)))
        self.assertEqual(proof, {**self.proof, "si_members": 1})
        self.assertEqual(received, [(31, 32), (32, 32)])
        self.assertTrue(self.path.is_file())

    def test_read_only_or_unfinished_reports_do_not_authorize_an_install(self):
        for events, code in [
            ([self.progress, {**self.proof, "method": "bytes"}], 0),
            ([{"done": 31, "total": 32}, self.proof], 0),
            ([self.progress, {**self.proof, "checks": 0}], 0),
            ([{"total": 31, "done": 31}, self.proof], 0),
            ([self.progress, self.proof], 1),
            ([self.progress], 0),
            ([self.progress, self.proof, self.progress], 0),
        ]:
            with self.subTest(events=events, code=code), self.stub(events, code):
                with self.assertRaises(integrity.PackageIntegrityError):
                    integrity.verify_fih(self.path)

    def fused_proof(self):
        data = self.path.read_bytes()
        return {**self.proof, "scan_method": "single_pass", "file_size": len(data), "hashed_bytes": len(data),
                "md5": hashlib.md5(data).hexdigest(), "sha256": hashlib.sha256(data).hexdigest()}

    def test_fused_scan_requires_the_entire_file_and_returns_hashes(self):
        proof = self.fused_proof()
        total = proof["file_size"]
        received = []
        events = [{"scope": "whole_file", "done": total // 2, "total": total},
                  {"scope": "whole_file", "done": total, "total": total}, proof]
        with self.stub(events):
            actual = integrity.verify_fih(self.path, progress=lambda d, t: received.append((d, t)))
        self.assertEqual(actual, {**proof, "si_members": 1})
        self.assertEqual(received, [(total // 2, total), (total - 1, total), (total, total)])

    def test_partial_or_inconsistent_fused_hash_proofs_fail(self):
        proof = self.fused_proof()
        event = {"scope": "whole_file", "done": proof["file_size"], "total": proof["file_size"]}
        for result, progress in [
            ({**proof, "hashed_bytes": proof["file_size"] - 1}, event),
            ({**proof, "file_size": proof["file_size"] + 1}, event),
            ({**proof, "sha256": "malformed"}, event),
            ({**proof, "md5": None}, event),
            ({**proof, "scan_method": "sampled"}, event),
            (proof, {**event, "done": event["done"] - 1}),
            (proof, self.progress),
            (self.proof, event),
        ]:
            with self.subTest(result=result, progress=progress), self.stub([progress, result]):
                with self.assertRaises(integrity.PackageIntegrityError):
                    integrity.verify_fih(self.path)

    def test_fused_progress_never_completes_before_si_crc_passes(self):
        proof = self.fused_proof()
        data = self.path.read_bytes()
        self.path.write_bytes(data.replace(b"fixture bytes to verify", b"changed bytes to verify"))
        total = proof["file_size"]
        received = []
        with self.stub([{"scope": "whole_file", "done": total, "total": total}, proof]):
            with self.assertRaisesRegex(integrity.PackageIntegrityError, "SI"):
                integrity.verify_fih(self.path, progress=lambda d, t: received.append((d, t)))
        self.assertTrue(received)
        self.assertTrue(all(done < size for done, size in received))

    def test_progress_scope_cannot_change_mid_scan(self):
        proof = self.fused_proof()
        with self.stub([self.progress, {"scope": "whole_file", "done": proof["file_size"],
                                      "total": proof["file_size"]}, proof]):
            with self.assertRaises(integrity.PackageIntegrityError):
                integrity.verify_fih(self.path)

    def test_refuses_file_change_even_if_helper_passes(self):
        def mutate(*_):
            with self.path.open("ab") as out:
                out.write(b"changed")
        with self.stub([self.progress, self.proof]), self.assertRaises(integrity.PackageIntegrityError):
            integrity.verify_fih(self.path, progress=mutate)

    def test_rejects_changed_tail_even_when_image_verifier_passes(self):
        original = self.path.read_bytes()
        self.path.write_bytes(original.replace(b"fixture bytes to verify", b"changed bytes to verify"))
        with self.stub([self.progress, self.proof]), self.assertRaisesRegex(integrity.PackageIntegrityError, "SI"):
            integrity.verify_fih(self.path)

    def test_only_named_upstream_checks_and_closed_verdicts_enter_errors(self):
        failure = {"ok": False, "reason": "package_structure", "failed_count": 3,
                   "failed_checks": [{"name": "si playgo-chunk.crc", "verdict": "missing",
                                      "detail": "/private/user/file"},
                                     {"name": "/private/from-label", "verdict": "failed"},
                                     {"name": "cnt general digest game", "verdict": "/private/from-state"}]}
        with self.stub([self.progress, failure], code=1), self.assertRaises(integrity.PackageIntegrityError) as ctx:
            integrity.verify_fih(self.path)
        self.assertIn("si playgo-chunk.crc 缺失", str(ctx.exception))
        self.assertNotIn("private", str(ctx.exception))

    def test_unsupported_image_does_not_start_helper(self):
        self.path.write_bytes(b"unknown-image")
        with patch.object(integrity.subprocess, "Popen") as start, self.assertRaises(integrity.PackageIntegrityError):
            integrity.verify_fih(self.path)
        start.assert_not_called()

    def test_cancellation_propagates_to_caller(self):
        def cancelled():
            raise InterruptedError("cancelled by store")
        with self.assertRaises(InterruptedError):
            integrity.verify_fih(self.path, cancel=cancelled)
