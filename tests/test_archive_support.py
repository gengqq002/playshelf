"""Only synthetic archives; no game content, cloud account or console access."""
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile
import zlib

import archive_support as ar


def file(name, size=100, root="/games", fsid="1"):
    return {"name": name, "path": root + "/" + name, "size": size, "fs_id": fsid, "is_dir": False}


def rar_volumes(directory, payload=b"Harmless synthetic package fixture.\n" * 71, chunk_size=1000):
    """Generate stored RAR 4 volumes directly, including header and payload CRC.

    No external fixture or copyrighted package data is embedded. RAR 4 headers
    follow the public legacy RAR layout used by native 7-Zip's Rar handler.
    """
    def header(kind, flags, tail):
        data = struct.pack("<BHH", kind, flags, 7 + len(tail)) + tail
        return struct.pack("<H", zlib.crc32(data) & 65535) + data
    name = b"fixture.fpkg"
    chunks = [payload[i:i + chunk_size] for i in range(0, len(payload), chunk_size)]
    paths = []
    for index, chunk in enumerate(chunks):
        before, after = index > 0, index < len(chunks) - 1
        main = header(0x73, 0x11 + (0x100 if index == 0 else 0), b"\0" * 6)
        crc = zlib.crc32(chunk if after else payload)
        tail = struct.pack("<IIBIIBBHI", len(chunk), len(payload), 3, crc, 0, 20, 0x30, len(name), 0x81a4) + name
        entry = header(0x74, 0x8000 + int(before) + 2 * int(after), tail)
        path = Path(directory) / f"fixture.part{index + 1:02}.rar"
        path.write_bytes(b"Rar!\x1a\x07\0" + main + entry + chunk + header(0x7b, int(after), b""))
        paths.append(path)
    return paths, payload


class GroupTests(unittest.TestCase):
    def test_rar_numbering_keeps_all_siblings(self):
        groups = ar.archive_groups([file(f"本体.part{i:02}.rar", fsid=str(i)) for i in range(1, 13)])
        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertTrue(group["complete"])
        self.assertEqual(group["entry_name"], "本体.part01.rar")
        self.assertEqual(group["part_count"], 12)
        self.assertEqual(group["total_bytes"], 1200)
        self.assertIn("末卷", group["warnings"][0])
        unpadded = ar.archive_groups([file(f"base.part{i}.rar") for i in range(1, 13)])
        self.assertTrue(unpadded[0]["complete"])

    def test_missing_first_middle_ambiguous_case_and_padding(self):
        for names in (["g.part02.rar"], ["g.part1.rar", "g.part3.rar"],
                      ["g.part1.rar", "g.part01.rar"], ["g.part1.rar", "G.part2.rar"],
                      ["g.part1.rar", "g.part02.rar"], ["g.part0.rar"]):
            with self.subTest(names=names):
                self.assertFalse(ar.archive_groups([file(n) for n in names])[0]["complete"])

    def test_old_rar_zip_and_split_7z_are_separate_groups(self):
        names = ["old.rar", "old.r00", "old.r01", "split.7z.001", "split.7z.002",
                 "zip.zip.001", "zip.zip.002", "span.z01", "span.z02", "span.zip", "single.zip"]
        groups = ar.archive_groups([file(n) for n in names])
        self.assertEqual(len(groups), 5)
        self.assertTrue(all(g["complete"] for g in groups))
        self.assertEqual({g["entry_name"] for g in groups}, {"old.rar", "split.7z.001", "zip.zip.001", "span.zip", "single.zip"})

    def test_invalid_metadata_and_path_are_not_selected(self):
        self.assertEqual(ar.archive_groups([file("game.pkg"), file("../x.rar"), file("bad.rar", root="/../escape")]), [])
        self.assertFalse(ar.archive_groups([file("empty.rar", 0)])[0]["complete"])
        self.assertFalse(ar.archive_groups([file("huge.part999999.rar")])[0]["complete"])
        first = ar.archive_groups([file("a.rar")])[0]["id"]
        self.assertEqual(first, ar.archive_groups([file("a.rar")])[0]["id"])
        self.assertNotEqual(first, ar.archive_groups([file("a.rar", root="/other")])[0]["id"])


