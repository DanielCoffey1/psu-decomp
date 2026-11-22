"""Run a built Windows launcher against disposable TLS accounts and characters."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest

spec = importlib.util.spec_from_file_location("community_tests", Path(__file__).with_name("test-community-server.py"))
community = importlib.util.module_from_spec(spec)
spec.loader.exec_module(community)
EXE = Path(sys.argv.pop(1)).resolve()


class LauncherTests(unittest.TestCase):
    setUp = community.CommunityTests.setUp
    start = community.CommunityTests.start

    def test_pinned_transport_character_roundtrip_and_bad_credentials(self):
        ready = self.root / "ready.json"
        process = subprocess.Popen([EXE, "--bridge", self.paths[0], ready])
        self.addCleanup(lambda: process.wait(timeout=5) if process.poll() is not None else (process.terminate(), process.wait(timeout=5)))
        deadline = time.monotonic() + 20
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        status = json.loads(ready.read_text())
        self.assertTrue(status["ok"])
        peer = community.game(self.settings[0], bridge_port=status["port"])
        try:
            saved = peer.create("Launcher test")
            self.assertNotEqual(saved, bytes(348 * 4))
            peer.enter()
        finally:
            peer.close()
        again = community.game(self.settings[0], bridge_port=status["port"])
        try:
            self.assertEqual(again.slots(), saved)
        finally:
            again.close()
        for field in ("certificate_sha256", "token"):
            settings = dict(self.settings[0]); settings[field] = "00" * 32
            path = self.root / (field + ".json"); path.write_text(json.dumps(settings))
            output = self.root / (field + "-result.json")
            check = subprocess.run([EXE, "--check", path, output], timeout=25)
            self.assertEqual(check.returncode, 1)
            self.assertFalse(json.loads(output.read_text())["ok"])


if __name__ == "__main__":
    unittest.main()
