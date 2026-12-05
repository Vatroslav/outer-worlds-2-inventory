"""Read-only parser for The Outer Worlds 2 saves (game 1.2.0.1). Saves are never modified.

Container and Player.dat basics are also documented in swallace17/tow2-save-bridge (docs/).

- `SaveGame.dat` is one zlib stream holding entries `[u32 len][name\\0][u32 size][payload]`
  (Player.dat, Quests.dat, per-map state ...). A save can carry an older layer
  (SavedState.dat), so the LAST entry of a name is the live one.
- Player position: 3 doubles (cm) at payload+46 of `Player.dat`.
- Inventory: the `CSHF` record in `Player.dat` whose payload starts with `01 02 0b` [u32 count]
  (`01 02 0c` from patch 2.1.0, 2026-12-02: the third byte went up on several records, the
  entries stayed byte for byte the same) holds entries `02 00 00 00 01 00 00 00 [u32 object id] 01 0b 01 00 ...` (mod items have one
  extra byte 02 after the id, shifting the rest by one). Byte +30 is flags (bit 4 = junk: set on
  Item/Junk items and on gear the player marked as junk - a Light Revolver in the game's Junk tab,
  2026-11-30). Byte +34 is 1 or 2 (2 on gear but also on a crafting material, meaning unknown).
  Byte +63 is the kind: 1 = stack (u32 count at +64; collectibles have a 1-byte-shorter entry and
  no count), 2 = gear (float at +64, probably condition). Mod items have no kind byte: their count
  is the u32 at +64 without the shift (Plasma Soak x2 in the game and in the save, 2026-11-30;
  1 or 2 on every save). The last 8 bytes of an entry are a u64 pointing to the same field of the
  next entry: entries are read as a chain.
- The same id can appear in two entries: two copies of one item (2026-11-30: two Light Revolvers,
  one of them marked junk, both shown by the game). Every entry is an item.
- Item class: after the string `PlayerInventoryComponent` comes a list `[u32 0][path][class_C]`
  ordered by object id: the class of object id k is list[k - lowest id]. Mods installed in gear
  are on that list too but have no entry of their own; armor lists them as
  [u32 count][u32 id ...][ff ff ff ff].
- Inhaler primers in use are not inventory entries: they are objects of the player's equipment,
  `[u32 len][/Game/Blueprints/Item/Inhaler/...][u32 len][class_C]` elsewhere in `Player.dat`,
  before or after the inventory class list depending on the save (the game shows the one in
  inhaler slot 1 in its Inhaler & Gadgets tab, 2026-11-30).
- Skills (checked 2026-12-02 on all 167 saves, game 1.2.0.1 and 2.1.0): one CSHF record of
  Player.dat holds two arrays `[u8 24][24 x u32]` back to back, indexed by the game's ESkill enum
  (mappings: 0 Melee, 1 Guns, 2 Sneak, 3 Lockpick, 4 Engineering, 5 Explosives, 6 Hack, 7 Medical,
  8 Science, 9 Observation, 10 Speech, 11 Leadership; 12-23 are sub-skills, 0 on every save). The
  first array is 0 on every save (meaning unknown); the second holds the skill points the player
  put in. After the respec of 2026-12-02 it read Guns 5, Speech 5, Observation 4, Lockpick 3,
  Hack 3, Medical 3, Leadership 2, Engineering 1, exactly what the game's skill screen showed.
  Specialized skills (picked at character creation, +2 each, `Brilliant` gives a third) are a list
  `[u32 0][u32 n][n x u8 ESkill][u32 0]` in the same record: Guns, Observation, Speech on every
  save up to the respec, none after it. With it the 2026-11-30 save reads Guns 4, Speech 4,
  Observation 2, Lockpick 2, the values written down from the game that day. Bonuses from gear,
  consumables and companions are not in the save (the game adds them at runtime).
- Traits: `/Game/Blueprints/Traits/<Name>Trait` paths in Player.dat (Brilliant, Witty, Sickly on
  the saves checked, the three the player picked).
- Player level: not in SaveGame.dat but in `Metadata.dat` next to it (the load menu's data):
  `[u32 5]["GMHF"]...` then at byte 29 `[u32 len][slot name]` (the save folder's name),
  `[u32 ?][u32 len][character name][u32 level]`. Checked 2026-12-04 on all 377 save copies: 1 on
  the first save, 6 at the respec of 2026-12-02, 8 on 2026-12-04 (the level the player gave from
  the game that day), never lower than an earlier save. The level-ups 6 -> 7 and 7 -> 8 each added
  4 points to the skills; up to level 5 it was 2 per level-up (why it changed: not checked).
- Perks bought: Player.dat lists the player's objects as `[u32 0][u32 len][path][u32 len][class_C]`;
  the `/Game/Blueprints/Perks/Player/Perk_Player_<Name>` entries BEFORE the first
  `/Game/Blueprints/Traits/` entry are the perks bought. Checked 2026-12-04 on all 377 save copies
  against the notes: Space Ranger from 29.11., + Sharpshooter 30.11., Sharpshooter, Commando and
  Crabble Rancher after the respec of 2026-12-02, + Space Ranger 2026-12-04 (the player's own
  reports each time). Perk_Player entries after the traits are other perks the player has marked:
  on 30.11. they plus the bought ones were exactly the 10 favorites of the game's Perks screen.
  Internal names can differ from the game's: TwoBirdsOneBullet is Trick Shot and APRounds is
  Penetrating Shots (their packages hold those names' text ids). Reward perks (Perks/Reward/) are
  left out.
- Equipped weapons, armor, helmet and accessory: one record of entry indices, see equipped().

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


PINNED = next((Path(a.split("=", 1)[1]) for a in sys.argv if a.startswith("--save=")), None)


def latest_save():
    """The newest SaveGame.dat, or the one given with --save=PATH (tests on a backed-up save)."""
    if PINNED:
        return PINNED
    return max(SAVES.glob("*/SaveGame.dat"), key=os.path.getmtime)


def _fstring(b, i):
    """(text, offset after it) of an Unreal FString at i: [i32 len incl. NUL], negative = UTF-16."""
    (n,) = struct.unpack_from("<i", b, i)
    if n >= 0:
        if not 0 < n <= 256:
            raise ValueError(f"string length {n} at {i}")
        return b[i + 4 : i + 3 + n].decode("ascii"), i + 4 + n
    if n < -256:
        raise ValueError(f"string length {n} at {i}")
    return b[i + 4 : i + 2 - 2 * n].decode("utf-16-le"), i + 4 - 2 * n


def player_level(save_dir):
    """Player level from `Metadata.dat` in a save folder (see the docstring above)."""
    b = (Path(save_dir) / "Metadata.dat").read_bytes()
    if b[4:8] != b"GMHF":
        raise ValueError("Metadata.dat: no GMHF header")
    _slot, i = _fstring(b, 29)
    _name, i = _fstring(b, i + 4)
    (lvl,) = struct.unpack_from("<I", b, i)
    if not 1 <= lvl <= 100:
        raise ValueError(f"Metadata.dat: level {lvl}")
    return lvl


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


def map_code(p):
    """Internal code of the map the player is on (e.g. 0201_PI): `<code>_AreaMusicData` in
    Player.dat, one per save on the saves checked (2026-11-29, 2026-12-01). The game's own name for
    the map is not read here."""
    m = re.search(rb"([A-Za-z0-9_]+)_AreaMusicData", p)
    return m.group(1).decode() if m else None


def level(d):
    """The persistent level a save is in, named in LevelRefs.dat, without its _P (e.g. 0201_PI),
    or None."""
    e = entries(d)
    if "LevelRefs.dat" in e:
        st, sz = e["LevelRefs.dat"]
        m = re.search(rb"/Game/Maps/[A-Za-z0-9_/]+/([A-Za-z0-9_]+?)(?:_P)?\x00", d[st : st + sz])
        if m:
            return m.group(1).decode()
    return None


def region(d):
    """Map code of a whole save: the persistent level (level()), else map_code(Player.dat). Every
    persistent level imports exactly one MapInformation, the map the game shows there
    (worldmap.map_package). The area music can belong to the place around a level: on 2026-12-04,
    of 374 backed-up saves all had LevelRefs.dat with one level; level and music agreed on 350,
    20 autosaves after a fast travel had no music, and they differed on 3 saves in a level of its
    own inside a region (music of the region) and 1 intro-ship save (music of the player ship)."""
    return level(d) or map_code(player(d))


def _records(p):
    for m in re.finditer(rb"\x05\x00\x00\x00CSHF\x00", p):
        _rid, _ver, _unk, ln = struct.unpack_from("<4I", p, m.start() + 9)
        yield m.start() + 25, ln


ENTRY_HEAD = re.compile(rb"\x02\x00\x00\x00\x01\x00\x00\x00(.{4})\x01\x0b\x01\x00", re.S)


def _class_list(p):
    """Classes after PlayerInventoryComponent up to the first /Script/ class: [(path, class)]."""
    return _class_list_span(p)[0]


def _class_list_span(p):
    """(_class_list, start, end) - the byte range the list takes in Player.dat."""
    k = p.find(b"PlayerInventoryComponent\x00")
    if k < 0:
        raise ValueError("no PlayerInventoryComponent")
    q = start = k + len("PlayerInventoryComponent") + 1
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
    return out, start, q


def inventory(p):
    """Inventory entries: dict(id, path, cls, kind, count, condition, junk, mod, mods)."""
    rec = None
    for a, ln in _records(p):
        # third byte 0b up to 1.2.0.1, 0c from 2.1.0: not checked, the entry head identifies it
        if p[a : a + 2] == b"\x01\x02":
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
        if sh == 1:  # mod item: no kind byte, count at +64
            kind, count = 1, struct.unpack_from("<I", e, 64)[0]
        else:
            kind = e[63 + sh]
            count = struct.unpack_from("<I", e, 64 + sh)[0] if kind == 1 and len(e) == 84 + sh else 1
        raw.append(
            {
                "id": oid,
                "junk": bool(e[30 + sh] & 4),
                "mod": sh == 1,
                "kind": {1: "stack", 2: "gear"}.get(kind, f"?{kind}"),
                "count": count,
                "condition": struct.unpack_from("<f", e, 64 + sh)[0] if kind == 2 else None,
                "_tail": e[64 + sh : -8],
            }
        )
    classes = _class_list(p)
    base = min(r["id"] for r in raw)
    own = {r["id"] for r in raw}
    installed = {base + i for i, (path, _c) in enumerate(classes) if base + i not in own and "/Mods/" in path}
    out = []
    for r in raw:
        i = r["id"] - base
        if not (0 <= i < len(classes)):
            raise ValueError(f"id {r['id']} outside the class list ({len(classes)})")
        r["path"], r["cls"] = classes[i]
        tail = r.pop("_tail")
        ids = {struct.unpack_from("<I", tail, k)[0] for k in range(0, len(tail) - 3)}
        r["mods"] = [classes[m - base][0] for m in sorted(ids & installed)] if r["kind"] == "gear" else []
        out.append(r)
    return out


INHALER = re.compile(rb"(.{4})(/Game/Blueprints/Item/Inhaler/[A-Za-z0-9_/]+)\x00(.{4})([A-Za-z0-9_]+_C)\x00", re.S)


def inhaler_items(p):
    """Inhaler items in use (primers): equipment objects outside the inventory class list, each a
    stack of 1. Same dict shape as inventory() entries, id None."""
    _cl, start, end = _class_list_span(p)
    out = []
    for m in INHALER.finditer(p):
        path, cls = m.group(2).decode(), m.group(4).decode()
        if start <= m.start() < end:  # an inventory entry, already in inventory()
            continue
        if struct.unpack("<I", m.group(1))[0] != len(path) + 1 or struct.unpack("<I", m.group(3))[0] != len(cls) + 1:
            continue
        out.append({"id": None, "path": path, "cls": cls, "kind": "stack", "count": 1, "condition": None,
                    "junk": False, "mod": False, "mods": []})
    return out


SKILLS = ["Melee", "Guns", "Sneak", "Lockpick", "Engineering", "Explosives", "Hack", "Medical", "Science",
          "Observation", "Speech", "Leadership"]  # ESkill 0-11
SPECIALIZED_BONUS = 2
# 2 specialized skills, 3 with Brilliant; a 1-byte list also matches elsewhere in the record
# (2026-12-02: after the respec one read as Melee)
SPECIALIZED = re.compile(rb"\x00\x00\x00\x00([\x02\x03])\x00\x00\x00", re.S)


def _skill_arrays(p):
    """(record bytes, offset of the first [u8 24]) of the skill arrays; exactly one per save."""
    hits = []
    for a, ln in _records(p):
        r = p[a : a + ln]
        for i in range(len(r) - 196):
            if r[i] == 24 and r[i + 97] == 24:
                v = struct.unpack_from("<24I", r, i + 1) + struct.unpack_from("<24I", r, i + 98)
                if all(x <= 40 for x in v):
                    hits.append((r, i))
    if len(hits) != 1:
        raise ValueError(f"skill arrays: {len(hits)} candidates")
    return hits[0]


def skills(p):
    """{skill name: level} = points put in + SPECIALIZED_BONUS for specialized skills. Gear,
    consumable and companion bonuses are not counted (not in the save)."""
    r, i = _skill_arrays(p)
    points = struct.unpack_from(f"<{len(SKILLS)}I", r, i + 98)
    spec = []
    for m in SPECIALIZED.finditer(r):
        n = m.group(1)[0]
        b = r[m.end() : m.end() + n]
        if len(set(b)) == n and all(x < len(SKILLS) for x in b) and r[m.end() + n : m.end() + n + 4] == b"\0\0\0\0":
            spec.append(b)
    # one list up to the respec, none after; more than one: unknown which, so no bonus (a check can
    # then show as locked when it isn't, never the other way round)
    spec = set(spec[0]) if len(spec) == 1 else set()
    return {name: points[k] + (SPECIALIZED_BONUS if k in spec else 0) for k, name in enumerate(SKILLS)}


def traits(p):
    """Names of the player's traits (e.g. Brilliant)."""
    return sorted({m.group(1).decode() for m in re.finditer(rb"/Game/Blueprints/Traits/([A-Za-z0-9]+?)Trait\x00", p)})


