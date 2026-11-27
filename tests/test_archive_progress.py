"""Native archive-test progress is evidence, never a success verdict."""
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import zipfile

import archive_support as ar


class ArchiveProgressTests(unittest.TestCase):
    def test_split_console_records_and_duplicate_updates(self):
        samples = []
        parser = ar._ArchiveTestProgress(samples.append)
        for chunk in [b"  0%", b"\r 1", b"2% 0 - base.pkg", b"\b\b\b 42%", b"\r 42%\r 100%"]:
            parser.feed(chunk)
        self.assertEqual([x["percent"] for x in samples], [0, 12, 42, 100])
        self.assertTrue(all(x["bytes"] is None and x["total_bytes"] is None for x in samples))

    def test_progress_records_split_at_every_byte(self):
        samples = []
        parser = ar._ArchiveTestProgress(samples.append)
        for byte in b"  0%\r 15% 0 - file\b\b 99%\r 100%":
            parser.feed(bytes([byte]))
        self.assertEqual([x["percent"] for x in samples], [0, 15, 99, 100])

    def test_ignore_out_of_range_filename_percent_and_repeated_old_samples(self):
        samples = []
        parser = ar._ArchiveTestProgress(samples.append)
        parser.feed(b"base 70%.pkg\r -1%\r 101%\r 1000%\r 3.2%\r 5%filename\r 40%\r 20%\r 40%")
        self.assertEqual([x["percent"] for x in samples], [40])
        parser.feed(b"x" * 1200 + b"90%" + b"x" * 509)
        parser.feed(b"\r 41%")
        self.assertEqual([x["percent"] for x in samples], [40, 41])
        self.assertLessEqual(len(parser.pending), 513)

    def run_verification(self, consume_callback, samples, cancel=None):
        extractor = ar.ArchiveExtractor()
        manifest = {"entries": [], "total_bytes": 123, "entry_count": 0}
        captured = []

        def args(command, entry, options):
            return ["fake-7z", command, "-bd", "-bb0", *options, "--", str(entry)]

        def run(arguments, password, signal, timeout, consume):
            captured.extend(arguments)
            consume_callback(consume)

        with patch.object(extractor, "inspect", return_value=manifest), patch.object(extractor, "_arguments", side_effect=args), patch.object(extractor, "_run", side_effect=run):
            result = extractor.verify_archive("fake.rar", cancel=cancel, progress=samples.append)
        return result, manifest, captured

    def test_does_not_invent_final_percent_or_bytes(self):
        samples = []
        result, manifest, args = self.run_verification(lambda consume: consume(b" 37%"), samples)
        self.assertEqual(result, manifest)
        self.assertEqual(samples, [{"percent": 37, "bytes": None, "total_bytes": None}])
        self.assertNotIn("-bd", args)
        self.assertIn("-bsp1", args)
        self.assertIn("-bso0", args)

    def test_no_progress_output_does_not_manufacture_a_sample(self):
        samples = []
        self.run_verification(lambda consume: consume(b""), samples)
        self.assertEqual(samples, [])

    def test_100_percent_then_native_failure_is_still_failure(self):
        samples = []

        def fail(consume):
            consume(b" 100%")
            raise ar.ArchiveError("CRC failed", 422, "invalid_archive")

        with self.assertRaises(ar.ArchiveError):
            self.run_verification(fail, samples)
        self.assertEqual(samples[-1]["percent"], 100)

    def test_callback_cancellation_does_not_return_success(self):
        cancel = threading.Event()

        class Samples:
            def append(self, value):
                cancel.set()

        with self.assertRaises(ar.ArchiveCancelled):
            self.run_verification(lambda consume: consume(b" 100%"), Samples(), cancel)

    def test_small_update_reaches_callback_before_child_exits(self):
        extractor = ar.ArchiveExtractor()
        cancel = threading.Event()
        samples = []

        def consume(data):
            samples.append(data)
            cancel.set()

        script = "import os,time; os.write(1,b' 37%'); time.sleep(30)"
        started = time.monotonic()
        with self.assertRaises(ar.ArchiveCancelled):
            extractor._run([sys.executable, "-c", script], "", cancel, 3, consume)
        self.assertLess(time.monotonic() - started, 3)
        self.assertIn(b"37%", b"".join(samples))

    def test_native_failure_after_100_does_not_get_accepted(self):
        extractor = ar.ArchiveExtractor()
        samples = []
        parser = ar._ArchiveTestProgress(samples.append)
        script = "import os,sys; os.write(1,b' 100%'); os.write(2,b'CRC Failed'); sys.exit(2)"
        with self.assertRaises(ar.ArchiveError) as error:
            extractor._run([sys.executable, "-c", script], "", None, 3, parser.feed)
        self.assertEqual(error.exception.code, "invalid_archive")
        self.assertEqual(samples[-1]["percent"], 100)

    def test_stream_without_read1_remains_supported(self):
        original = subprocess.Popen

        class ReadOnly:
            def __init__(self, stream):
                self.stream = stream

            def read(self, count):
                return self.stream.read(count)

            def close(self):
                self.stream.close()

        def spawn(*args, **kwargs):
            process = original(*args, **kwargs)
            process.stdout = ReadOnly(process.stdout)
            process.stderr = ReadOnly(process.stderr)
            return process

        samples = []
        with patch("archive_support.subprocess.Popen", side_effect=spawn):
            ar.ArchiveExtractor()._run([sys.executable, "-c", "print(' 15%')"], "", None, 3, samples.append)
        self.assertIn(b"15%", b"".join(samples))

    def test_native_7zip_test_with_progress_preserves_manifest(self):
        extractor = ar.ArchiveExtractor()
        if not extractor.command:
            self.skipTest("7-Zip not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.zip"
            with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("base.pkg", b"native progress fixture" * 500000)
            samples = []
            result = extractor.verify_archive(path, progress=samples.append)
            self.assertEqual(result, extractor.inspect(path))
            self.assertTrue(all(0 <= x["percent"] <= 100 for x in samples))
            # Tiny/fast native archives may finish without an intermediate update.


if __name__ == "__main__":
    unittest.main()
