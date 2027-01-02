"""Release pipeline metadata: tag derivation, checksums, provenance."""
import hashlib
import importlib.util
import pathlib
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "release_meta", ROOT / "scripts" / "release_meta.py")
release_meta = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release_meta)


class TestReleaseMeta(unittest.TestCase):
    def test_tag_derived_from_version(self):
        self.assertEqual(release_meta.release_tag("0.32.0"), "v0.32")
        self.assertEqual(release_meta.release_tag("1.0.3"), "v1.0")
        with self.assertRaises(SystemExit):
            release_meta.release_tag("0.32")

    def test_repo_version_matches_release(self):
        version = release_meta.read_version()
        self.assertEqual(version, "0.32.0")
        self.assertEqual(release_meta.release_tag(version), "v0.32")

    def test_canonical_asset_names(self):
        # EVE-companion.apk is the published name since v0.25; renaming
        # to EVE-Android.apk would break published links and guides.
        self.assertEqual(release_meta.ASSETS["android"], ["EVE-companion.apk"])
        self.assertEqual(release_meta.ASSETS["windows"],
                         ["EVE.exe", "EVE-Setup.exe"])

    def test_checksums_and_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = pathlib.Path(tmp) / "EVE.exe"
            apk = pathlib.Path(tmp) / "EVE-companion.apk"
            exe.write_bytes(b"exe-bytes")
            apk.write_bytes(b"apk-bytes")
            win = "\n".join(release_meta.checksum_lines([exe])) + "\n"
            self.assertIn(hashlib.sha256(b"exe-bytes").hexdigest(), win)
            merged = release_meta.merge_checksums(
                win, "\n".join(release_meta.checksum_lines([apk])) + "\n")
            names = [line.split("  ")[1] for line in merged.splitlines()]
            self.assertEqual(names, ["EVE-companion.apk", "EVE.exe"])
            # Re-running a platform replaces its own line, never dupes.
            again = release_meta.merge_checksums(merged, win)
            self.assertEqual(again, merged)

    def test_provenance_same_commit_gate(self):
        text = release_meta.provenance_text(
            "windows", "0.32.0", "v0.32", "a" * 40, "https://example/run", [])
        self.assertEqual(release_meta.check_provenance("a" * 40, [text]), [])
        self.assertEqual(
            len(release_meta.check_provenance("b" * 40, [text])), 1)
        self.assertEqual(release_meta.check_provenance("a" * 40, []), [])


if __name__ == "__main__":
    unittest.main()
