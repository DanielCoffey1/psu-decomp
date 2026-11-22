"""Consistent community state snapshots; restore only into a new directory."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import ssl
import tempfile
import zipfile

FILES = ("characters.sqlite3", "server.pem", "server.key")
NAME = re.compile(r"psu-state-\d{8}T\d{12}Z\.zip\Z")


def digest(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def inspect_state(state):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(state / "server.pem", state / "server.key")
    with closing(sqlite3.connect((state / "characters.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Backup database integrity check failed")
        return {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("accounts", "player_characters")}


def unpack(archive, destination):
    """Strict fixed-name extraction; never apply an archive to live state."""
    with zipfile.ZipFile(archive) as source:
        members = source.infolist()
        if (len(members) != 4 or set(source.namelist()) != {*FILES, "manifest.json"}
                or any(item.file_size > 256 * 1024 * 1024 for item in members)):
            raise ValueError("Unexpected backup contents")
        manifest = json.loads(source.read("manifest.json"))
        if manifest.get("version") != 1 or set(manifest.get("sha256", {})) != set(FILES):
            raise ValueError("Invalid backup manifest")
        for name in FILES:
            data = source.read(name)
            if hashlib.sha256(data).hexdigest() != manifest["sha256"][name]:
                raise ValueError("Backup checksum failed")
            with os.fdopen(os.open(destination / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as output:
                output.write(data)
        if inspect_state(destination) != manifest["counts"]:
            raise ValueError("Restored record counts differ")
        return manifest


def verify(archive):
    with tempfile.TemporaryDirectory(prefix="psu-restore-check-") as folder:
        return unpack(archive, Path(folder))


def prune(folder, keep):
    snapshots = sorted(p for p in folder.iterdir() if p.is_file() and NAME.fullmatch(p.name))
    for old in snapshots[:-keep]:
        old.unlink()


def create(state, folder, keep=14):
    if keep < 2:
        raise ValueError("Retain at least two backups")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix=".snapshot-", dir=folder) as staging:
        staging = Path(staging)
        # The live database may have committed pages in WAL. File copying is unsafe.
        with closing(sqlite3.connect((state / FILES[0]).resolve().as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(staging / FILES[0])) as target:
                source.backup(target)
                target.execute("PRAGMA journal_mode=DELETE")
        os.chmod(staging / FILES[0], 0o600)
        for name in FILES[1:]:
            (staging / name).write_bytes((state / name).read_bytes())
            os.chmod(staging / name, 0o600)
        manifest = {"version": 1, "created_utc": datetime.now(timezone.utc).isoformat(),
                    "counts": inspect_state(staging), "sha256": {name: digest(staging / name) for name in FILES}}
        archive = staging / "snapshot.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
            for name in FILES:
                output.write(staging / name, name)
            output.writestr("manifest.json", json.dumps(manifest, indent=2))
        os.chmod(archive, 0o600)
        verify(archive)
        name = "psu-state-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".zip"
        archive.replace(folder / name)
    prune(folder, keep)
    return latest(folder)


def latest(folder):
    files = sorted(p for p in folder.iterdir() if p.is_file() and NAME.fullmatch(p.name))
    if not files:
        raise ValueError("No completed backups")
    archive = files[-1]
    return {"name": archive.name, "sha256": digest(archive), "bytes": archive.stat().st_size}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    save = commands.add_parser("create")
    save.add_argument("--state", type=Path, default=Path("/var/lib/psu-community"))
    save.add_argument("--output", type=Path, default=Path("/var/backups/psu-community"))
    save.add_argument("--keep", type=int, default=14)
    last = commands.add_parser("latest")
    last.add_argument("--output", type=Path, default=Path("/var/backups/psu-community"))
    check = commands.add_parser("verify")
    check.add_argument("archive", type=Path)
    restore = commands.add_parser("restore")
    restore.add_argument("archive", type=Path)
    restore.add_argument("--destination", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "create":
        result = create(args.state, args.output, args.keep)
    elif args.command == "latest":
        result = latest(args.output)
    elif args.command == "verify":
        result = verify(args.archive)
    else:
        # Refuse existing directories, even empty ones, to protect the live DB.
        verify(args.archive)
        args.destination.mkdir(mode=0o700, parents=False, exist_ok=False)
        result = unpack(args.archive, args.destination)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
