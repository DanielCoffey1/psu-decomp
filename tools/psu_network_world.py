"""Experimental Xbox lobby records, using archives from the user's own disc.

World archives stay on the host and come from its owner's extracted disc.
Character statistics are still placeholders; combat is not implemented.
"""

from pathlib import Path
from dataclasses import dataclass
import struct

QUEST_ID = 13001  # quest.ynr main block +8 in this disc's Extra lobby archive.
COUNTER_QUEST = 0x7FFFFFFF
MISSIONS = {
    110000: ("xf_qe_off_fm_000_0.afs", 1130),
    110010: ("xf_qe_off_fm_001_0.afs", 1300),
}


@dataclass(frozen=True)
class Area:
    quest: int = QUEST_ID
    zone: int = 2
    map: int = 4


# Destination triples from this Xbox disc's Extra lobby quest.ynr link table.
# Room ownership and scripted counter destinations are handled separately.
LOBBY_LINKS = {
    (2, 1): ((2, 2, 0), (2, 2, 1)),
    (2, 2): ((2, 1, 1), (2, 1, 2), (2, 3, 0), (2, 100, 0), (2, 100, 1), (2, 100, 2), (2, 101, 0), (2, 101, 1), (2, 101, 2)),
    (2, 3): ((2, 2, 2), (2, 4, 0), (2, 102, 0), (2, 102, 1), (2, 102, 2), (2, 103, 0)),
    (2, 4): ((2, 3, 1), (2, 5, 0), (10, 900, 0)),
    (2, 5): ((2, 4, 1),),
    (2, 100): ((2, 2, 6), (2, 2, 7), (2, 2, 8)),
    (2, 101): ((2, 2, 3), (2, 2, 4), (2, 2, 5)),
    (2, 102): ((2, 3, 2), (2, 3, 3), (2, 3, 4)),
    (2, 103): ((2, 3, 5),),
    (3, 1): ((3, 2, 0), (3, 3, 0), (10, 900, 0)),
    (3, 2): ((3, 1, 1), (3, 100, 0), (3, 100, 1), (3, 100, 2), (3, 200, 0)),
    (3, 3): ((3, 1, 2), (3, 4, 0)),
    (3, 4): ((3, 3, 1),),
    (3, 100): ((3, 2, 1), (3, 2, 2), (3, 2, 3)),
    (3, 200): ((3, 2, 4),),
    (4, 1): ((4, 3, 0), (4, 100, 0), (4, 100, 1), (4, 100, 2), (4, 200, 0), (10, 900, 0)),
    (4, 3): ((4, 1, 1),),
    (4, 100): ((4, 1, 3), (4, 1, 4), (4, 1, 5)),
    (4, 200): ((4, 1, 2),),
    (5, 1): ((5, 2, 0), (5, 100, 0), (5, 100, 1), (5, 100, 2), (5, 101, 0), (5, 102, 0), (5, 200, 0), (10, 900, 0)),
    (5, 2): ((5, 1, 1),),
    (5, 100): ((5, 1, 5), (5, 1, 6), (5, 1, 7)),
    (5, 101): ((5, 1, 3),),
    (5, 200): ((5, 1, 4),),
    (10, 900): ((2, 4, 0), (3, 1, 0), (4, 1, 0), (5, 1, 0)),
}


def read_lobby_archive(path):
    """Read two named entries without extracting or redistributing disc assets."""
    blobs = read_archive(path, {b"quest_ae.nbl", b"zone02_ae.nbl"})
    return blobs[b"quest_ae.nbl"], blobs[b"zone02_ae.nbl"]