class ListingSafetyTests(unittest.TestCase):
    def inspect_rar5_listing(self, changes=None):
        # Reproduce 7-Zip 26.06 RAR5 -slt metadata: these target fields are
        # present, but empty, on every ordinary member in the observed archive.
        metadata = {"Attributes": "A", "Encrypted": "-", "Solid": "-", "CRC": "12345678",
                    "Method": "v6:m0:128K", "Host OS": "Windows", "Version": "0",
                    "Volume Index": "0", "Symbolic Link": "", "Hard Link": "", "Copy Link": "",
                    "Alternate Stream": "-"}
        metadata.update(changes or {})
        text = "\n\n".join("\n".join(f"{key} = {value}" for key, value in
                          {"Path": name, "Size": size, **metadata}.items())
                          for name, size in (("game.pkg", 248053760), ("readme.txt", 196), ("info.txt", 196))) + "\n\n"
        extractor = ar.ArchiveExtractor(command="not-invoked")
        def run(args, password, cancel, timeout, consume):
            consume(text.encode("utf-8"))
        with patch.object(extractor, "_arguments", return_value=[]), patch.object(extractor, "_run", side_effect=run):
            return extractor.inspect("fixture.rar")

    def test_rar5_empty_link_targets_and_negative_stream_flag_are_regular_files(self):
        result = self.inspect_rar5_listing()
        self.assertEqual(result["entry_count"], 3)
        self.assertEqual(result["total_bytes"], 248054152)
        self.assertEqual([item["name"] for item in result["entries"]], ["game.pkg"])
        for negative in ("", "-"):
            self.assertEqual(self.inspect_rar5_listing({"Alternate Stream": negative, "Reparse": negative,
                                                       "Reparse Data": ""}), result)

    def test_all_nonempty_link_targets_are_rejected_including_literal_dash(self):
        for key in ("Symbolic Link", "Hard Link", "Copy Link"):
            for value in ("target.pkg", "../outside", "-", " "):
                with self.subTest(key=key, value=value), self.assertRaises(ar.ArchiveError) as error:
                    self.inspect_rar5_listing({key: value})
                self.assertEqual(error.exception.code, "unsafe_entry")

    def test_positive_or_unknown_stream_reparse_and_nonempty_reparse_data_are_rejected(self):
        for key in ("Alternate Stream", "Reparse"):
            for value in ("+", "0", "false", "unknown", " "):
                with self.subTest(key=key, value=value), self.assertRaises(ar.ArchiveError) as error:
                    self.inspect_rar5_listing({key: value})
                self.assertEqual(error.exception.code, "unsafe_entry")
        for value in ("-", "00", "target.pkg", " "):
            with self.subTest(value=value), self.assertRaises(ar.ArchiveError):
                self.inspect_rar5_listing({"Reparse Data": value})

    def test_posix_special_modes_and_anti_entries_remain_rejected(self):
        for mode in ("lrwxrwxrwx", "brw-r--r--", "crw-r--r--", "prw-r--r--", "srw-r--r--"):
            with self.subTest(mode=mode), self.assertRaises(ar.ArchiveError):
                self.inspect_rar5_listing({"Attributes": mode})
        with self.assertRaises(ar.ArchiveError):
            self.inspect_rar5_listing({"Anti": "+"})


class NativeArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.extractor = ar.ArchiveExtractor(reserve_bytes=0)
        if not self.extractor.command:
            self.temp.cleanup()
            self.skipTest("7-Zip is not installed; native archive tests run in the NAS image")

    def tearDown(self):
        self.temp.cleanup()

    def archive(self, entries, name="fixture.zip"):
        path = self.root / name
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for member, data in entries:
                archive.writestr(member, data)
        return path

    def extract_first(self, archive, **kwargs):
        listing = self.extractor.inspect(archive, **kwargs)
        candidate = listing["entries"][0]
        target = self.root / "generated.pkg"
        result = self.extractor.extract(archive, candidate, target, **kwargs)
        return result, target

    def test_synthetic_rar_multiple_volumes_and_crc(self):
        paths, payload = rar_volumes(self.root)
        samples = []
        listing = self.extractor.inspect(paths[0])
        self.assertEqual(self.extractor.verify_archive(paths[0]), listing)
        self.assertEqual(listing["entries"][0]["name"], "fixture.fpkg")
        target = self.root / "generated.pkg"
        result = self.extractor.extract(paths[0], listing["entries"][0], target, progress=samples.append)
        self.assertEqual(target.read_bytes(), payload)
        self.assertEqual(result["sha256"], hashlib.sha256(payload).hexdigest())
        info = target.stat()
        self.assertEqual(result["file_signature"], (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        self.assertEqual(samples[-1]["percent"], 100)
        self.assertGreater(len(paths), 1)

    def test_missing_last_rar_volume_is_not_a_success(self):
        paths, _ = rar_volumes(self.root)
        paths[-1].unlink()
        with self.assertRaises(ar.ArchiveError):
            self.extractor.verify_archive(paths[0])
        with self.assertRaises(ar.ArchiveError):
            self.extract_first(paths[0])
        self.assertFalse((self.root / "generated.pkg").exists())

    def test_local_linked_volume_is_rejected(self):
        paths, _ = rar_volumes(self.root)
        original = paths[1].read_bytes()
        paths[1].unlink()
        outside = self.root / "outside.bin"
        outside.write_bytes(original)
        try:
            paths[1].symlink_to(outside)
        except OSError:
            self.skipTest("Creating symbolic links is not available")
        with self.assertRaises(ar.ArchiveError):
            self.extractor.inspect(paths[0])
        self.assertEqual(outside.read_bytes(), original)

    def test_corrupt_rar_payload_fails_crc_and_removes_partial(self):
        paths, _ = rar_volumes(self.root)
        listing = self.extractor.inspect(paths[0])
        data = bytearray(paths[1].read_bytes())
        data[200] ^= 1
        paths[1].write_bytes(data)
        with self.assertRaises(ar.ArchiveError):
            self.extractor.verify_archive(paths[0])
        target = self.root / "generated.pkg"
        with self.assertRaises(ar.ArchiveError):
            self.extractor.extract(paths[0], listing["entries"][0], target)
        self.assertFalse(target.exists())

    def test_zip_only_one_selected_package_and_preserves_nested_member_path(self):
        archive = self.archive([("folder/base.pkg", b"base" * 100), ("patch.fpkg", b"patch" * 100), ("readme.txt", b"readme")])
        listing = self.extractor.inspect(archive)
        self.assertEqual(len(listing["entries"]), 2)
        selected = next(e for e in listing["entries"] if e["name"] == "base.pkg")
        target = self.root / "generated.pkg"
        self.extractor.extract(archive, selected, target)
        self.assertEqual(target.read_bytes(), b"base" * 100)
        self.assertFalse((self.root / "folder").exists())

    def test_whole_archive_checks_non_package_members_without_writing_files(self):
        archive = self.root / "integrity.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as output:
            output.writestr("game.pkg", b"valid package")
            output.writestr("readme.txt", b"non-package integrity fixture")
        listing = self.extractor.inspect(archive)
        before = set(self.root.iterdir())
        self.assertEqual(self.extractor.verify_archive(archive), listing)
        self.assertEqual(set(self.root.iterdir()), before)
        with zipfile.ZipFile(archive) as source:
            entry = source.getinfo("readme.txt")
            offset = entry.header_offset + 30 + len(entry.filename.encode()) + len(entry.extra)
        damaged = bytearray(archive.read_bytes())
        damaged[offset] ^= 1
        archive.write_bytes(damaged)
        self.assertEqual(self.extractor.inspect(archive), listing)
        with self.assertRaises(ar.ArchiveError):
            self.extractor.verify_archive(archive)
        self.assertEqual(set(self.root.iterdir()), before)

    def test_archive_directory_and_hidden_metadata_are_allowed(self):
        archive = self.archive([("folder/", b""), (".DS_Store", b"metadata"), ("folder/game.pkg", b"pkg")])
        result, target = self.extract_first(archive)
        self.assertEqual(target.read_bytes(), b"pkg")

    def test_traversal_absolute_responsefile_and_duplicate_members_rejected(self):
        for bad in ("../escape.pkg", "/escape.pkg", "C:/escape.pkg", "@response.pkg", "base.pkg:stream", "x/../../bad.pkg"):
            archive = self.archive([(bad, b"payload")])
            with self.subTest(bad=bad), self.assertRaises(ar.ArchiveError):
                self.extractor.inspect(archive)
        archive = self.archive([("same.pkg", b"one"), ("SAME.pkg", b"two")])
        with self.assertRaises(ar.ArchiveError):
            self.extractor.inspect(archive)

    def test_symlink_archive_member_is_rejected(self):
        archive = self.root / "link.zip"
        with zipfile.ZipFile(archive, "w") as output:
            info = zipfile.ZipInfo("link.pkg")
            info.create_system = 3
            info.external_attr = (0o120777 << 16)
            output.writestr(info, "../../outside")
        with self.assertRaises(ar.ArchiveError):
            self.extractor.inspect(archive)

    def test_forged_candidate_existing_output_and_space_refused(self):
        archive = self.archive([("game.pkg", b"fixture")])
        entry = self.extractor.inspect(archive)["entries"][0]
        target = self.root / "generated.pkg"
        with self.assertRaises(ar.ArchiveError):
            self.extractor.extract(archive, {**entry, "size": 1}, target)
        target.write_bytes(b"user-owned")
        with self.assertRaises(ar.ArchiveError):
            self.extractor.extract(archive, entry, target)
        self.assertEqual(target.read_bytes(), b"user-owned")
        target.unlink()
        with patch("archive_support.shutil.disk_usage", return_value=shutil._ntuple_diskusage(10, 10, 0)):
            with self.assertRaises(ar.ArchiveError):
                self.extractor.extract(archive, entry, target)
        self.assertFalse(target.exists())

    def test_cancel_during_stream_and_size_overrun_remove_output(self):
        archive = self.archive([("game.pkg", b"x" * 1024 * 1024)])
        entry = self.extractor.inspect(archive)["entries"][0]
        target = self.root / "generated.pkg"
        cancel = threading.Event()
        with self.assertRaises(ar.ArchiveCancelled):
            self.extractor.extract(archive, entry, target, cancel=cancel, progress=lambda _: cancel.set())
        self.assertFalse(target.exists())
        with patch.object(self.extractor, "inspect", return_value={"entries": [{**entry, "size": 1}]}):
            with self.assertRaises(ar.ArchiveError):
                self.extractor.extract(archive, {**entry, "size": 1}, target)
        self.assertFalse(target.exists())

    def test_size_and_entry_count_limits(self):
        archive = self.archive([("game.pkg", b"x" * 100)])
        self.extractor.max_package_bytes = 99
        with self.assertRaises(ar.ArchiveError):
            self.extractor.inspect(archive)

    def test_subprocess_timeout_and_cancel_stop_child(self):
        for cancelled in (False, True):
            child = []
            real_popen = subprocess.Popen
            def spawn(*args, **kwargs):
                process = real_popen(*args, **kwargs)
                child.append(process)
                return process
            cancel = threading.Event()
            timer = threading.Timer(.15, cancel.set) if cancelled else None
            if timer:
                timer.start()
            try:
                with patch("archive_support.subprocess.Popen", side_effect=spawn):
                    with self.assertRaises(ar.ArchiveCancelled if cancelled else ar.ArchiveError):
                        self.extractor._run([sys.executable, "-c", "import time; time.sleep(30)"], "", cancel,
                                            3 if cancelled else .15, lambda data: None)
                self.assertIsNotNone(child[0].poll())
            finally:
                if timer:
                    timer.cancel()

    def test_subprocess_closed_pipes_but_not_exited_is_still_timed_out(self):
        with self.assertRaises(ar.ArchiveError) as error:
            self.extractor._run([sys.executable, "-c", "import os,time; os.close(1); os.close(2); time.sleep(30)"],
                                "", None, .15, lambda data: None)
        self.assertEqual(error.exception.code, "timeout")

    def test_entry_count_limit(self):
        self.extractor.max_entries = 1
        archive = self.archive([("first.pkg", b"x"), ("second.pkg", b"y")])
        with self.assertRaises(ar.ArchiveError):
            self.extractor.inspect(archive)

    def native_create(self, suffix, password="", split=False):
        (self.root / "game.pkg").write_bytes(b"synthetic package content" * 1000)
        command = [self.extractor.command, "a", "-t" + suffix, str(self.root / ("native." + suffix)), "game.pkg"]
        if password:
            command += ["-p" + password, "-mhe=on"] if suffix == "7z" else ["-p" + password, "-mem=AES256"]
        if split:
            command += ["-v100b", "-mx=0"]
        result = subprocess.run(command, cwd=self.root, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        return self.root / ("native." + suffix + (".001" if split else ""))

    def test_encrypted_zip_and_header_encrypted_7z_password_stays_out_of_arguments(self):
        for suffix in ("zip", "7z"):
            archive = self.native_create(suffix, "fixture-secret")
            with self.subTest(suffix=suffix):
                listing = self.extractor.inspect(archive, password="fixture-secret")
                self.assertTrue(listing["entries"][0]["encrypted"])
                calls = []
                real_popen = subprocess.Popen
                def capture(args, **kwargs):
                    calls.append(args)
                    return real_popen(args, **kwargs)
                with patch("archive_support.subprocess.Popen", side_effect=capture):
                    self.extractor.verify_archive(archive, password="fixture-secret")
                    target = self.root / (suffix + "-generated.pkg")
                    self.extractor.extract(archive, listing["entries"][0], target, password="fixture-secret")
                self.assertTrue(all("fixture-secret" not in " ".join(args) for args in calls))
                with self.assertRaises(ar.ArchiveError) as error:
                    self.extractor.verify_archive(archive, password="wrong")
                self.assertNotIn("fixture-secret", str(error.exception))
                with self.assertRaises(ar.ArchiveError) as error:
                    self.extractor.extract(archive, listing["entries"][0], self.root / "wrong.pkg", password="wrong")
                self.assertNotIn("fixture-secret", str(error.exception))
                self.assertFalse((self.root / "wrong.pkg").exists())

    def test_split_7z_and_zip(self):
        for suffix in ("7z", "zip"):
            archive = self.native_create(suffix, split=True)
            listing = self.extractor.inspect(archive)
            self.assertEqual(self.extractor.verify_archive(archive), listing)
            target = self.root / (suffix + "-generated.pkg")
            self.extractor.extract(archive, listing["entries"][0], target)
            self.assertEqual(target.read_bytes(), (self.root / "game.pkg").read_bytes())


if __name__ == "__main__":
    unittest.main()
