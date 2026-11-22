"""Exercise live-WAL recovery and refuse damaged or unsafe backup archives."""
import importlib.util
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import zipfile


def module(name, file):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


backup = module("backup", "community-backup.py")
server = module("server", "run-community-server.py")


class BackupTests(unittest.TestCase):
    def test_live_wal_restore_and_corruption(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = root / "live"
            db = server.database(state)
            try:
                server.create_certificate(state)
                with db:
                    db.execute("INSERT INTO accounts VALUES (?, ?)", (0x10000002, bytes(range(32))))
                    db.execute("INSERT INTO player_characters VALUES (?, ?, ?)", (b"test", 0, b"saved-character"))
                self.assertTrue((state / "characters.sqlite3-wal").stat().st_size > 0)
                metadata = backup.create(state, root / "backups")
                archive = root / "backups" / metadata["name"]
                restored = root / "restored"
                restored.mkdir()
                result = backup.unpack(archive, restored)
                self.assertEqual(result["counts"], {"accounts": 1, "player_characters": 1})
                with closing(sqlite3.connect(restored / "characters.sqlite3")) as recovered:
                    self.assertEqual(recovered.execute("SELECT raw FROM player_characters").fetchone()[0], b"saved-character")
                    self.assertEqual(recovered.execute("SELECT token_hash FROM accounts").fetchone()[0], bytes(range(32)))
                self.assertEqual((restored / "server.key").read_bytes(), (state / "server.key").read_bytes())
                with self.assertRaises(FileExistsError):
                    backup.unpack(archive, restored)
                with zipfile.ZipFile(archive) as source:
                    data = {name: source.read(name) for name in source.namelist()}
                data["characters.sqlite3"] += b"corruption"
                damaged = root / "damaged.zip"
                with zipfile.ZipFile(damaged, "w") as output:
                    for name, content in data.items():
                        output.writestr(name, content)
                with self.assertRaisesRegex(ValueError, "checksum"):
                    backup.verify(damaged)
                with zipfile.ZipFile(damaged, "a") as output:
                    output.writestr("../outside", "bad")
                with self.assertRaisesRegex(ValueError, "contents"):
                    backup.verify(damaged)
                self.assertFalse((root / "outside").exists())
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
