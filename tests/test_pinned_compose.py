import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import pinned_compose as pin


class PinnedCompose(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.binary = self.root / "pinned compose"
        self.binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$RESULT"\n')
        self.binary.chmod(0o700)

    def test_checksum_and_symlink(self):
        digest = hashlib.sha256(self.binary.read_bytes()).hexdigest()
        with patch.dict(pin.DIGESTS, test=digest):
            pin.verify(self.binary, "test")
            link = self.root / "link"
            link.symlink_to(self.binary)
            with self.assertRaises(ValueError):
                pin.verify(link, "test")
            self.binary.write_text("changed")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                pin.verify(self.binary, "test")

    def test_bad_download_preserves_existing_binary(self):
        original = self.binary.read_bytes()

        def download(args, **kwargs):
            Path(args[-2]).write_text("bad download")

        with patch.object(pin.subprocess, "run", side_effect=download), self.assertRaises(ValueError):
            pin.install(self.binary, "linux-x86_64")
        self.assertEqual(original, self.binary.read_bytes())

    def test_scoped_dispatch(self):
        docker = self.root / "docker"
        docker.write_text('#!/bin/sh\nexit 17\n')
        docker.chmod(0o700)
        result = self.root / "result"
        with patch.dict(os.environ, PATH=str(self.root), RESULT=str(result)):
            self.assertEqual(pin.run(self.binary, ["docker", "compose", "config", "a b"]), 0)
            self.assertEqual(result.read_text(), "config\na b\n")
            self.assertEqual(pin.run(self.binary, ["docker", "ps"]), 17)
            self.assertEqual(os.environ["PATH"], str(self.root))

    def test_no_fallback(self):
        with patch.object(pin, "CACHE", self.root), patch.object(pin, "run") as run:
            with self.assertRaises(ValueError):
                pin.main(["--", "docker", "compose", "version"])
            run.assert_not_called()
