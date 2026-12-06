"""Small shared Colony lobby; all socket writes stay on their owning session."""

from dataclasses import dataclass, field
import math
import struct
import threading
import time
import unicodedata

from psu_network_world import Area, WorldData


@dataclass
class Player:
    account: bytes
    character: bytes
    local_id: int
    outgoing: object
    ready: bool = False
    area: Area = field(default_factory=Area)
    entry: int = 0
    area_counter: int = 2
    loading: bool = False
    pending_position: bytes | None = None
    instance: bytes = b""
    position: tuple = (0.0, 280.0, -1452.0)
    direction: int = 0
    chat_credit: float = 5.0
    chat_updated: float = field(default_factory=time.monotonic)

    def user(self):
        return WorldData.user(self.account, self.character, self.local_id, self.position, self.direction,
                              self.area, self.entry)


class Lobby:
    def __init__(self, frame, head, capacity=16):
        self.frame, self.head = frame, head
        self.capacity = capacity
        self.lock = threading.Lock()
        self.players = {}

    def join(self, account, character, outgoing):
        with self.lock:
            if account in self.players:
                raise ValueError("This player is already in the lobby")
            used = {player.local_id for player in self.players.values()}
            local_id = next((i for i in range(self.capacity) if i not in used), None)
            if local_id is None:
                raise ValueError("The development lobby is full")
            player = Player(account, character, local_id, outgoing)
            self.players[account] = player
            return player

    @staticmethod
    def about(recipient, player):
        return (struct.pack("<HH", recipient.local_id, 0) + b"\x00\x00\x12\x00"
                + player.account + bytes(8) + b"\x00\x01\x13\x00" + recipient.account + bytes(8))

    def spawn(self, recipient, player):
        header = self.head(recipient.account, recipient.local_id)
        marker = b"\x00\x01\x13\x00" + recipient.account + bytes(8)
        data = player.user()
        return [self.frame(cmd, body) for cmd, body in [
            (0x0111, struct.pack("<H", recipient.local_id) + bytes(6) + player.account
             + bytes(8) + marker + player.account + struct.pack("<III", player.local_id, 6, 0)),
            (0x010D, header + struct.pack("<II", 1, 0) + b"\x00\x00\x03\x00\xff\xff\x00\x00"
             + bytes(4) + player.account + bytes(24) + player.account
             + struct.pack("<II", player.local_id, 0xFFFFFFFF) + data[80:]),
            (0x0205, header + struct.pack("<IIIIIHBB", 0xFFFFFFFF, player.area.zone, player.area.map,
                                         player.entry, player.area_counter - 1, player.local_id, 0, 0)),
            (0x0203, header + player.account + struct.pack("<I", player.local_id)),
            (0x0201, self.about(recipient, player) + data + bytes(80)),
        ]]

    @staticmethod
    def visible(left, right):
        return left.area == right.area and left.instance == right.instance

    def despawn(self, recipient, player):
        body = self.about(recipient, player) + player.account + struct.pack("<II", player.local_id, 100)
        return self.frame(0x0204, body)

    def travel(self, player, area, entry, instance=b""):
        """Hide old presence before queuing a load; retain the community slot."""
        with self.lock:
            if self.players.get(player.account) is not player or player.loading:
                return False
            for other in self.players.values():
                if other is not player and other.ready and player.ready and self.visible(player, other):
                    other.outgoing.post([self.despawn(other, player)])
                    player.outgoing.post([self.despawn(player, other)])
            player.ready = False
            player.loading = True
            player.pending_position = None
            player.area, player.entry, player.instance = area, entry, instance
            player.position = (0, 0, 0)
            player.direction = 0
            player.area_counter += 2
            return True

    def loaded(self, player):
        pending = None
        with self.lock:
            if self.players.get(player.account) is player:
                player.loading = False
                pending, player.pending_position = player.pending_position, None
        # Xbox sends its entry transform immediately BEFORE 0808. Publish it
        # only once loading has finished, without requiring a second movement.
        if pending is not None:
            self.update(player, 0x0102, pending)

    def update(self, player, command, body):
        # These are the three movement/animation sizes observed on this Xbox
        # executable. Do not broadcast arbitrary guest commands or claimed IDs.
        sizes = {0x0102: 84, 0x0503: 92, 0x0514: 76}
        if command not in sizes or len(body) != sizes[command]:
            raise ValueError("Invalid lobby movement record")
        with self.lock:
            if self.players.get(player.account) is not player:
                return
            if command == 0x0102:
                position = struct.unpack_from("<3f", body, 52)
                if not all(math.isfinite(value) and abs(value) < 1_000_000 for value in position):
                    raise ValueError("Invalid player position")
                if player.loading:
                    player.pending_position = body
                    return
                player.position = position
                player.direction = struct.unpack_from("<H", body, 46)[0]
                if not player.ready:
                    # The first position arrives after the client's world load.
                    # Exchange complete spawn records only when both can render.
                    player.ready = True
                    for other in self.players.values():
                        if other is not player and other.ready and self.visible(player, other):
                            other.outgoing.post(self.spawn(other, player))
                            player.outgoing.post(self.spawn(player, other))
            if player.loading or not player.ready:
                return
            clean = bytes(36) + player.account + struct.pack("<I", player.local_id) + body[44:]
            packet = self.frame(command, clean, channel=1)
            for other in self.players.values():
                if other is not player and other.ready and self.visible(player, other):
                    other.outgoing.post([packet])

    def chat(self, player, body):
        # Captured from the supported Xbox executable: 52 identity bytes,
        # bubble/face/options/count, channel + 3 reserved bytes, then UTF-16LE.
        # Count includes the terminator; the enclosing frame is padded to 4.
        if len(body) < 64:
            raise ValueError("Invalid lobby chat record")
        count = body[55]
        end = 60 + count * 2
        if not 2 <= count <= 128 or len(body) != ((end + 3) & ~3):
            raise ValueError("Invalid lobby chat length")
        encoded = body[60:end]
        # The physical-keyboard path rounds the count up to an even number
        # of UTF-16 units, including one uninitialized unit for alignment.
        # Discard that unit only after a terminator in its expected position;
        # never relay its contents or accept embedded NULs elsewhere.
        if count % 2 == 0 and encoded[-4:-2] == b"\0\0":
            encoded = encoded[:-2]
            count -= 1
            end -= 2
        if encoded[-2:] != b"\0\0":
            raise ValueError("Unterminated lobby chat")
        text = encoded[:-2].decode("utf-16-le")
        if any(unicodedata.category(c).startswith("C") for c in text):
            raise ValueError("Invalid lobby chat text")
        if not text.strip() or body[56] != 0:
            # Party chat is not implemented. Never expose it to public chat.
            return False
        # Only ordinary, shout and thought bubbles are supported here. Cut-in
        # camera/expression commands need their own validation and tests.
        if body[52] > 2 or body[53] != 0 or body[54] != 0:
            return False
        with self.lock:
            if self.players.get(player.account) is not player or not player.ready:
                return False
            now = time.monotonic()
            player.chat_credit = min(5.0, player.chat_credit + max(0, now - player.chat_updated))
            player.chat_updated = now
            if player.chat_credit < 1:
                return False
            player.chat_credit -= 1
            options = bytes((body[52], 0, 0, count)) + bytes(4)
            payload = options + encoded + bytes((-end) % 4)
            sender = b"\x00\x01\x13\x00" + player.account + bytes(8)
            actor = b"\x00\x00\x12\x00" + player.account + bytes(8)
            for recipient in self.players.values():
                if recipient.ready and self.visible(player, recipient):
                    destination = b"\x00\x01\x13\x00" + recipient.account + bytes(8)
                    clean = struct.pack("<HH", recipient.local_id, 0) + sender + destination + actor + payload
                    recipient.outgoing.post([self.frame(0x0304, clean)])
            return True

    def leave(self, player):
        with self.lock:
            if self.players.get(player.account) is not player:
                return
            del self.players[player.account]
            if player.ready:
                for other in self.players.values():
                    if other.ready and self.visible(player, other):
                        other.outgoing.post([self.despawn(other, player)])