def read_archive(path, wanted):
    """Bounded, named AFS reads; callers never supply a path from the network."""
    blobs = {}
    with path.open("rb") as archive:
        archive.seek(0, 2)
        size = archive.tell()

        def read(offset, length):
            if offset < 0 or length < 0 or offset + length > size:
                raise ValueError("Lobby AFS entry is outside the archive")
            archive.seek(offset)
            data = archive.read(length)
            if len(data) != length:
                raise ValueError("Truncated lobby AFS")
            return data

        magic, count = struct.unpack("<4sI", read(0, 8))
        if magic != b"AFS\0" or not 1 <= count <= 4096:
            raise ValueError("Invalid lobby AFS header")
        table = read(8, (count + 1) * 8)
        names, names_size = struct.unpack_from("<II", table, count * 8)
        if names_size < count * 48:
            raise ValueError("Missing lobby AFS names")
        directory = read(names, count * 48)
        for index in range(count):
            name = directory[index * 48:index * 48 + 32].split(b"\0", 1)[0]
            if name not in wanted:
                continue
            offset, length = struct.unpack_from("<II", table, index * 8)
            if name in blobs or not 32 <= length <= 4 * 1024 * 1024 or length % 4:
                raise ValueError("Invalid or duplicate lobby archive member")
            blob = read(offset, length)
            if blob[:4] != b"NMLB":
                raise ValueError("Lobby requires Xbox NMLB archives")
            blobs[name] = blob
    if blobs.keys() != wanted:
        raise ValueError("AFS is missing a required English archive member")
    return blobs


