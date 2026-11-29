"""Read-only parser for The Outer Worlds 2 saves (game 1.2.0.1). Saves are never modified.

Container and Player.dat basics are also documented in swallace17/tow2-save-bridge (docs/).

- `SaveGame.dat` is one zlib stream holding entries `[u32 len][name\\0][u32 size][payload]`
  (Player.dat, Quests.dat, per-map state ...). A save can carry an older layer
  (SavedState.dat), so the LAST entry of a name is the live one.
- Player position: 3 doubles (cm) at payload+46 of `Player.dat`.
- Inventory: the `CSHF` record in `Player.dat` whose payload starts with `01 02 0b` [u32 count]
  holds entries `02 00 00 00 01 00 00 00 [u32 object id] 01 0b 01 00 ...` (mod items have one
  extra byte 02 after the id, shifting the rest by one). Byte +30 is flags (bit 4 = junk; on 11
  saves set exactly for Item/Junk items). Byte +34 is 1 or 2 (2 on gear but also on a crafting
  material, meaning unknown). Byte +63 is the kind: 1 = stack (u32 count at +64; collectibles
  have a 1-byte-shorter entry and no count), 2 = gear (float at +64, probably condition). The
  last 8 bytes of an entry are a u64 pointing to the same field of the next entry: entries are
  read as a chain.
- Item class: after the string `PlayerInventoryComponent` comes a list `[u32 0][path][class_C]`
  ordered by object id: the class of object id k is list[k - lowest id]. Mods installed in gear
  are on that list too but have no entry of their own; armor lists them as
  [u32 count][u32 id ...][ff ff ff ff].

Usage:
  python save.py            # inventory of the newest save
  python save.py --check    # check the entry-to-class mapping on every save
"""

import os
import re
import struct
import sys
import zlib
from pathlib import Path

SAVES = Path.home() / "Saved Games" / "TheOuterWorlds2"


def latest_save():
    return max(SAVES.glob("*/SaveGame.dat"), key=os.path.getmtime)


def load(path):
    return zlib.decompressobj().decompress(Path(path).read_bytes())


def entries(d):
    """{name: (start, size)} - the last entry of each name."""
    out = {}
    for m in re.finditer(rb"[A-Za-z0-9_]{3,}\.(?:dat|blob)\x00", d):
        (nl,) = struct.unpack_from("<I", d, m.start() - 4)
        if nl != len(m.group()):
            continue
        (size,) = struct.unpack_from("<I", d, m.end())
        out[m.group()[:-1].decode()] = (m.end() + 4, size)
    return out


def player(d):
    start, size = entries(d)["Player.dat"]
    return d[start : start + size]


def position(p):
    return struct.unpack_from("<3d", p, 46)


def _records(p):
    for m in re.finditer(rb"\x05\x00\x00\x00CSHF\x00", p):
        _rid, _ver, _unk, ln = struct.unpack_from("<4I", p, m.start() + 9)
        yield m.start() + 25, ln


ENTRY_HEAD = re.compile(rb"\x02\x00\x00\x00\x01\x00\x00\x00(.{4})\x01\x0b\x01\x00", re.S)


def _class_list(p):
    """Classes after PlayerInventoryComponent up to the first /Script/ class: [(path, class)]."""
    k = p.find(b"PlayerInventoryComponent\x00")
    if k < 0:
        raise ValueError("no PlayerInventoryComponent")
    q = k + len("PlayerInventoryComponent") + 1
    out = []
    while q + 8 < len(p):
        z, n = struct.unpack_from("<II", p, q)
        if z != 0 or not (5 < n < 400):
            break
        path = p[q + 8 : q + 8 + n - 1].decode()
        if not path.startswith("/Game/"):
            break
        q += 8 + n
        (n2,) = struct.unpack_from("<I", p, q)
        out.append((path, p[q + 4 : q + 4 + n2 - 1].decode()))
        q += 4 + n2
    return out


