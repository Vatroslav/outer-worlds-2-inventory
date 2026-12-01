"""Save backups: every save the game writes is copied into save-backups/ (git-ignored), so a save
deleted in the game's menu, or a rotating autosave or quicksave slot that the game overwrites, can
be put back.

- A save is a slot folder in Saved Games\\TheOuterWorlds2 (SaveGame.dat, Metadata.dat,
  SaveGameScreenshot.png). Each new version of a slot becomes its own folder,
  save-backups/<date> <time> <slot>/, named after the SaveGame.dat write time. Nothing is ever
  overwritten or removed here; the folder only grows (one copy is about 0.7 MB).
- The background scan (start(), every 5 s, also while the game is not running) skips a save whose
  SaveGame.dat changed less than 5 s ago (the game may still be writing it) and copies through a
  temporary folder, so a half-finished copy never looks like a backup.
- It only reads the save folder. Putting a save back is a manual step: copy the backup's contents
  into a slot folder of the same name in Saved Games\\TheOuterWorlds2 with the game closed.
"""

import os
import shutil
import threading
import time
from pathlib import Path

import save as ts

ROOT = Path(__file__).resolve().parent
DEST = ROOT / "save-backups"
SETTLE = 5  # seconds since the last write before a save is copied
_started = False


def backup_name(slot):
    """'<YYYY-MM-DD HHMMSS> <slot name>' from the SaveGame.dat write time."""
    t = time.localtime((slot / "SaveGame.dat").stat().st_mtime)
    return time.strftime("%Y-%m-%d %H%M%S", t) + " " + slot.name


def scan():
    """Copies every save not backed up yet; returns the names of the new backups."""
    new = []
    for f in ts.SAVES.glob("*/SaveGame.dat"):
        slot = f.parent
        try:
            mtime = f.stat().st_mtime
            if time.time() - mtime < SETTLE:
                continue
            name = backup_name(slot)
            target = DEST / name
            if target.exists():
                continue
            tmp = DEST / (".tmp " + name)
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            for src in slot.iterdir():
                if src.is_file():
                    shutil.copy2(src, tmp / src.name)
            if f.stat().st_mtime != mtime:  # the game wrote again during the copy: next scan
                shutil.rmtree(tmp, ignore_errors=True)
                continue
            os.replace(tmp, target)
            new.append(name)
        except FileNotFoundError:  # the slot was deleted or replaced while being read
            continue
    return new


def start(note=None):
    """Background scan every 5 s (once per process)."""
    global _started
    if _started:
        return
    _started = True

    def loop():
        last_error = None
        while True:
            try:
                for name in scan():
                    if note:
                        note(f"save backup: {name}")
                last_error = None
            except Exception as e:
                msg = f"{type(e).__name__}: {e}"
                if msg != last_error and note:
                    note(f"save backup: {msg}")
                last_error = msg
            time.sleep(5)

    threading.Thread(target=loop, daemon=True).start()


if __name__ == "__main__":
    for n in scan():
        print("copied", n)
    copies = [p for p in DEST.iterdir() if p.is_dir() and not p.name.startswith(".tmp")] if DEST.exists() else []
    size = sum(f.stat().st_size for p in copies for f in p.iterdir())
    print(f"{len(copies)} backup(s) in {DEST}, {size / 1e6:.1f} MB")