PERK = re.compile(rb"\x00\x00\x00\x00.\x00\x00\x00/Game/Blueprints/Perks/Player/Perk_Player_([A-Za-z0-9_]+)\x00", re.S)


def perks(p):
    """Internal names of the perks bought (e.g. SpaceRanger), see the docstring above."""
    t = p.find(b"/Game/Blueprints/Traits/")
    if t < 0:
        raise ValueError("perks: no traits in Player.dat")
    return [m.group(1).decode() for m in PERK.finditer(p, 0, t)]


# gear slots (second list of the equipment record): only these were filled on the saves checked
GEAR_SLOTS = {0: "Armor", 1: "Helmet", 5: "Accessory"}


def equipped(p):
    """{inventory entry index: slot name} of what the player has equipped ("Weapon 1".."Weapon 4",
    "Armor", "Helmet", "Accessory"); the index is the position in the list inventory() returns.

    One CSHF record of Player.dat (payload `01 02 16`) holds `[3 x u32 ?][u32 4][4 x i32 weapon
    slots][u32 12][12 x i32 gear slots]`, -1 = empty (the locked 4th weapon slot). Checked
    2026-12-05: exactly one such record on all 734 save copies, every index inside the inventory;
    the weapon slots always pointed to Weapon_ items, gear slot 0 to armor, 1 to a helmet, 5 to an
    accessory, no other gear slot was used. On the newest save the three weapon slots were the
    weapons in slots 1, 2 and 3 of the game's equipment screen (Vatra's screenshot, 2026-12-05),
    and over the day's saves the slots changed when he swapped a shotgun, a rifle and the armor.
    The first three numbers vary (0-2, sometimes -1); what they mean was not checked."""
    hits = []
    for a, ln in _records(p):
        if p[a : a + 2] == b"\x01\x02" and ln >= 87:
            if struct.unpack_from("<I", p, a + 15)[0] == 4 and struct.unpack_from("<I", p, a + 35)[0] == 12:
                hits.append(a)
    if len(hits) != 1:
        raise ValueError(f"equipment record: {len(hits)} candidates")
    a = hits[0]
    out = {}
    for k, i in enumerate(struct.unpack_from("<4i", p, a + 19)):
        if i >= 0:
            out[i] = f"Weapon {k + 1}"
    for k, i in enumerate(struct.unpack_from("<12i", p, a + 39)):
        if i >= 0:
            out[i] = GEAR_SLOTS.get(k, f"Gear slot {k + 1}")
    return out


EQUIP = re.compile(r"/(?:WEAP|Armor)/")


def check(path):
    """Gear must be a weapon or armor, and a stack of more than one must not be gear."""
    inv = inventory(player(load(path)))
    bad = []
    for r in inv:
        is_equip = bool(EQUIP.search(r["path"])) and "/Ammo/" not in r["path"] and "/Mods/" not in r["path"]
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
    p = player(load(latest_save()))
    for r in inventory(p) + inhaler_items(p):
        extra = f"x{r['count']}" if r["kind"] == "stack" else r["kind"]
        print(r["id"], "J" if r["junk"] else " ", r["cls"], extra)


if __name__ == "__main__":
    main()
