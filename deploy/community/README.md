# Hosting the community lobby

The server is Python 3.11+ and needs no GPU or native game process. The included
systemd unit was deployed to an Ubuntu 24.04 VM with two shared vCPUs and 4 GiB
RAM on November 19, 2026. Public TLS login, existing characters, world loading,
movement and disconnect checks passed using two protocol clients. The seven
community and six probe integration tests passed on the host, including 100
authenticated clients split across seven isolated lobbies. Two native clients
on one Windows PC also joined through the public Toronto host, rendered mutual
movement, and disconnected/rejoined. On November 22, the standalone launcher
connected successfully and native public chat rendered both ways with sender
names. Native clients on different PCs and sustained hosted load remain unverified.
The deployed service and firewall also survived a full host reboot, followed by
successful public character/world/movement checks using the migrated accounts.

On November 26, area travel and initial solo mission entry/return were deployed.
All 11 community and six probe tests passed on Ubuntu before activation. Public
tests using existing accounts and real archives verified both missions, return,
floor travel and mission isolation without changing saved characters. On
November 29, the native Release client also entered Evacuation through Toronto;
the user confirmed movement and return to the Colony. Entry-crystal activation
and the object-snapshot correction were also deployed on November 29 after all
17 tests passed locally and on Ubuntu. Public protocol checks verified activation,
state across block changes, reset for a new mission and isolation between solo
instances. Native crystal activation was verified locally. A fresh state backup
was verified on the host and copied to the PC, including an isolated restore.

The default total capacity is 100, configurable with `serve --max-players N`
(1-100). Each lobby contains at most 16 players. Players fill available rooms in
order; friends cannot yet choose or switch rooms. Existing players stay in their
room when another room gains a vacancy. Use `serve --trace` only for protocol
debugging; ordinary movement traffic is quiet by default.

## Files and state

Place these source files in `/srv/psu-community/tools/`:

- `run-community-server.py`
- `run-network-probe.py`
- `psu_network_world.py`
- `psu_network_lobby.py`
- `psu_network_travel.py`
- `psu_network_transport.py`
- `community-backup.py`

The server needs these archives from the user's extracted disc, in
`/srv/psu-community/game/DATA/Quest/`:

- `xf_qe_off_extra_lobby01.afs` (lobby areas)
- `xf_qe_blank.afs` and `fa_qe_table0000.afs` (Linear Line counter)
- `xf_qe_off_fm_000_0.afs` and `xf_qe_off_fm_001_0.afs` (initial solo missions)

No native executable, GPU plugin, entire disc image or client cache is needed on
the server. Game assets are not included in the repository.

Create a system user and writable state directory:

```sh
sudo useradd --system --home-dir /var/lib/psu-community --shell /usr/sbin/nologin psu-community
sudo install -d -o psu-community -g psu-community -m 0700 /var/lib/psu-community
```

For a fresh server, install the distribution's `python3-cryptography` package
and create a profile as the service user. Replace `SERVER_ADDRESS` with the
public IPv4 address or DNS name clients will use:

```sh
sudo -u psu-community python3 /srv/psu-community/tools/run-community-server.py \
  --state-dir /var/lib/psu-community add-player \
  --profile /var/lib/psu-community/player.json --server SERVER_ADDRESS
```

Alternatively, preserve the existing local accounts by migrating the contents of
`local/community/` that comprise server state: `characters.sqlite3`, `server.pem`
and `server.key`. Stop the source server and ensure SQLite has checkpointed its
WAL before copying, or use SQLite's online backup API for a consistent database.
Do not discard a live `-wal` file. Set ownership to the service user and restrict
the state directory to that user. Update the `server` field in each existing
private profile; retain its token and certificate fingerprint.

## Service

