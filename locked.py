"""Locked: skill checks the player can't pass yet, picked up from Steam screenshots (F12).

How it works:
- The game's Steam screenshot folder (`<Steam>/userdata/<id>/760/remote/1449110/screenshots`,
  files `YYYYMMDDHHMMSS_N.jpg` in local time) is listed every few seconds. Each new screenshot is
  read once with the Windows OCR (package winocr, language en-US).
- The game draws a requirement the player doesn't meet in red: on a lock ("Lockpick 3") and in an
  interaction's options ("Medical 4", "Trait: Brawny"). A text line counts when it is a requirement
  ("<Skill> <n>" or "Trait: <name>") and at least RED_SHARE of the pixels in its box are red. On the
  first real screenshot (2026-12-01) the two red requirement lines had 21-27 % red pixels, every
  other line 0 %. Screenshots without such a line are ignored, so F12 stays a normal screenshot key.
  A terminal draws the requirement in white on a dark red gradient (2026-12-02, "Hack 3"): only
  4 % bright red there, so dark red (R >= 50, G and B at most a third of R) counts too; that line
  then has 53 %. Over all 461 Steam screenshots on the PC (2026-12-02) no other line changed sides.
  Missed: when the OCR reports a text angle (3.8 deg on one door screenshot, 2026-12-02), its line
  boxes are in the deskewed frame and sit ~22 px off the text, and "Engineering 1" lost its digit.
  Not checked yet: dialogue checks, and screenshots where the prompt sits on a red background.
- Map and position come from a save: the first quicksave or manual save made within PLACE_AFTER
  seconds after the screenshot, taken as soon as the game has finished writing it (SETTLE); when
  none comes by then, the save closest in time (within SAVE_WINDOW). The "Use latest save" button takes the newest save instead (after F5). The map is
  the game's internal code (e.g. 0201_PI). Autosaves can lack it: on 2026-12-01 two autosaves made
  around a door had no `_AreaMusicData` and positions near 0,0 (an interior, probably), while the
  quicksave 33 s later had both.
- Kept in cache/locked.json. A removed entry stays there marked removed, so a rescan doesn't bring
  it back. Screenshots are only read, never moved or changed.
- "Open now" (Vatra 2026-12-02: green for what the save says he can open now): each requirement
  is compared with the newest save, skills from `save.skills` (points + specialization) and traits
  from `save.traits`. Gear, consumable and companion bonuses aren't in the save, so a check they
  would pass still shows as locked; the reverse can't happen unless something lowers a skill.

Usage:
  python locked.py           # one pass over the screenshots, then print the list
"""

import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import save as ts

APPID = "1449110"
ROOT = Path(__file__).resolve().parent
STORE = ROOT / "cache" / "locked.json"
SHOT_NAME = re.compile(r"^(\d{14})_\d+\.(?:jpg|png)$")
# skill names can carry punctuation: "Science! 3" (2026-12-01, it was missed before "!" was allowed)
REQ = re.compile(r"^(?:Trait:\s*\S.*|[A-Za-z][A-Za-z .'!-]*?\s\d{1,3})$")
RED_SHARE = 0.08
SAVE_WINDOW = 600  # s
# s: how long an entry waits for a quicksave; F5 came 3-34 s after the screenshot (6 entries,
# 2026-12-01/02). A later F5 still works through "Use latest save".
PLACE_AFTER = 45
SETTLE = 2  # s since the game last wrote a save before it is read

_lock = threading.Lock()
_status = {"error": None, "folders": 0}
_ocr = None
_tried_install = False


def steam_root():
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            return Path(winreg.QueryValueEx(k, "SteamPath")[0])
    except OSError:
        return Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam"


def shot_dirs():
    return [p for p in (steam_root() / "userdata").glob(f"*/760/remote/{APPID}/screenshots") if p.is_dir()]