class LobbyPool:
    """Admit accounts once and isolate each group to a native-sized lobby.

    Local IDs are scoped to a lobby. Keeping that boundary also bounds movement
    fan-out: a position update reaches at most 15 peers, even at 100 players.
    Existing sessions stay in their room when another room gains a vacancy.
    """

    def __init__(self, frame, head, capacity=100):
        if not 1 <= capacity <= 100:
            raise ValueError("Community capacity must be between 1 and 100")
        self.capacity = capacity
        self.lock = threading.Lock()
        self.rooms = [Lobby(frame, head, min(16, capacity - offset))
                      for offset in range(0, capacity, 16)]
        self.members = {}

    def join(self, account, character, outgoing):
        with self.lock:
            if account in self.members:
                raise ValueError("This player is already in the community")
            if len(self.members) >= self.capacity:
                raise ValueError("The community is full")
            # Every join/leave goes through this lock; room occupancy cannot
            # change between selection and admission.
            room = next(room for room in self.rooms if len(room.players) < room.capacity)
            player = room.join(account, character, outgoing)
            self.members[account] = (player, room)
            return player

    def update(self, player, command, body):
        with self.lock:
            member = self.members.get(player.account)
            if member is None or member[0] is not player:
                return
            room = member[1]
        room.update(player, command, body)

    def leave(self, player):
        with self.lock:
            member = self.members.get(player.account)
            if member is None or member[0] is not player:
                return
            del self.members[player.account]
            member[1].leave(player)

    def chat(self, player, body):
        with self.lock:
            member = self.members.get(player.account)
            if member is None or member[0] is not player:
                return False
            room = member[1]
        return room.chat(player, body)

    def travel(self, player, area, entry, instance=b""):
        with self.lock:
            member = self.members.get(player.account)
            if member is None or member[0] is not player:
                return False
            return member[1].travel(player, area, entry, instance)

    def loaded(self, player):
        with self.lock:
            member = self.members.get(player.account)
            if member is not None and member[0] is player:
                member[1].loaded(player)