Copy `psu-community.service` into `/etc/systemd/system/`, then run:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now psu-community
sudo systemctl status psu-community
sudo journalctl -u psu-community -n 50
```

The service restarts after failure and starts at boot. Allow inbound TCP 15021
through the host/provider firewall, plus SSH from the administrator's address.
The loopback adapter port 15020 stays on each player's own PC; it is not a public
server port. This implementation does not need UDP. A domain is optional.

Create a separate profile for each invited player using `add-player` and a unique
output filename. Transfer that profile privately to its player. Keep the server
key and database on the host, backed up separately. Restoring the same certificate
and database retains existing profiles and characters.

## Player packages

After building the native Release client and GPU plugin, build a standalone
Windows player package from the repository root:

```powershell
./tools/build-online.ps1 -OutputDirectory ./out/community-online
```

Choose a new output directory for each build. The package contains the client,
runtime, app-local Visual C++ libraries, licenses and instructions. It excludes
game assets, credentials and server state. Players need their own extracted
supported Xbox 360 game, Windows x64 and .NET Framework 4.8. They do not need
Python. See [player instructions](../../release/online/README.md).

The administrator can use `tools/Invite-CommunityPlayer.ps1 -Config PATH` for
a player-name prompt, or add `-PlayerName "Example Player"` for CLI use. It
creates one account and a private invitation ZIP, retains a recovery record,
and triggers a backup. It does not send the invitation. Configuration example
(store locally, outside version control):

```json
{
  "host": "root@SERVER_ADDRESS",
  "identity": "C:/private/hosting-ssh",
  "known_hosts": "C:/private/hosting-known-hosts",
  "ssh": "C:/Windows/System32/OpenSSH/ssh.exe",
  "scp": "C:/Windows/System32/OpenSSH/scp.exe",
  "server": "SERVER_ADDRESS",
  "package": "C:/build/community-online.zip",
  "invites": "C:/private/invitations"
}
```

Use a private Windows ACL on the invitations directory and verify the host key
before populating `known_hosts`. Each player gets their own ZIP containing
`player.psu-profile.json`. It signs in as that account; give it only to its owner.
The launcher imports a bundled invitation ahead of any previously saved profile.
Keep the host's private configuration, SSH key, database and backups out of player
packages. Rebuild invitations with the same profile when updating their software.

The Python developer launcher remains available:

```powershell
python ./tools/run-network.py --profile ./local/community/player.json --game-data ./local --check
python ./tools/run-network.py --profile ./local/community/player.json --game-data ./local
```

The launchers supply the connection automatically; the player chooses **Xbox
Live** in the original menu. The standalone GUI chooses a free loopback port and
must remain open while the game runs. Its player settings and logs are under
`%LOCALAPPDATA%\PSU Community` with a private ACL.

Public chat supports **F6** to start typing in the lobby, **Enter** to send,
**Backspace** to edit and **Esc** (or F6 again) to cancel. The online launchers
enable the physical US keyboard path; clipboard paste and IME are not supported.
Close game menus before starting text entry. **Tab** (controller **Back/View**)
opens the alternative on-screen keyboard,
I/J/K/L and Space (D-pad and A) to select letters, and **OK** to send. Choose
**ESC** on that keyboard to cancel or **F1** for the default greeting. Only players
in the same lobby receive messages. Party/private chat is not implemented.
Do not enable trace logging for routine play.

Before broader release, verify two different PCs can join, see movement and chat
both ways, and disconnect/rejoin without disturbing the survivor. Same-PC native
clients through the public host, character persistence and reboot recovery have
passed; sustained real-player load remains to be measured.

The current service has placeholder level-one statistics. Area travel and initial
solo mission entry/return are implemented; inventory progression, combat, rewards
and multiplayer parties are not. Character creation persists; world position and
gameplay progression do not persist. This is a development service.

## Backups and recovery

Install the backup service and timer beside the main service and create a private
archive directory:

```sh
sudo install -d -m 0700 /var/backups/psu-community
sudo cp deploy/community/psu-community-backup.service /etc/systemd/system/
sudo cp deploy/community/psu-community-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now psu-community-backup.timer
sudo systemctl start psu-community-backup.service
sudo systemctl status psu-community-backup.timer
```

The timer runs daily at 08:00 UTC with up to five minutes of jitter and catches
missed runs after startup. Archives retain the latest 14 snapshots, including
manual snapshots. Each contains a consistent SQLite database (including committed
WAL data), `server.pem`, `server.key`, and a manifest. Creation verifies hashes,
database integrity, certificate/key consistency and an isolated restore before
publishing the ZIP. The service can stay online during backup. Root owns archives
with mode 0600 in the 0700 directory. These ZIPs are not encrypted; protect them
as server credentials. No paid provider backup add-on is required.

The administrator's Windows task **PSU Community Backup** runs at 4 AM local time
and at logon, using `tools/pull-community-backup.py` and
`local/community/backup-pull.json`. It retains 30 snapshots under
`local/community/backups`, with a private ACL. It needs this PC online and the
administrator logged in; the independent server timer continues without the PC.
The pull checks SSH host identity, archive size/hash and an isolated restore,
rejects backups older than 48 hours, and writes `last-sync.json` without secrets.
There is no email failure alert. Check that file and Task Scheduler after an
extended absence. On November 22 both scheduled jobs succeeded; the latest
backup restored three accounts and two characters.

Pull configuration uses the same `host`, `identity`, `known_hosts`, `ssh` and `scp`
fields as invitation configuration, plus `destination` (private backup folder)
and optional `keep` (default 30). To run and inspect it manually:

```powershell
python ./tools/pull-community-backup.py ./local/community/backup-pull.json
Get-ScheduledTaskInfo -TaskName 'PSU Community Backup'
```

Verify or restore a chosen archive on the Linux host:

```sh
sudo python3 /srv/psu-community/tools/community-backup.py verify /path/to/backup.zip
sudo python3 /srv/psu-community/tools/community-backup.py restore /path/to/backup.zip \
  --destination /var/lib/psu-community-recovered
```

Restore deliberately refuses an existing destination, including the live state
directory. Check the returned account/character counts first. For an actual
rollback, stop the game service and backup timer, wait for any running backup to
finish, and preserve the entire current state directory under a new name. Move
the verified recovered directory to `/var/lib/psu-community`, set its ownership
to `psu-community:psu-community`, directory mode 0700 and file modes 0600, then
start the service and timer. Verify login and character selection with an existing
invitation before discarding any previous state. Restore the database and TLS
certificate/key together so existing invitations remain valid. Rollback loses
changes made after the selected snapshot. Never copy an old local database over
the running hosted service or discard a live WAL file.
