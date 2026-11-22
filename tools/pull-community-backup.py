"""Fetch and verify the latest server backup using an existing SSH identity."""

from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

spec = importlib.util.spec_from_file_location("backup", Path(__file__).with_name("community-backup.py"))
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


def pull(settings):
    destination = Path(settings["destination"])
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    options = ["-i", settings["identity"], "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
               "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15",
               "-o", "UserKnownHostsFile=" + settings["known_hosts"]]
    result = subprocess.run([settings["ssh"], *options, settings["host"],
        "python3 /srv/psu-community/tools/community-backup.py latest"],
        capture_output=True, text=True, check=True, timeout=45,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    metadata = json.loads(result.stdout)
    if not backup.NAME.fullmatch(metadata["name"]) or not 0 < metadata["bytes"] <= 300 * 1024 * 1024:
        raise ValueError("Unexpected remote backup metadata")
    archive = destination / metadata["name"]
    if not archive.exists() or backup.digest(archive) != metadata["sha256"]:
        temporary = archive.with_suffix(".partial")
        try:
            subprocess.run([settings["scp"], *options,
                settings["host"] + ":/var/backups/psu-community/" + metadata["name"], str(temporary)],
                capture_output=True, check=True, timeout=180,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if temporary.stat().st_size != metadata["bytes"] or backup.digest(temporary) != metadata["sha256"]:
                raise ValueError("Downloaded backup checksum failed")
            backup.verify(temporary)
            temporary.replace(archive)
        finally:
            temporary.unlink(missing_ok=True)
    manifest = backup.verify(archive)
    backup.prune(destination, settings.get("keep", 30))
    age = datetime.now(timezone.utc) - datetime.fromisoformat(manifest["created_utc"])
    if age.total_seconds() > 48 * 3600:
        raise ValueError("Server backup is more than 48 hours old")
    return {"archive": metadata["name"], "counts": manifest["counts"], "created_utc": manifest["created_utc"]}


def main():
    settings = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
    status_path = Path(settings["destination"]) / "last-sync.json"
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status = {"checked_utc": datetime.now(timezone.utc).isoformat()}
    code = 0
    try:
        status.update(ok=True, **pull(settings))
    except Exception as error:
        # Do not include command arguments, credential contents or remote stderr.
        status.update(ok=False, error=type(error).__name__,
                      message="Backup sync failed. Check PC connectivity, SSH access and the server backup timer.")
        code = 1
    temporary = status_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(status, indent=2), encoding="utf-8")
    temporary.replace(status_path)
    print(json.dumps(status))
    return code


if __name__ == "__main__":
    sys.exit(main())
