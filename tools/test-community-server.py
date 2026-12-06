"""TLS and two-client integration checks; fixtures contain no disc assets."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import queue
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from psu_network_transport import HELLO, ACCEPTED, exact

TOOLS = Path(__file__).resolve().parent


def request(command, body=b""):
    return struct.pack("<I", len(body) + 8) + struct.pack(">HBB", command, 2, 0) + body


def chat_record(text, channel=0):
    encoded = (text + "\0").encode("utf-16-le")
    body = b"\xff" * 52 + bytes((0, 0, 0, len(encoded) // 2, channel, 0, 0, 0)) + encoded
    return body + bytes((-len(body)) % 4)


class Process:
    def __init__(self, arguments, ready):
        self.lines = []
        self.first = queue.Queue()
        self.process = subprocess.Popen([sys.executable, *map(str, arguments)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

        def drain():
            for line in self.process.stdout:
                self.lines.append(line.rstrip())
                self.first.put(line.rstrip())
            self.first.put(None)

        self.thread = threading.Thread(target=drain, daemon=True)
        self.thread.start()
        try:
            line = self.first.get(timeout=15)
            if line is None or not line.startswith(ready):
                raise AssertionError(f"Process did not become ready: {line}")
            self.port = int(line.split(":")[-1].split()[0])
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=5)
        self.thread.join(timeout=5)
        self.process.stdout.close()


class Peer:
    def __init__(self, settings, bridge_port=None):
        if bridge_port is not None:
            self.socket = socket.create_connection(("127.0.0.1", bridge_port), timeout=5)
        else:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            raw = socket.create_connection((settings["server"], settings["port"]), timeout=5)
            self.socket = context.wrap_socket(raw, server_hostname=settings["server"])
            actual = hashlib.sha256(self.socket.getpeercert(binary_form=True)).hexdigest()
            if actual != settings["certificate_sha256"]:
                self.close()
                raise ValueError("Unexpected test server certificate")
            self.socket.sendall(HELLO + bytes.fromhex(settings["token"]))
            try:
                if exact(self.socket, len(ACCEPTED)) != ACCEPTED:
                    raise ValueError("Invalid authentication response")
            except BaseException:
                self.close()
                raise
        self.fragments = 0
        assert self.receive()[0] == 0x0202

    def close(self):
        self.socket.close()

    def send(self, command, body=b""):
        self.socket.sendall(request(command, body))

    def receive(self):
        assembled = bytearray()
        while True:
            header = exact(self.socket, 8)
            size, = struct.unpack_from("<I", header)
            if not 8 <= size <= 0x4010:
                raise ValueError("Invalid test response length")
            command, = struct.unpack_from(">H", header, 4)
            body = exact(self.socket, size - 8)
            if command == 0:
                continue
            if command != 0x0B03:
                return command, body, header[6]
            total, offset = struct.unpack_from("<II", body)
            assert offset == len(assembled) and total <= 4 * 1024 * 1024
            assembled.extend(body[8:])
            self.fragments += 1
            ack = request(0x0B05)
            # Deliberately split acknowledgements and coalesce another command.
            self.socket.sendall(request(0x080E, bytes(60)) + ack[:3])
            self.socket.sendall(ack[3:])
            if len(assembled) == total:
                return struct.unpack_from(">H", assembled, 4)[0], bytes(assembled[8:]), assembled[6]

    def until(self, wanted):
        for _ in range(40):
            packet = self.receive()
            if packet[0] == wanted:
                return packet
        raise AssertionError(f"Did not receive {wanted:04x}")

    def slots(self):
        self.send(0x0D06, bytes(36))
        return self.until(0x0D03)[1][40:]

    def create(self, name, raw=None):
        data = bytearray(raw or bytes(316))
        data[40:104] = name.encode("utf-16-le").ljust(64, b"\0")
        self.send(0x0D02, data)
        return self.slots()

    def enter(self):
        self.send(0x020B, bytes(44))
        self.until(0x021B)
        self.send(0x021C, bytes(36))
        own = self.until(0x0201)[1]
        self.local_id = struct.unpack_from("<H", own, 36 + 16)[0]
        self.until(0x0236)
        self.area_sequence = 0
        return own

    def travel(self, quest, zone, map_id, entry=0):
        self.area_sequence = (self.area_sequence + 1) & 0xFFFF
        self.send(0x0807, bytes(36) + struct.pack("<I4HI", quest, zone, map_id, entry,
                                                self.area_sequence, 0xFFFFFFFF))
        return self.loaded()

    def loaded(self):
        own = self.until(0x0201)[1]
        self.until(0x0208)
        self.until(0x0236)
        self.move(0)  # Native Xbox sends its entry transform before 0808.
        self.send(0x0808, bytes(40))
        return own

    def move(self, x, y=280.0, z=-1452.0):
        body = bytearray(84)
        # An untrusted sender cannot choose another player's identity.
        body[:44] = b"\xff" * 44
        struct.pack_into("<3f", body, 52, x, y, z)
        self.send(0x0102, body)


def login(settings, bridge_port=None):
    peer = Peer(settings, bridge_port)
    try:
        peer.send(0x0219, bytes(92))
        ticket = peer.until(0x0223)[1][36:44]
        peer.send(0x0217, bytes(36))
        reply = peer.until(0x0216)[1]
        assert struct.unpack_from("<IH", reply, 36) == (0x7F000001, 15020)
        return ticket
    finally:
        peer.close()


def game(settings, bridge_port=None, ticket=None):
    ticket = ticket if ticket is not None else login(settings, bridge_port)
    peer = Peer(settings, bridge_port)
    peer.send(0x020D, bytes(36) + ticket + bytes(8))
    try:
        assert peer.receive()[0] == 0x0D05
    except BaseException:
        peer.close()
        raise
    peer.account = ticket[:4]
    return peer


def fixture(root):
    directory = root / "DATA/Quest"
    directory.mkdir(parents=True)
    quest, zone = b"NMLB" + bytes(60), b"NMLB" + bytes(range(256)) * 287 + bytes(4)
    # Other travel assets are synthetic NMLB-shaped bytes, never game data.
    def afs(filename, entries):
        names_at = 8 + (len(entries) + 1) * 8
        offset = names_at + len(entries) * 48
        rows, names, payload = [], [], []
        for name, blob in entries.items():
            rows.append(struct.pack("<II", offset, len(blob)))
            names.append(name.encode().ljust(48, b"\0"))
            payload.append(blob)
            offset += len(blob)
        data = (b"AFS\0" + struct.pack("<I", len(entries)) + b"".join(rows)
                + struct.pack("<II", names_at, len(entries) * 48) + b"".join(names) + b"".join(payload))
        (directory / filename).write_bytes(data)
    afs("xf_qe_off_extra_lobby01.afs", {"quest_ae.nbl": quest,
        **{f"zone{z:02}_ae.nbl": zone for z in (2, 3, 4, 5, 10)}})
    afs("xf_qe_blank.afs", {"quest_ae.nbl": quest})
    for mission in ("000", "001"):
        afs(f"xf_qe_off_fm_{mission}_0.afs", {"quest_ae.nbl": quest, "zone00_ae.nbl": zone})
    afs("fa_qe_table0000.afs", {"table0000_ae.nbl": quest})


class CommunityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "state"
        fixture(self.root)
        self.paths = [self.root / "alice.json", self.root / "bob.json"]
        for path in self.paths:
            subprocess.run([sys.executable, TOOLS / "run-community-server.py", "--state-dir", self.state,
                            "add-player", "--profile", path], check=True, capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.settings = [json.loads(path.read_text()) for path in self.paths]
        self.start()

    def start(self, capacity=16):
        self.server = Process([TOOLS / "run-community-server.py", "--state-dir", self.state,
                               "serve", "--game-data", self.root, "--port", "0",
                               "--max-players", str(capacity)],
                              "Community server listening on ")
        self.addCleanup(self.server.close)
        for settings, path in zip(self.settings, self.paths):
            settings["port"] = self.server.port
            path.write_text(json.dumps(settings))

    def player(self, index):
        peer = game(self.settings[index])
        self.addCleanup(peer.close)
        return peer

    def add_players(self, count):
        for index in range(len(self.settings), count):
            path = self.root / f"player-{index}.json"
            subprocess.run([sys.executable, TOOLS / "run-community-server.py", "--state-dir", self.state,
                            "add-player", "--profile", path], check=True, capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            settings = json.loads(path.read_text())
            settings["port"] = self.server.port
            self.paths.append(path)
            self.settings.append(settings)

    def test_travel_separates_presence_and_chat_then_rejoins(self):
        alice, bob = self.player(0), self.player(1)
        for peer, name in ((alice, "Alice"), (bob, "Bob")):
            peer.create(name)
            peer.enter()
            peer.move(0)
        alice.until(0x0201)
        bob.until(0x0201)
        own = alice.travel(13001, 2, 3, 1)
        self.assertEqual(struct.unpack_from("<4I", own, 60), (13001, 2, 3, 1))
        bob.until(0x0204)
        alice.move(0)
        alice.send(0x0304, chat_record("Third floor only"))
        alice.until(0x0304)
        # A response on Bob's own session is a fence after Alice's chat.
        bob.send(0x0D06, bytes(36))
        commands = []
        while True:
            cmd = bob.receive()[0]
            if cmd == 0x0D03:
                break
            commands.append(cmd)
        self.assertNotIn(0x0304, commands)
        self.assertNotIn(0x0102, commands)
        own = alice.travel(13001, 2, 4, 0)
        self.assertEqual(struct.unpack_from("<4I", own, 60), (13001, 2, 4, 0))
        bob.until(0x0201)
        alice.until(0x0201)
        # Invalid paths recover in the current area instead of loading data
        # chosen by the network client. Repeated old counters do nothing.
        own = alice.travel(99999, 7, 999, 100)
        self.assertEqual(struct.unpack_from("<3I", own, 60), (13001, 2, 4))
        alice.send(0x0807, bytes(36) + struct.pack("<I4HI", 13001, 2, 3, 1, 1, 0xFFFFFFFF))
        self.assertNotEqual(alice.slots(), bytes(348 * 4))

    def test_counter_mission_entry_and_return_are_private(self):
        alice, bob = self.player(0), self.player(1)
        for peer, name in ((alice, "Alice"), (bob, "Bob")):
            peer.create(name)
            peer.enter()
            peer.move(0)
        alice.until(0x0201)
        bob.until(0x0201)
        crystal = bytes(36) + bytes.fromhex(
            "0000050000006a0424000000ffffffff31000000ffffac1800000000"
            "ffffffffffffffffffffffffffffffffffffffff0000000000000000"
            "010000003100030100000000")

        def no_object_reply(peer):
            peer.send(0x0D06, bytes(36))
            while True:
                command = peer.receive()[0]
                self.assertNotEqual(command, 0x1213)
                if command == 0x0D03:
                    break

        # Re-enter the same quest after leaving to verify per-run state reset.
        for quest, first_map in ((110000, 1130), (110010, 1300), (110000, 1130)):
            work = b"SAVE_RET_DC_00\0\0" + b"\x02\x02" + bytes(6) + struct.pack("<I", 7)
            alice.send(0x0F0A, crystal)
            no_object_reply(alice)
            # A lobby client cannot claim a successful mission scratch write.
            alice.send(0x0D04, bytes(36) + work)
            self.assertEqual(alice.until(0x0D04)[1][54], 0)
            for peer in (alice, bob):
                peer.send(0x0811, bytes(36) + struct.pack("<4HI", 0x9801, 2, 4, 6, 0) + bytes(4))
                party = peer.until(0x1005)[1]
                # The native counter rejects locations for empty party slots.
                # Bob has lobby LID1 but is leader/self in solo party slot0.
                self.assertEqual(len(party), 1740)
                self.assertEqual(party[36:38], bytes(2))
                self.assertEqual(party[56:60], peer.account)
                self.assertEqual(party[138], 0)
                self.assertEqual(struct.unpack_from("<I", party, 224)[0], peer.local_id)
                # A zero judgement starts the native success/results script
                # immediately and locks movement even while the run is active.
                self.assertEqual(party[1252:1256], b"\xff\xff\xff\0")
                self.assertEqual(struct.unpack_from("<12H", party, 1256), (0xFFFF, 0) * 6)
                own = peer.loaded()
                self.assertEqual(struct.unpack_from("<3I", own, 60), (0x7FFFFFFF, 0, 0))
                peer.send(0x170B, bytes(36))
                self.assertEqual(len(peer.until(0x170C)[1]), 36 + 1668)
                peer.send(0x0C05, bytes(40))
                table = peer.until(0x0C06)[1]
                self.assertEqual(table[44:48], b"\x03\x03\x03\0")
                peer.send(0x0C01, bytes(36) + struct.pack("<I", 123456))
                self.assertEqual(peer.until(0x0C02)[1][36], 1)
                peer.send(0x0C01, bytes(36) + struct.pack("<I", quest))
                self.assertEqual(peer.until(0x0C02)[1][36], 0)
                # Captured Xbox mission departure uses sentinel coordinates
                # and a mission sequence, independent of the area's counter.
                peer.area_sequence += 1
                peer.send(0x0807, bytes(36) + struct.pack("<I4HI", quest,
                          0xFFFF, 0xFFFF, 0xFFFF, peer.area_sequence, 0xFFFFFFFF))
                conditions = peer.until(0x1202)[1]
                self.assertEqual(struct.unpack_from("<II", conditions, 36), (0, 16384))
                self.assertEqual(conditions[44:], bytes(16384))
                # Xbox's object manager rejects snapshots other than 384 words.
                self.assertEqual(peer.until(0x1212)[1][36:], bytes(1536))
                own = peer.loaded()
                self.assertEqual(struct.unpack_from("<3I", own, 60), (quest, 0, first_map))
                peer.until(0x0C09)
                peer.move(0, 0, 0)
                peer.send(0x0D04, bytes(36) + work)
                acknowledged = peer.until(0x0D04)[1]
                self.assertEqual(acknowledged[24:28], peer.account)
                self.assertEqual(acknowledged[54], 1)
                self.assertEqual(acknowledged[60:], struct.pack("<I", 7))
            if quest == 110000:
                # A forged state ID/type/group/map cannot activate another
                # object. Only the observed entry crystal is supported yet.
                for offset in (36, 38, 40, 42, 44, 52, 98):
                    forged = bytearray(crystal)
                    forged[offset] ^= 1
                    alice.send(0x0F0A, forged)
                no_object_reply(alice)
                for _ in range(2):
                    alice.send(0x0F0A, b"\xff" * 36 + crystal[36:])
                    activated = alice.until(0x1213)[1]
                    self.assertEqual(activated[24:28], alice.account)
                    self.assertEqual(activated[36:], struct.pack("<HHI", 36, 0, 1))
            else:
                alice.send(0x0F0A, crystal)
                no_object_reply(alice)
            # Never report success for arbitrary persistent story progression.
            alice.send(0x0D04, bytes(36) + b"S13_FLAG_CLR".ljust(16, b"\0") + work[16:])
            self.assertEqual(alice.until(0x0D04)[1][54], 0)
            # Native mission scripts publish conditions and flags. Keep their
            # snapshots private and preserve them when changing blocks.
            condition = struct.pack("<I4hIII", 7, 10, 20, 30, 40, 3, 0, 1)
            alice.send(0x0402, bytes(36) + condition)
            self.assertEqual(alice.until(0x1201)[1][36:], condition)
            for command, reply, flag in ((0x0403, 0x1203, 9), (0x0404, 0x1205, 5119)):
                for mode in (0, 1, 2):
                    update = struct.pack("<II", flag, mode)
                    alice.send(command, bytes(36) + update)
                    self.assertEqual(alice.until(reply)[1][36:], update)
            alice.send(0x0304, chat_record("Private mission"))
            alice.until(0x0304)
            bob.send(0x0D06, bytes(36))
            seen = []
            while True:
                cmd = bob.receive()[0]
                if cmd == 0x0D03:
                    break
                seen.append(cmd)
            self.assertNotIn(0x0304, seen)
            self.assertNotIn(0x0201, seen)
            self.assertFalse({0x1201, 0x1203, 0x1205, 0x1213}.intersection(seen))
            alice.area_sequence += 1
            alice.send(0x0807, bytes(36) + struct.pack("<I4HI", quest, 0, first_map + 1,
                                                    0, alice.area_sequence, 0xFFFFFFFF))
            snapshot = alice.until(0x1202)[1][44:]
            self.assertEqual(snapshot[7 * 16:8 * 16], condition[4:20])
            self.assertEqual(alice.until(0x1204)[1][44:], b"\0\x02" + bytes(30))
            self.assertEqual(alice.until(0x1206)[1][44:], bytes(639) + b"\x80")
            objects = bytearray(1536)
            if quest == 110000:
                struct.pack_into("<I", objects, 36 * 4, 1)
            self.assertEqual(alice.until(0x1212)[1][36:], objects)
            own = alice.loaded()
            self.assertEqual(struct.unpack_from("<3I", own, 60), (quest, 0, first_map + 1))
            # The same request must not be accepted from a different block.
            alice.send(0x0F0A, crystal)
            no_object_reply(alice)
            for peer in (alice, bob):
                if peer is alice:
                    peer.send(0x0C0E, bytes(36))
                else:
                    # Captured native exit uses request2, not load counter5.
                    peer.area_sequence += 1
                    peer.send(0x0807, bytes(36) + struct.pack("<I4HI", quest, 0, 0,
                              0, peer.area_sequence, 0xFFFFFFFF))
                peer.until(0x1006)
                own = peer.loaded()
                self.assertEqual(struct.unpack_from("<4I", own, 60), (13001, 2, 4, 6))
                peer.move(0)
            alice.until(0x0201)
            bob.until(0x0201)

    def test_accounts_persist_independently(self):
        alice, bob = self.player(0), self.player(1)
        self.assertNotEqual(alice.account, bob.account)
        alice_slots = alice.create("Alice")
        self.assertEqual(bob.slots(), bytes(348 * 4))
        bob_slots = bob.create("Bob")
        self.assertEqual(alice.slots(), alice_slots)
        alice.close()
        bob.close()
        self.server.close()
        self.start()
        self.assertEqual(self.player(0).slots(), alice_slots)
        self.assertEqual(self.player(1).slots(), bob_slots)

    def test_native_chat_echo_sender_and_survivor(self):
        alice, bob = self.player(0), self.player(1)
        for peer, name in ((alice, "Alice"), (bob, "Bob")):
            peer.create(name)
            peer.enter()
            peer.move(0)
        alice.until(0x0201)
        bob.until(0x0201)
        alice.send(0x0304, chat_record("Hello, Bob!"))
        for peer in (alice, bob):
            _, body, channel = peer.until(0x0304)
            self.assertEqual(channel, 3)
            self.assertEqual(struct.unpack_from("<H", body)[0], peer.local_id)
            self.assertEqual(body[8:12], alice.account)
            self.assertEqual(body[24:28], peer.account)
            self.assertEqual(body[40:44], alice.account)
            self.assertEqual(body[60:84].decode("utf-16-le"), "Hello, Bob!\0")
        # Captured native physical-keyboard "Hi": count includes alignment
        # padding as well as the terminator. It must not disconnect the player.
        typed = bytes.fromhex(
            "0000000000000000000000000000000000000000bfc8c4f20000000000000006"
            "825fbab40000120003000010000000000000000000000004000000904800690000000000")
        for padding in (bytes(2), b"\xfe\x7f"):
            bob.send(0x0304, typed[:-2] + padding)
            for peer in (alice, bob):
                _, body, channel = peer.until(0x0304)
                self.assertEqual(channel, 3)
                self.assertEqual(body[40:44], bob.account)
                self.assertEqual(body[52:], chat_record("Hi")[52:])
        self.assertNotEqual(bob.slots(), bytes(348 * 4))
        # Malformed UTF-16 terminates only its sender. The survivor can chat.
        broken = bytearray(chat_record("x"))
        broken[60:62] = b"\x00\xd8"
        alice.send(0x0304, broken)
        bob.until(0x0204)
        bob.send(0x0304, chat_record("Still here"))
        self.assertEqual(bob.until(0x0304)[1][40:44], bob.account)

    def test_ticket_cannot_cross_profiles_or_be_replayed(self):
        ticket = login(self.settings[0])
        with self.assertRaises((ConnectionError, OSError)):
            game(self.settings[1], ticket=ticket)
        alice = game(self.settings[0], ticket=ticket)
        alice.close()
        with self.assertRaises((ConnectionError, OSError)):
            game(self.settings[0], ticket=ticket)

    def test_concurrent_load_spawn_movement_and_disconnect(self):
        alice, bob = self.player(0), self.player(1)
        alice.create("Alice")
        bob.create("Bob")
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(peer.enter) for peer in (alice, bob)]
            for future in futures:
                future.result(timeout=8)
        self.assertEqual({alice.local_id, bob.local_id}, {0, 1})
        self.assertGreaterEqual(alice.fragments, 5)
        self.assertGreaterEqual(bob.fragments, 5)
        alice.move(10)
        bob.move(50)
        alice_view, bob_view = alice.until(0x0201)[1], bob.until(0x0201)[1]
        self.assertEqual(alice_view[8:12], bob.account)
        self.assertEqual(bob_view[8:12], alice.account)
        self.assertEqual(alice_view[116:122], "Bob".encode("utf-16-le"))
        self.assertEqual(bob_view[116:126], "Alice".encode("utf-16-le"))
        # Native Xbox clients otherwise create the avatar at (0, -10000, 0).
        # Both the apply-position flag and matching transform area are needed.
        for view, expected_x in ((alice_view, 50), (bob_view, 10)):
            self.assertEqual(view[36 + 18], 1)
            self.assertEqual(struct.unpack_from("<III", view, 36 + 24), (13001, 2, 4))
            self.assertEqual(struct.unpack_from("<III", view, 36 + 64), (13001, 2, 4))
            self.assertEqual(struct.unpack_from("<3f", view, 36 + 44), (expected_x, 280, -1452))
        bob.move(120)
        while True:
            _, body, channel = alice.until(0x0102)
            if struct.unpack_from("<f", body, 52)[0] == 120:
                break
        self.assertEqual(channel, 1)
        self.assertEqual(body[:36], bytes(36))
        self.assertEqual(body[36:40], bob.account)
        self.assertEqual(struct.unpack_from("<I", body, 40)[0], bob.local_id)
        bob.close()
        removed = alice.until(0x0204)[1]
        self.assertEqual(removed[36:40], bob.account)
        self.assertEqual(struct.unpack_from("<I", removed, 40)[0], bob.local_id)
        # The survivor stays usable and receives the returning player's spawn.
        bob = self.player(1)
        bob.enter()
        bob.move(80)
        self.assertEqual(alice.until(0x0201)[1][8:12], bob.account)

    def test_bad_position_disconnects_only_its_sender(self):
        alice, bob = self.player(0), self.player(1)
        for peer, name in ((alice, "Alice"), (bob, "Bob")):
            peer.create(name)
            peer.enter()
            peer.move(20)
        alice.until(0x0201)
        bob.move(float("nan"))
        self.assertEqual(alice.until(0x0204)[1][36:40], bob.account)
        self.assertEqual(alice.slots()[8:18], "Alice".encode("utf-16-le"))

    def test_full_lobby_rejects_extra_player_and_reuses_vacancy(self):
        # Exercise real TLS sessions at the configured capacity. This verifies
        # protocol/account behavior, not native rendering or VPS performance.
        self.add_players(17)
        peers = []
        for index in range(16):
            peer = self.player(index)
            peer.create(f"Player {index}")
            peer.enter()
            peer.move(index)
            peers.append(peer)
        self.assertEqual({peer.local_id for peer in peers}, set(range(16)))
        for peer in peers:
            seen = {peer.until(0x0201)[1][8:12] for _ in range(15)}
            self.assertEqual(seen, {other.account for other in peers if other is not peer})
        extra = self.player(16)
        extra.create("Waiting player")
        with self.assertRaises((ConnectionError, OSError)):
            extra.enter()
        departed = peers.pop()
        departed.close()
        for peer in peers:
            self.assertEqual(peer.until(0x0204)[1][36:40], departed.account)
        extra = self.player(16)
        extra.enter()
        self.assertEqual(extra.local_id, departed.local_id)
        extra.move(99)
        for peer in peers:
            self.assertEqual(peer.until(0x0201)[1][8:12], extra.account)

    def test_100_players_are_isolated_into_native_sized_lobbies(self):
        # Real authenticated TLS sessions verify admission, seven room
        # boundaries and movement fan-out. This is not a sustained load test.
        self.server.close()
        self.start(capacity=100)
        self.add_players(101)
        peers = []
        for index in range(100):
            peer = self.player(index)
            peer.create(f"Player {index}")
            peer.enter()
            peer.move(index)
            self.assertEqual(peer.local_id, index % 16)
            peers.append(peer)
        groups = [peers[offset:offset + 16] for offset in range(0, 100, 16)]
        for group in groups:
            for peer in group:
                expected = {other.account for other in group if other is not peer}
                seen = {peer.until(0x0201)[1][8:12] for _ in expected}
                self.assertEqual(seen, expected)
        extra = self.player(100)
        extra.create("Waiting player")
        with self.assertRaises((ConnectionError, OSError)):
            extra.enter()

        for index, peer in enumerate(peers):
            peer.move(1000 + index)
        for group in groups:
            for peer in group:
                expected = {other.account for other in group if other is not peer}
                seen = set()
                while seen != expected:
                    body = peer.until(0x0102)[1]
                    self.assertIn(body[36:40], expected)
                    x = struct.unpack_from("<f", body, 52)[0]
                    if x >= 1000:
                        sender = peers[int(x) - 1000]
                        self.assertEqual(body[36:40], sender.account)
                        self.assertEqual(struct.unpack_from("<I", body, 40)[0], sender.local_id)
                        seen.add(sender.account)

        departed = groups[-1].pop()
        departed.close()
        for peer in groups[-1]:
            self.assertEqual(peer.until(0x0204)[1][36:40], departed.account)
        # A free slot must not allow an account already in another room to join.
        duplicate = self.player(0)
        with self.assertRaises((ConnectionError, OSError)):
            duplicate.enter()
        extra = self.player(100)
        extra.enter()
        self.assertEqual(extra.local_id, departed.local_id)
        extra.move(5000)
        for peer in groups[-1]:
            self.assertEqual(peer.until(0x0201)[1][8:12], extra.account)
        groups[-1].append(extra)
        for group in groups:
            for peer in group:
                expected = {other.account for other in group if other is not peer}
                # Two round trips also drain posts queued while recv was
                # waiting. Observe every packet to catch cross-room leakage.
                for _ in range(2):
                    peer.send(0x0D06, bytes(36))
                    while True:
                        command, body, _ = peer.receive()
                        if command == 0x0D03:
                            break
                        if command == 0x0201:
                            self.assertIn(body[8:12], expected)
                        elif command in (0x0102, 0x0204):
                            self.assertIn(body[36:40], expected)

    def test_bridge_login_and_invalid_credentials(self):
        bridge = Process([TOOLS / "psu_network_bridge.py", "--profile", self.paths[0], "--port", "0"],
                         "Network bridge listening on ")
        self.addCleanup(bridge.close)
        peer = game(self.settings[0], bridge.port)
        self.addCleanup(peer.close)
        self.assertEqual(peer.slots(), bytes(348 * 4))
        for field in ("token", "certificate_sha256"):
            settings = dict(self.settings[1], **{field: "00" * 32})
            invalid = self.root / (field + ".json")
            invalid.write_text(json.dumps(settings))
            result = subprocess.run([sys.executable, TOOLS / "psu_network_bridge.py",
                                     "--profile", invalid, "--port", "0"],
                                    capture_output=True, text=True, timeout=15,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Network bridge listening", result.stdout)
            self.assertNotIn(settings["token"], result.stdout + result.stderr)
        self.assertEqual(self.player(1).slots(), bytes(348 * 4))


class ChatBoundaryTests(unittest.TestCase):
    def test_room_isolation_limits_and_validation(self):
        from psu_network_lobby import LobbyPool
        class Sink:
            def __init__(self): self.messages = []
            def post(self, messages): self.messages.extend(messages)
        pool = LobbyPool(lambda cmd, body: request(cmd, body), None, 17)
        players = [pool.join(struct.pack("<I", i + 1), bytes(276), Sink()) for i in range(17)]
        for player in players:
            player.ready = True
            player.chat_updated = 100
        sender = players[0]
        with patch("psu_network_lobby.time.monotonic", return_value=100):
            for _ in range(5):
                self.assertTrue(pool.chat(sender, chat_record("Public")))
            self.assertFalse(pool.chat(sender, chat_record("Too fast")))
        for player in players[:16]: self.assertEqual(len(player.outgoing.messages), 5)
        self.assertEqual(players[16].outgoing.messages, [])
        with patch("psu_network_lobby.time.monotonic", return_value=101):
            self.assertTrue(pool.chat(sender, chat_record("Refilled")))
            self.assertFalse(pool.chat(sender, chat_record("Party private", 1)))
            self.assertFalse(pool.chat(sender, chat_record("   ")))
        malformed = [bytes(63), chat_record("Hello")[:-1], chat_record("a\0b"),
                     chat_record("a\0\0"), chat_record("ab\0x"),
                     chat_record("a\nb"), chat_record("a" * 128)]
        no_nul = bytearray(chat_record("x")); no_nul[62:64] = b"x\0"; malformed.append(no_nul)
        for body in malformed:
            with self.subTest(size=len(body)), self.assertRaises(ValueError):
                pool.chat(sender, body)
        self.assertEqual(len(sender.outgoing.messages), 6)
        self.assertEqual(players[16].outgoing.messages, [])
        sender.ready = False
        self.assertFalse(pool.chat(sender, chat_record("Loading")))
        pool.leave(sender)
        self.assertFalse(pool.chat(sender, chat_record("Left")))


if __name__ == "__main__":
    unittest.main()
