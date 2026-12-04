"""Your own notes on the region map (Map view): a spot you click, a kind and a short text. The game's
map only takes one waypoint without text (2026-12-01), so these live here.

- Stored in cache/markers.json (git-ignored like locked.json: the repository is public and these are
  personal notes). --markers=PATH points the app at another file (tests).
- A marker keeps world coordinates (cm, the same X/Y as save positions and level data), not map
  pixels: the fog-cropped map grows as you explore, and the spot has to stay put.
- Remove only flags a marker removed; nothing is deleted from the file.
- Markers made before the map's bounds were put on the drawn part of the image (worldmap.to_px,
  2026-12-04) got their X, Y from the whole-image mapping. They are recomputed once, with the app
  stopped, to stay on the pixel they were clicked on (cache/scratch/remap_markers.py, not in git):
  "remapped" holds when, "old_xy" the old values, and markers.json.before-remap the file as it was.
"""

import json
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STORE = Path(next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--markers=")), ROOT / "cache" / "markers.json"))
KINDS = ("danger", "later", "note")
MAX_TEXT = 200

_lock = threading.Lock()


def _load():
    if STORE.exists():
        return json.loads(STORE.read_text(encoding="utf-8"))
    return {"markers": []}


def _write(data):
    STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STORE)


def _clean(kind, text):
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    return kind, str(text or "").strip()[:MAX_TEXT]


def active():
    """[{id, code, x, y, kind, text, time}] of the markers not removed."""
    with _lock:
        return [m for m in _load()["markers"] if not m.get("removed")]


def add(code, x, y, kind, text):
    kind, text = _clean(kind, text)
    m = {"id": uuid.uuid4().hex[:12], "code": str(code), "x": round(x), "y": round(y), "kind": kind, "text": text,
         "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    with _lock:
        data = _load()
        data["markers"].append(m)
        _write(data)
    return m


def edit(mid, kind, text):
    kind, text = _clean(kind, text)
    with _lock:
        data = _load()
        m = next((m for m in data["markers"] if m["id"] == mid and not m.get("removed")), None)
        if m is None:
            return False
        m.update(kind=kind, text=text, edited=time.strftime("%Y-%m-%d %H:%M:%S"))
        _write(data)
    return True


def remove(mid):
    with _lock:
        data = _load()
        m = next((m for m in data["markers"] if m["id"] == mid and not m.get("removed")), None)
        if m is None:
            return False
        m["removed"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _write(data)
    return True