def inventory(p):
    """Inventory entries: dict(id, path, cls, kind, count, condition, junk, mod, mods)."""
    rec = None
    for a, ln in _records(p):
        if p[a : a + 3] == b"\x01\x02\x0b":
            m = ENTRY_HEAD.search(p, a + 7, a + 40)
            if m:
                rec = (a, ln, m.start())
                break
    if rec is None:
        raise ValueError("no inventory record")
    a0 = rec[2]
    (count,) = struct.unpack_from("<I", p, rec[0] + 3)
    chain = [a0 + 76]
    while len(chain) < count:
        (nxt,) = struct.unpack_from("<Q", p, chain[-1])
        if not (chain[-1] < nxt < len(p)):
            break
        chain.append(nxt)
    if len(chain) != count:
        raise ValueError(f"inventory chain: {len(chain)} of {count} entries")
    starts = [a0] + [c + 8 for c in chain[:-1]]
    raw = []
    for s, c in zip(starts, chain):
        e = p[s : c + 8]
        sh = e.find(b"\x01\x0b\x01\x00", 12, 18) - 12
        if e[:8] != b"\x02\x00\x00\x00\x01\x00\x00\x00" or sh < 0:
            raise ValueError(f"entry at {s} has no header")
        (oid,) = struct.unpack_from("<I", e, 8)
        kind = e[63 + sh]
        has_count = kind == 1 and len(e) == 84 + sh
        raw.append(
            {
                "id": oid,
                "junk": bool(e[30 + sh] & 4),
                "mod": sh == 1,
                "kind": {1: "stack", 2: "gear"}.get(kind, f"?{kind}"),
                "count": struct.unpack_from("<I", e, 64 + sh)[0] if has_count else 1,
                "condition": struct.unpack_from("<f", e, 64 + sh)[0] if kind == 2 else None,
                "_tail": e[64 + sh : -8],
            }
        )
    classes = _class_list(p)
    base = min(r["id"] for r in raw)
    own = {r["id"] for r in raw}
    installed = {base + i for i, (path, _c) in enumerate(classes) if base + i not in own and "/Mods/" in path}
    seen = set()
    out = []
    for r in raw:
        if r["id"] in seen:  # the same object twice (an equipped weapon): show once
            continue
        seen.add(r["id"])
        i = r["id"] - base
        if not (0 <= i < len(classes)):
            raise ValueError(f"id {r['id']} outside the class list ({len(classes)})")
        r["path"], r["cls"] = classes[i]
        tail = r.pop("_tail")
        ids = {struct.unpack_from("<I", tail, k)[0] for k in range(0, len(tail) - 3)}
        r["mods"] = [classes[m - base][0] for m in sorted(ids & installed)] if r["kind"] == "gear" else []
        out.append(r)
    return out


EQUIP = re.compile(r"/(?:WEAP|Armor)/")


def check(path):
    """Gear must be a weapon or armor, and a stack of more than one must not be gear."""
    inv = inventory(player(load(path)))
    bad = []
    for r in inv:
        is_equip = bool(EQUIP.search(r["path"])) and "/Ammo/" not in r["path"]
        if r["kind"] == "gear" and not is_equip:
            bad.append(r)
        if r["kind"] == "stack" and is_equip and r["count"] > 1:
            bad.append(r)
    return len(inv), bad


def main():
    if "--check" in sys.argv:
        for f in sorted(SAVES.glob("*/SaveGame.dat"), key=os.path.getmtime):
            try:
                n, bad = check(f)
                print(f.parent.name[:12], n, "entries, mismatches:", len(bad))
            except ValueError as e:
                print(f.parent.name[:12], "ERROR", e)
        return
    for r in inventory(player(load(latest_save()))):
        extra = f"x{r['count']}" if r["kind"] == "stack" else r["kind"]
        print(r["id"], "J" if r["junk"] else " ", r["cls"], extra)


if __name__ == "__main__":
    main()