def ocr_module():
    """winocr; when it is missing, installs it once (the Startup shortcut runs pythonw directly,
    so start.bat's install step doesn't run there)."""
    global _ocr, _tried_install
    if _ocr is None:
        try:
            import winocr
        except ImportError:
            if _tried_install:
                raise
            _tried_install = True
            py = Path(sys.executable).with_name("python.exe")
            subprocess.run(
                [str(py if py.exists() else sys.executable), "-m", "pip", "install", "--user", "winocr"],
                capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            import winocr
        _ocr = winocr
    return _ocr


def _red(p):
    # bright red text (lock, interaction options) or the dark red gradient behind a requirement on a
    # terminal (2026-12-02, "Hack 3": white text on R 60-160 with G and B near 0, only 4 % passed the
    # bright rule)
    return (p[0] > 150 and p[0] > p[1] + 60 and p[0] > p[2] + 60) or (p[0] >= 50 and p[0] >= 3 * max(p[1], p[2]))


def requirements(img):
    """Requirement lines drawn in red on an RGB PIL image, in screen order."""
    out = []
    for ln in ocr_module().recognize_pil_sync(img, "en-US")["lines"]:
        text = ln["text"].strip()
        if not REQ.match(text):
            continue
        rects = [w["bounding_rect"] for w in ln["words"]]
        x0, y0 = int(min(r["x"] for r in rects)), int(min(r["y"] for r in rects))
        x1 = int(max(r["x"] + r["width"] for r in rects))
        y1 = int(max(r["y"] + r["height"] for r in rects))
        px = [img.getpixel((x, y)) for x in range(x0, x1, 2) for y in range(y0, y1, 2)]
        if px and sum(map(_red, px)) / len(px) >= RED_SHARE:
            out.append(text)
    return out


def save_after(t):
    """The first quicksave or manual save made up to PLACE_AFTER s after t that the game has
    finished writing, or None."""
    now = time.time()
    saves = [(f.stat().st_mtime, f) for f in ts.SAVES.glob("*/SaveGame.dat")
             if not f.parent.name.startswith("Autosave")]
    after = [(mt, f) for mt, f in saves if 0 <= mt - t <= PLACE_AFTER and now - mt >= SETTLE]
    return min(after, key=lambda x: x[0])[1] if after else None


def pick_save(t):
    """save_after(t), else the save closest to t."""
    f = save_after(t)
    if f:
        return f
    saves = [(abs(f.stat().st_mtime - t), f) for f in ts.SAVES.glob("*/SaveGame.dat")]
    near = [(dt, f) for dt, f in saves if dt <= SAVE_WINDOW]
    return min(near, key=lambda x: x[0])[1] if near else None


def place(t, f=None):
    f = f or pick_save(t)
    if f is None:
        return {"map": None, "save": None}
    d = ts.load(f)
    p = ts.player(d)
    mt = f.stat().st_mtime
    return {
        "map": ts.region(d),
        "pos": [round(v / 100, 1) for v in ts.position(p)],  # metres
        "save": f.parent.name,
        "save_offset": round(mt - t),  # s from the screenshot to the save
    }


def _load():
    if STORE.exists():
        return json.loads(STORE.read_text(encoding="utf-8"))
    return {"seen": {}, "entries": []}


def _write(data):
    STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STORE)


def scan():
    """One pass: read new screenshots, place entries whose save is due. True when anything changed."""
    from PIL import Image

    dirs = shot_dirs()
    _status["folders"] = len(dirs)
    with _lock:
        data = _load()
        changed = False
        now = time.time()
        for d in dirs:
            for f in sorted(d.iterdir()):
                m = SHOT_NAME.match(f.name)
                if not m or f.name in data["seen"] or now - f.stat().st_mtime < 2:
                    continue  # not a screenshot, already read, or Steam may still be writing it
                with Image.open(f) as im:
                    reqs = requirements(im.convert("RGB"))
                data["seen"][f.name] = len(reqs)
                changed = True
                if reqs:
                    t = time.mktime(time.strptime(m.group(1), "%Y%m%d%H%M%S"))
                    data["entries"].append(
                        {"shot": f.name, "path": str(f), "t": t, "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)),
                         "reqs": reqs, "removed": False}
                    )
        for e in data["entries"]:
            if "map" in e:
                continue
            f = save_after(e["t"])
            if f or now - e["t"] >= PLACE_AFTER:  # the quicksave is there, or waited long enough
                e.update(place(e["t"], f))
                changed = True
        if changed:
            _write(data)
    return changed


_abilities = {"key": None, "value": None}