class WorldData:
    def __init__(self, game_data):
        self.directory = Path(game_data) / "DATA" / "Quest"
        self.archive = self.directory / "xf_qe_off_extra_lobby01.afs"
        self.quest, self.zone = read_lobby_archive(self.archive)
        self.zones = {(QUEST_ID, 2): self.zone}
        self.quests = {QUEST_ID: self.quest}

    def quest_data(self, quest):
        if quest not in self.quests:
            if quest == COUNTER_QUEST:
                filename = "xf_qe_blank.afs"
            elif quest in MISSIONS:
                filename = MISSIONS[quest][0]
            else:
                raise ValueError("Unsupported world quest")
            self.quests[quest] = read_archive(self.directory / filename, {b"quest_ae.nbl"})[b"quest_ae.nbl"]
        return self.quests[quest]

    def zone_data(self, area):
        key = (area.quest, area.zone)
        if area.quest == COUNTER_QUEST and area.zone == 0:
            return bytes(2000)
        if area.quest == QUEST_ID and area.zone in (2, 3, 4, 5, 10):
            archive = self.archive
        elif area.quest in MISSIONS and area.zone == 0:
            archive = self.directory / MISSIONS[area.quest][0]
        else:
            raise ValueError("Unsupported world zone")
        if key not in self.zones:
            name = f"zone{area.zone:02}_ae.nbl".encode("ascii")
            self.zones[key] = read_archive(archive, {name})[name]
        return self.zones[key]

    def counter_table(self):
        return read_archive(self.directory / "fa_qe_table0000.afs", {b"table0000_ae.nbl"})[b"table0000_ae.nbl"]

    def destination(self, current, quest, zone, map_id, entry):
        if (quest == current.quest == QUEST_ID
                and (zone, map_id, entry) in LOBBY_LINKS.get((current.zone, current.map), ())):
            target = Area(quest, zone, map_id)
            self.zone_data(target)  # Validate availability before changing state.
            return target, entry
        return current, 0

    @staticmethod
    def user(account, character, local_id=0, position=(0.0, 280.0, -1452.0), direction=0,
             area=Area(), entry=0):
        location = bytearray(80)
        location[:4] = b"\x00\x00\x12\x00"
        location[4:8] = account
        struct.pack_into("<H", location, 16, local_id)
        # Xbox 82165580/82165BE0 only apply the transform when this flag is set.
        location[18] = int(position is not None)
        # The player's quest must match quest.ynr or the client's area check
        # hides the avatar and prevents control after an otherwise valid load.
        struct.pack_into("<IIII", location, 24, area.quest, area.zone, area.map, entry)
        location[40] = 1
        struct.pack_into("<H3f", location, 42, direction, *(position or (0, 0, 0)))
        # 82235A48 rejects a transform whose embedded area differs from the
        # player's area above, leaving remote avatars at (0, -10000, 0).
        struct.pack_into("<III", location, 64, area.quest, area.zone, area.map)

        status = bytearray(356)
        struct.pack_into("<III8H", status, 0, 100, 0, 100, *([10] * 8))
        # Xbox's 82217770/82170AA0 converters place level at +40, stats at
        # +44 and current/max HP at +60/+64 (four bytes before the PS2 layout).
        struct.pack_into("<I8HII", status, 40, 1, *([10] * 8), 100, 100)
        for offset in (236, 248, 260, 272, 284, 308):
            struct.pack_into("<f", status, offset, 1.0)
        return bytes(location) + character + status

    def lobby(self, account, character, head, local_id=0):
        """Enter the disc's Extra Mode Colony lobby (quest 13001, zone 2)."""
        return self.load(account, character, head, local_id, initial=True)

    def load(self, account, character, head, local_id=0, area=Area(), entry=0,
             counter=1, previous=None, initial=False):
        header = head(account, local_id)
        account_marker = b"\x00\x01\x13\x00" + account + bytes(8)
        about = struct.pack("<HH", local_id, 0) + b"\x00\x00\x12\x00" + account + bytes(8) + account_marker
        user = self.user(account, character, local_id,
                         (0.0, 280.0, -1452.0) if initial else None, area=area, entry=entry)
        zone = self.zone_data(area)
        quest = self.quest_data(area.quest)
        zone_change = previous is None or (previous.quest, previous.zone) != (area.quest, area.zone)

        sequence = [
            (0x0C00, header + struct.pack("<I", area.quest) + b"\xff" * 128),
            (0x020E, b"\xff\xff" + bytes(34) + struct.pack("<I", len(quest))
             + quest + bytes(4)),
            (0x0A05, header),
            (0x0111, struct.pack("<H", local_id) + bytes(6) + account + bytes(8) + account_marker + account
             + struct.pack("<III", local_id, 6, 0)),
            (0x010D, header + struct.pack("<II", 1, 0) + b"\x00\x00\x03\x00\xff\xff\x00\x00"
             + bytes(4) + account + bytes(24) + account + struct.pack("<II", local_id, 0xFFFFFFFF)
             + user[80:] + bytes(4)),
            (0x0200, header + struct.pack("<HHII", local_id, area.zone, 1, 0xFFFFFFFF)
             + b"\x00\x04\x00\x00" + bytes(20) + b"\x00\x14\x00\x00" + b"\xff" * 8),
            (0x020F, b"\xff\xff" + bytes(34) + b"\x00\xff\x00\x00"
             + struct.pack("<I", len(zone)) + zone),
            (0x0205, header + struct.pack("<IIIIIHBB", 0xFFFFFFFF, area.zone, area.map, entry, counter, local_id, 0, 0)),
            (0x1212, head(account) + bytes(384 * 4)),
            (0x0201, about + user + bytes(80)),
            (0x0A06, struct.pack("<H", local_id) + bytes(6) + account + bytes(8) + account_marker + b"\xff" * 240),
            (0x0208, header + struct.pack("<I", counter + 1)),
            (0x0236, header),
        ]
        if area.quest != QUEST_ID:
            variant = bytes.fromhex("06000500 01000000 00000000 00000000 00040000 00010000 00140000")
            sequence = [(cmd, header + struct.pack("<HHII", local_id, area.zone, 1, 0xFFFFFFFF)
                         + variant + b"\xff" * 8 if cmd == 0x0200 else body) for cmd, body in sequence]
            sequence.insert(-2, (0x0215, header + struct.pack("<I", local_id)))
        if previous is not None and previous.quest == area.quest:
            sequence = [(cmd, body) for cmd, body in sequence if cmd not in (0x0C00, 0x020E)]
        if not zone_change:
            sequence = [(cmd, body) for cmd, body in sequence
                        if cmd in (0x0205, 0x0201, 0x0208, 0x0236)]
        if not initial:
            location = (b"\xff\xff\xff\xbf" + bytes(16) + b"\x00\x01\x13\x00"
                        + account[::-1] + bytes(8) + struct.pack("<BBHHHI", 1, 0, area.zone, area.map, entry, area.quest)
                        + "dammy".encode("utf-16-le").ljust(64, b"\0") + bytes(4) + b"\xff" * 4 + bytes(4))
            at = next(i for i, (cmd, _) in enumerate(sequence) if cmd == 0x0205) + 1
            sequence.insert(at, (0x100E, location))
        return sequence
