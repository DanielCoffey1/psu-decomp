"""Session-owned area and initial solo-mission entry protocol.

Only the Colony's first counter and its two disc missions are offered. This is
an entry/return milestone: authoritative combat, rewards and parties come later.
"""

import struct
from functools import cached_property

from psu_network_world import Area, COUNTER_QUEST, MISSIONS, QUEST_ID


class Travel:
    def __init__(self, world, lobby, player, frame, head, log):
        self.world, self.lobby, self.player = world, lobby, player
        self.frame, self.head, self.log = frame, head, log
        self.origin = None
        self.counter = None
        self.accepted = None
        self.start_pending = False
        self.last_travel_sequence = None
        self.flags_a = bytearray(640)
        self.flags_b = bytearray(32)
        self.conditions = bytearray(1024 * 16)
        self.mission_work = {}

    @cached_property
    def object_states(self):
        # Allocate the mission snapshot only when needed. Xbox 823D3430 /
        # 823D3410 owns 384 words and accepts exactly 1536 snapshot bytes.
        return bytearray(384 * 4)

    def header(self, local_id=None):
        return self.head(self.player.account, self.player.local_id if local_id is None else local_id)

    def send(self, replies):
        self.player.outgoing.post([self.frame(cmd, body) for cmd, body in replies])

    def load(self, area, entry=0, extra=()):
        p = self.player
        replies = self.world.load(p.account, p.character, self.head, p.local_id, area, entry,
                                  p.area_counter + 1, p.area)
        if area.quest in MISSIONS and self.accepted == area.quest:
            replies = [(cmd, body) for cmd, body in replies if cmd != 0x1212]
            at = next(i for i, (cmd, _) in enumerate(replies) if cmd == 0x100E) + 1
            replies[at:at] = self.mission_snapshot()
        if not self.lobby.travel(p, area, entry, p.account if area.quest != QUEST_ID else b""):
            return False
        self.send([*extra, *replies])
        self.log(f"Loading area {area.quest}/{area.zone}/{area.map} entry {entry}", flush=True)
        return True

    def return_to_lobby(self, event=None):
        if self.origin is None:
            return
        extra = [] if event is None else [(0x1006, self.header() + bytes((event, 0, 0, 0)))]
        if self.load(*self.origin, extra=extra):
            self.counter = None
            self.start_pending = False
            if event is not None:
                self.accepted = None

    def handle(self, command, body):
        p = self.player
        if command == 0x0808:
            if len(body) != 40:
                raise ValueError("Invalid area loaded record")
            self.lobby.loaded(p)
            if self.start_pending:
                self.start_pending = False
                self.send([(0x0C09, self.header() + bytes(8))])
            return
        if command == 0x0807:
            self.area_change(body)
        elif command == 0x0811:
            self.enter_counter(body)
        elif command == 0x0812 and self.counter is not None and not p.loading:
            self.return_to_lobby()
        elif command == 0x170B and self.counter is not None:
            # Xbox 82210FD8/8238CE80: 128 points, 32 rectangles, then a flag.
            locations = (b'\xff' + bytes(7)) * 128 + (b'\xff' + bytes(19)) * 32 + bytes(4)
            self.send([(0x170C, self.header(0xFFFF) + locations)])
        elif command in (0x1710, 0x0C05, 0x0C0F) and self.counter is not None:
            if len(body) != 40:
                raise ValueError("Invalid counter request")
            if command == 0x1710:
                self.send([(0x1711, self.header(0) + b"\xff\0\0\0")])
            elif struct.unpack_from("<I", body, 36)[0] == self.counter:
                # One group followed by the two quests; 3 = selectable.
                options = b"\x03\x03\x03\0"
                prefix = self.header(0xFFFF) + struct.pack("<BBH", 1, 0, 3)
                if command == 0x0C05:
                    table = self.world.counter_table()
                    self.send([(0x0C06, prefix + struct.pack("<I", len(table)) + options + table)])
                else:
                    self.send([(0x0C10, prefix + options)])
        elif command == 0x0C01:
            self.accept(body)
        elif command == 0x0C0E and self.accepted is not None and not p.loading:
            self.return_to_lobby(12)
        elif command in (0x0403, 0x0404):
            self.flag_update(command, body)
        elif command == 0x0402:
            self.condition_update(body)
        elif command == 0x0D04:
            self.work_update(body)
        elif command == 0x0F0A:
            self.object_update(body)

    def object_update(self, body):
        if len(body) != 104:
            raise ValueError("Invalid mission object interaction")
        p = self.player
        if p.loading or p.area != Area(110000, 0, 1130) or self.accepted != p.area.quest:
            return
        # The entry crystal observed on this Xbox disc: map index, group,
        # object, map ID, state ID. Never use a client-supplied state ID alone.
        if (struct.unpack_from("<4HI", body, 36) != (0, 5, 0, 1130, 36)
                or struct.unpack_from("<I", body, 52)[0] != 49
                or body[98] != 3):
            return
        # Xbox 82395660/82395608 applies 1213's state to the object manager.
        # Activation is idempotent and belongs only to this accepted run.
        state = struct.unpack_from("<I", self.object_states, 36 * 4)[0] | 1
        struct.pack_into("<I", self.object_states, 36 * 4, state)
        self.send([(0x1213, self.header() + struct.pack("<HHI", 36, 0, state))])

    def work_update(self, body):
        if len(body) != 64:
            raise ValueError("Invalid character work update")
        p = self.player
        reply = bytearray(self.header() + body[36:])
        reply[54] = 0
        # The disc mission's start script writes this scratch value and waits
        # for acknowledgement. Xbox 82217038 / 8220DBA0 reads status at frame62.
        # Support only that observed integer write in this active solo run;
        # persistent story flags and other character work are not implemented.
        if (not p.loading and p.area.quest in MISSIONS and self.accepted == p.area.quest
                and body[36:52] == b"SAVE_RET_DC_00\0\0"
                and body[52:54] == b"\x02\x02"):
            self.mission_work["SAVE_RET_DC_00"] = struct.unpack_from("<I", body, 60)[0]
            reply[54] = 1
        self.send([(0x0D04, bytes(reply))])

    def mission_snapshot(self):
        # Xbox 8218FFC8 marks conditions ready for a complete 1024-record
        # snapshot. Initialize before the scene starts publishing changes.
        return [(0x1202, self.header() + struct.pack("<II", 0, len(self.conditions)) + self.conditions),
                (0x1204, self.header() + struct.pack("<II", 0, 32) + self.flags_b),
                (0x1206, self.header() + struct.pack("<II", 0, 640) + self.flags_a),
                (0x1212, self.header() + self.object_states)]

    def condition_update(self, body):
        if len(body) != 60:
            raise ValueError("Invalid mission condition update")
        p = self.player
        if p.loading or p.area.quest not in MISSIONS or self.accepted != p.area.quest:
            return
        condition = struct.unpack_from("<I", body, 36)[0]
        if condition >= 1024:
            raise ValueError("Invalid mission condition")
        self.conditions[condition * 16:(condition + 1) * 16] = body[40:56]
        self.send([(0x1201, self.header() + body[36:60])])

    def flag_update(self, command, body):
        if len(body) != 44:
            raise ValueError("Invalid mission flag update")
        p = self.player
        if p.loading or p.area.quest not in MISSIONS or self.accepted != p.area.quest:
            return
        flag, mode = struct.unpack_from("<II", body, 36)
        flags = self.flags_b if command == 0x0403 else self.flags_a
        if flag >= len(flags) * 8 or mode not in (0, 1, 2):
            raise ValueError("Invalid mission flag")
        index, bit = flag // 8, 1 << (flag % 8)
        if mode == 0:
            flags[index] |= bit
        elif mode == 1:
            flags[index] &= ~bit
        else:
            flags[index] ^= bit
        # This solo instance has no other recipients and grants no rewards.
        self.send([(0x1203 if command == 0x0403 else 0x1205,
                    self.header() + struct.pack("<II", flag, mode))])

    def area_change(self, body):
        if len(body) != 52:
            raise ValueError("Invalid area travel request")
        p = self.player
        quest, zone, map_id, entry, counter, party = struct.unpack_from("<I4HI", body, 36)
        self.log(f"Travel requested {quest}/{zone}/{map_id} entry {entry}, counter {counter}, party {party:08x}", flush=True)
        if p.loading:
            return
        # 0807 carries the client's request sequence, independent of the two
        # counters we send in 0205/0208. Native departure1 is followed by exit2
        # even though the mission was loaded with counters5/6.
        if self.last_travel_sequence is not None:
            delta = (counter - self.last_travel_sequence) & 0xFFFF
            if delta == 0 or delta >= 0x8000:
                return
        self.last_travel_sequence = counter
        # Mission departure uses sentinel coordinates.
        # Authorize it against the quest accepted in this private counter.
        if (self.counter == 0 and self.accepted == quest and party == 0xFFFFFFFF
                and (zone, map_id, entry) == (0xFFFF, 0xFFFF, 0xFFFF)):
            if self.load(Area(quest, 0, MISSIONS[quest][1])):
                self.counter = None
                self.start_pending = True
            return
        if party != 0xFFFFFFFF:
            self.load(p.area, 0)
            return
        if p.area.quest in MISSIONS:
            first = MISSIONS[p.area.quest][1]
            # The first two missions each contain three connected blocks.
            links = {first: ((first + 1, 0),),
                     first + 1: ((first, 1), (first + 2, 0)),
                     first + 2: ((first + 1, 1),)}
            if quest != p.area.quest or map_id == 0:
                self.return_to_lobby(10)
            elif zone == 0 and (map_id, entry) in links.get(p.area.map, ()):
                self.load(Area(quest, zone, map_id), entry)
            else:
                self.load(p.area, 0)
            return
        if p.area.quest == COUNTER_QUEST:
            self.return_to_lobby()
            return
        area, entry = self.world.destination(p.area, quest, zone, map_id, entry)
        self.load(area, entry)

    def enter_counter(self, body):
        if len(body) != 52:
            raise ValueError("Invalid counter entry request")
        p = self.player
        kind, zone, map_id, entry, counter = struct.unpack_from("<HHHHI", body, 36)
        self.log(f"Counter requested {counter} from {zone}/{map_id}/{entry}, type {kind}", flush=True)
        self.log(f"Counter entry position {p.position}", flush=True)
        if p.loading or p.area.quest != QUEST_ID:
            return
        # Counter 0 belongs to the Colony's fourth floor. Never trust the
        # caller's claimed origin or let a request create an arbitrary quest.
        if counter != 0 or (p.area.zone, p.area.map) != (2, 4) or (zone, map_id, entry) != (2, 4, 6):
            self.load(p.area, 0)
            return
        self.world.counter_table()
        for quest in MISSIONS:
            self.world.quest_data(quest)
            self.world.zone_data(Area(quest, 0, MISSIONS[quest][1]))
        area = Area(COUNTER_QUEST, 0, 0)
        seq = self.world.load(p.account, p.character, self.head, p.local_id, area, 0,
                              p.area_counter + 1, p.area)
        replies = [self.frame(0x1005, self.solo_party(counter))]
        for cmd, data in seq:
            if cmd == 0x0111:
                continue
            if cmd == 0x100E:
                data = data[:48] + "Counter".encode("utf-16-le").ljust(64, b"\0") + struct.pack("<III", 0, counter, 1)
                replies.append(self.frame(cmd, data))
                host = self.frame(0x0215, self.header() + bytes(4))
                replies.extend([host, host, self.frame(0x020C, b"\xff\xff" + bytes(34), channel=2)])
                empty_header = self.header(0xFFFF)
                replies.extend([
                    self.frame(0x1202, empty_header + struct.pack("<6I", 0, 16, 0, 0, 20, 0)),
                    self.frame(0x1204, self.header() + struct.pack("<II", 0, 32) + bytes(32)),
                    self.frame(0x1206, empty_header + struct.pack("<II", 0, 640) + bytes(640)),
                    self.frame(0x1207, empty_header + (b"\xff" * 20 + bytes(28)
                               + bytes.fromhex("0000ffff ff000000 64000a00")) * 6),
                ])
            elif cmd != 0x0215:
                replies.append(self.frame(cmd, data))
        self.origin = (p.area, entry)
        if self.lobby.travel(p, area, 0, p.account):
            self.counter, self.accepted = counter, None
            p.outgoing.post(replies)

    def solo_party(self, counter):
        """Initialize the native party slot before publishing its location.

        Xbox 82208BA8 consumes six 192-byte members and the complete 1748-byte
        frame. 82207FF8 ignores counter locations belonging to an empty slot.
        A solo instance always uses party slot zero, independently of lobby LID.
        """
        p = self.player
        body = bytearray(1740)
        body[:36] = self.header()
        body[36:40] = bytes((0, 0, 1, 0))  # leader, self, party enabled
        struct.pack_into("<I", body, 44, 0xFFFFFFFF)
        member = memoryview(body)[52:244]
        member[:4] = b"\x00\x01\x12\x00"
        member[4:8] = p.account
        member[16:80] = p.character[:64]
        struct.pack_into("<HH4BHH", member, 80, 1, 0xFFFF, 1, 1, 0, 1, 0xFFFF, 0)
        member[92:156] = "Counter".encode("utf-16-le").ljust(64, b"\0")
        struct.pack_into("<6IB3xII", member, 156, COUNTER_QUEST, 0, 0, 0,
                         p.local_id, counter, 1, 100, 100)
        # 82208BA8 copies this 44-byte mission state into the world. Zero is
        # a successful judgement, so an unused party must use the native
        # 82308298 / 823044D8 sentinels until a result actually exists.
        mission = memoryview(body)[1236:1280]
        mission[16:19] = b"\xff\xff\xff"  # step, judgement, rank
        for slot in range(6):
            struct.pack_into("<H", mission, 20 + slot * 4, 0xFFFF)
        return bytes(body)

    def accept(self, body):
        if len(body) != 40:
            raise ValueError("Invalid mission selection")
        quest = struct.unpack_from("<I", body, 36)[0]
        header = self.header(0xFFFF)
        if self.counter != 0 or self.player.area.quest != COUNTER_QUEST or quest not in MISSIONS:
            self.send([(0x0C02, header + b"\x01\0\0\0")])
            return
        nbl = self.world.quest_data(quest)
        self.accepted = quest
        self.flags_a = bytearray(640)
        self.flags_b = bytearray(32)
        self.conditions = bytearray(1024 * 16)
        self.mission_work = {}
        self.object_states = bytearray(384 * 4)
        self.send([(0x1020, header),
                   (0x1015, header + struct.pack("<IIII", quest, 0x101, quest, len(nbl)) + nbl),
                   (0x0C02, header + bytes(4))])
