"""Nothing here contacts Apple or GitHub: the commands that would are replaced by stand-ins."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parents[2] / "tools"
TAG = "v2.0.4-pre-release.1"


@unittest.skipUnless(sys.platform == "darwin", "Local releases are made on a Mac")
class LocalReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.calls.write_text("")
        for name in ("git", "gh", "xcrun", "hdiutil", "codesign", "spctl"):
            self.stand_in(name)

    def stand_in(self, name, body="exit 1"):
        path = self.bin / name
        path.write_text(f'#!/bin/bash\necho "{name} $*" >> "{self.calls}"\n{body}\n')
        path.chmod(0o755)

    def run_tool(self, script, *arguments, **env):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("NOTARY_")}
        return subprocess.run([str(TOOLS / script), *map(str, arguments)], capture_output=True, text=True,
                              env={**clean, "PATH": f"{self.bin}:{os.environ['PATH']}", **env})

    def folder(self, notarized="yes", sha256=None):
        folder = self.root / "release"
        (folder / "dist").mkdir(parents=True)
        (folder / "dist/a.dmg").write_bytes(b"image")
        sha256 = sha256 or hashlib.sha256(b"image").hexdigest()
        (folder / "release.txt").write_text(f"tag={TAG}\nversion=2.0.4\ncommit={'a' * 40}\nimage=a.dmg\n"
                                            f"sha256={sha256}\nnotarized={notarized}\n")
        return folder

    def assert_refused(self, result, message):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertNotRegex(self.calls.read_text(), r"(?m)^(git|gh) ")

    def test_a_build_without_notarization_is_never_published(self):
        self.assert_refused(self.run_tool("release_local.sh", "publish", self.folder(notarized="no"), TAG), "not notarized")

    def test_a_changed_disk_image_is_never_published(self):
        self.assert_refused(self.run_tool("release_local.sh", "publish", self.folder(sha256="0" * 64), TAG), "changed since")

    def test_a_disk_image_that_fails_its_checks_is_never_published(self):
        result = self.run_tool("release_local.sh", "publish", self.folder(), TAG)
        self.assert_refused(result, "")
        self.assertIn("hdiutil verify", self.calls.read_text())

    def test_a_missing_or_empty_summary_stops_the_build_at_once(self):
        empty = self.root / "empty.md"
        empty.write_text("")
        for arguments in (("--summary",), ("--summary", empty), ("--summary", self.root / "missing.md")):
            with self.subTest(arguments=arguments):
                self.assert_refused(self.run_tool("release_local.sh", "build", *arguments), "--summary needs a file")

    def test_notarizing_uses_the_saved_credentials(self):
        self.stand_in("xcrun", """[ "$1" != notarytool ] || echo '{"status": "Accepted", "id": "x"}'""")
        image = self.root / "a.dmg"
        image.write_bytes(b"image")
        result = self.run_tool("sign_macos_app.sh", "notarize", image, NOTARY_PROFILE="saved")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"submit {image} --keychain-profile saved --wait", self.calls.read_text())
        self.assertNotIn("--key ", self.calls.read_text())

    def test_notarizing_without_a_profile_uses_the_key(self):
        self.stand_in("xcrun", """[ "$1" != notarytool ] || echo '{"status": "Accepted", "id": "x"}'""")
        image = self.root / "a.dmg"
        image.write_bytes(b"image")
        self.assertIn("missing required secrets", self.run_tool("sign_macos_app.sh", "notarize", image).stderr)
        result = self.run_tool("sign_macos_app.sh", "notarize", image, NOTARY_KEY_P8_BASE64="a2V5",
                               NOTARY_KEY_ID="id", NOTARY_ISSUER_ID="issuer")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(self.calls.read_text(), r"--key \S+/key\.p8 --key-id id --issuer issuer --wait")

    def test_a_rejected_submission_fails(self):
        self.stand_in("xcrun", """echo '{"status": "Invalid", "id": "x"}'""")
        image = self.root / "a.dmg"
        image.write_bytes(b"image")
        result = self.run_tool("sign_macos_app.sh", "notarize", image, NOTARY_PROFILE="saved")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not Accepted", result.stderr)
        self.assertNotIn("stapler", self.calls.read_text())


if __name__ == "__main__":
    unittest.main()