def abilities():
    """Skills, traits, player level and perks bought in the newest save: {"save", "skills",
    "traits", "level", "perks"}, cached per save file. level / perks are None when they can't be
    read (the Level up view then says so)."""
    f = ts.latest_save()
    key = (str(f), f.stat().st_mtime)
    if _abilities["key"] != key:
        p = ts.player(ts.load(f))
        try:
            lvl = ts.player_level(f.parent)
        except (OSError, ValueError, struct.error):
            lvl = None
        try:
            perks = ts.perks(p)
        except ValueError:
            perks = None
        _abilities["value"] = {"save": f.parent.name, "skills": ts.skills(p), "traits": ts.traits(p), "level": lvl,
                               "perks": perks}
        _abilities["key"] = key
    return _abilities["value"]


def _norm(s):
    return re.sub(r"[^a-z]", "", s.lower())  # "Science!" in the game, Science in the save


def passes(req, ab):
    """True when the save's skills or traits meet a requirement line ("Hack 3", "Trait: Brawny")."""
    if req.startswith("Trait:"):
        return _norm(req[6:]) in {_norm(t) for t in ab["traits"]}
    m = re.match(r"(.*?)\s+(\d+)$", req)
    if not m:
        return False
    have = {_norm(k): v for k, v in ab["skills"].items()}.get(_norm(m.group(1)))
    return have is not None and have >= int(m.group(2))


_skill_checks = {}


def skill_checks():
    """The skill check table from the game files (game.skill_checks), read once per process; on a
    layout this code doesn't know: {"error": ...} (the Level up view then says so)."""
    if not _skill_checks:
        import game  # the install is only needed here

        try:
            _skill_checks["value"] = {"tiers": game.skill_checks(), "difficulties": game.CHECK_DIFFICULTIES}
        except (OSError, ValueError, struct.error) as ex:
            _skill_checks["value"] = {"error": f"{type(ex).__name__}: {ex}"}
    return _skill_checks["value"]


def state():
    with _lock:
        data = _load()
    entries = [{k: e.get(k) for k in ("shot", "time", "reqs", "map", "pos", "save", "save_offset")} | {"placed": "map" in e}
               for e in data["entries"] if not e.get("removed")]
    out = {"entries": entries, "error": _status["error"], "folders": _status["folders"],
           "skill_checks": skill_checks()}
    try:
        ab = abilities()
        for e in entries:
            e["open"] = [r for r in e["reqs"] if passes(r, ab)]
        out["abilities"] = ab
    except (OSError, ValueError) as ex:  # no save yet, or a save layout this code doesn't know
        out["abilities_error"] = f"{type(ex).__name__}: {ex}"
    return out


def remove(name):
    with _lock:
        data = _load()
        hit = False
        for e in data["entries"]:
            if e["shot"] == name and not e.get("removed"):
                e["removed"] = hit = True
        if hit:
            _write(data)
    return hit


def use_latest_save(name):
    """Places an entry with the newest save (the player quicksaved for it)."""
    with _lock:
        data = _load()
        e = next((e for e in data["entries"] if e["shot"] == name), None)
        if e is None:
            return False
        e.update(place(e["t"], ts.latest_save()))
        _write(data)
    return True


def shot_file(name, thumb=False):
    """Path of an entry's screenshot (Steam's own thumbnail when thumb=True and it exists)."""
    with _lock:
        data = _load()
    e = next((e for e in data["entries"] if e["shot"] == name), None)
    if e is None:
        return None
    f = Path(e["path"])
    if thumb and (f.parent / "thumbnails" / f.name).exists():
        return f.parent / "thumbnails" / f.name
    return f if f.exists() else None


_started = False


def start(note=None):
    """Background scan every 5 s (once per process)."""
    global _started
    if _started:
        return
    _started = True

    def loop():
        while True:
            try:
                scan()
                _status["error"] = None
            except Exception as e:
                msg = f"{type(e).__name__}: {e}"
                if msg != _status["error"] and note:
                    note(f"locked: {msg}")
                _status["error"] = msg
            time.sleep(5)

    threading.Thread(target=loop, daemon=True).start()


if __name__ == "__main__":
    scan()
    st = state()
    print(f"{st['folders']} screenshot folder(s), {len(st['entries'])} locked")
    for e in st["entries"]:
        print(e["time"], " / ".join(e["reqs"]), e["map"], e["save"])
