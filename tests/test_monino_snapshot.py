"""In-memory checks for the November backup format. No Docker or WebDAV."""
import io
import tarfile
import unittest
from unittest.mock import patch

import check_monino_snapshot as snapshot


def pack(entries):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, data in entries:
            member = tarfile.TarInfo(name)
            if data is None:
                member.type = tarfile.SYMTYPE
                member.linkname = "/tmp/other"
                archive.addfile(member)
            else:
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
    return stream.getvalue()


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.files = {
            "postgres.dump": b"PGDMPfixture",
            "static-data.tar.gz": pack([("./image/a.png", b"test")]),
            "release.env": b"fixture",
        }
        sums = "".join(snapshot.sha(v) + "  " + k + "\n" for k, v in self.files.items())
        self.files.update({"SHA256SUMS": sums.encode(), "compose.yml": b"", "git-revision.txt": b""})

    def archive(self):
        raw = pack([(snapshot.STAMP + "/" + k, v) for k, v in self.files.items()])
        return raw, (snapshot.sha(raw) + "  " + snapshot.NAME + "\n").encode()

    def test_expected_layout(self):
        with patch("builtins.print"):
            self.assertEqual(snapshot.validate(*self.archive()), (b"PGDMPfixture", {"image/a.png": b"test"}))

    def test_reject_wrong_name_or_digest(self):
        raw, checksum = self.archive()
        for data, sidecar in [(raw[:-1], checksum), (raw, checksum.replace(snapshot.NAME.encode(), b"latest"))]:
            with self.assertRaisesRegex(snapshot.Refusal, "archive SHA"):
                snapshot.validate(data, sidecar)

    def test_reject_changed_inner_file_and_missing_checksum(self):
        self.files["postgres.dump"] += b"modified"
        with self.assertRaisesRegex(snapshot.Refusal, "inner checksum"):
            snapshot.validate(*self.archive())
        self.files["SHA256SUMS"] = b""
        with self.assertRaisesRegex(snapshot.Refusal, "missing checksum"):
            snapshot.validate(*self.archive())

    def test_reject_unsafe_media(self):
        for entries in [[("../x", b"")], [("/x", b"")], [("link", None)], [("x", b""), ("./x", b"")]]:
            with self.assertRaises(snapshot.Refusal):
                snapshot.unpack(pack(entries))
