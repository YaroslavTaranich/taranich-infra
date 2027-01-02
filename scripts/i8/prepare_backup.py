"""Build the passive I5 bundle. No connection, installation or activation."""
import hashlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = [HERE.parent/(name+".py") for name in
           ("operation", "release_manifest", "releases", "select_release", "backup", "restore")]
SOURCES += [HERE/name for name in (
    "auto_backup.py", "export_backup.py", "yandex.py", "taranich-backup@.timer",
    "taranich-backup@.service", "taranich-backup-recover.service")]


def build(root):
    files = {p.name: p.read_bytes() for p in SOURCES}
    receipt = "".join(hashlib.sha256(data).hexdigest()+"  "+name+"\n"
                      for name, data in sorted(files.items())).encode()
    version = hashlib.sha256(receipt).hexdigest()
    files["SHA256SUMS"] = receipt
    directory = root/version
    if not directory.exists():
        directory.mkdir(parents=True, mode=0o700)
        for name, data in files.items():
            (directory/name).write_bytes(data)
    if directory.is_symlink() or {p.name for p in directory.iterdir()} != set(files) or any(
            (directory/n).is_symlink() or (directory/n).read_bytes() != data for n, data in files.items()):
        raise ValueError("bundle drift")
    return directory


if __name__ == "__main__":
    print(build(HERE.parents[1]/".local"/"i5-auto"))
