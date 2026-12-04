"""Quest items and collectibles in the world, for the region map: where they lie, and whether you
have already taken them. Shown only where the fog of war is lifted. Read-only.

From the game files (once per region and game build, cache/worlditems/<code>.pkl):
- The region's persistent level (<code>_P.umap) lists its world partition streaming cells
  (WorldPartitionRuntimeLevelStreamingCell: DataLayers, bIsHLOD, LevelStreaming -> PackageNameToLoad)
  and its data layer instances (InitialRuntimeState: none = unloaded, 1 = loaded, 2 = activated).
  Cells that belong to a data layer that isn't activated from the start hold the world of later
  story events and are left out (the save's own data layer state is not read yet).
- A cell package that imports a quest item or collectible is read: actors whose own class is such
  a pickup (World/Pickups/QuestItems/..., World/Pickups/Collectibles/...), generic Pickup actors
  whose DefaultItemStack names such an item, and InventoryComponents (containers, corpses) whose
  DefaultItemStacks or Items name one. Items that come from loot tables or that characters carry
  are not included, nor are actors you can only Examine (see _examinable). The position is the actor's root SceneComponent (RelativeLocation, cm); the
  actor's save identity is its ObsidianIDComponent ID (a GUID).

From the newest save:
- The region's level state (<code>_P_<hash>.dat) has a record per actor the game has loaded:
  [16-byte GUID][u32 2][u32 size][u32 5]"ASHF"... The byte after `01 02 01 07` in it is 1 while a
  pickup lies there and 0 once it's switched off. Checked 2026-12-02: a quest pickup went from 1
  to 0 between two saves while the player stood 22 m from it and the item appeared in the
  inventory. Collectible pickups are removed instead: their record goes and their GUID joins the
  list at the end of the level state (see destroyed). A record can also mark the actor hidden
  (see hidden): a picked-up quest pickup, or one that isn't out in the world (yet). Items whose
  pickup or container is destroyed, hidden or switched off are left out. An actor in none of
  these hasn't been touched.
- Items in containers count as taken when the container has no stack left in the save or in any
  copy in save-backups/ (see emptied, ever_emptied), or when the item is in the inventory now or in
  any copy. Which item
  a saved container entry is, isn't decoded yet.
- Explored: the item's spot is lifted in the fog of war. Inside the bounds of a sub-floor (town,
  cave, building) only that floor's fog counts, so a cave under explored ground stays hidden.

Not checked yet: whether a quest pickup that a quest switches on later is already in its cell
from the start; items in interiors with several floors.

Usage:
  python worlditems.py [code]    # counts for the newest save (no item names)
"""

import math
import pickle
import re
import struct
import threading
import time
from pathlib import Path

import game
import props
import save as ts
import usmap
from iostore import ZenPackage

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "cache" / "worlditems"
BACKUPS = ROOT / "save-backups"
# Items the player can't get any more and asked to drop from the map: {"guids": [hex], "why": {hex: text}}.
# 2026-12-02: a key that stays in the air where a platform used to be once a quest lowers it (the
# key isn't in the platform's data layer).
REMOVED = CACHE / "removed.json"


def removed():
    import json

    try:
        return set(json.loads(REMOVED.read_text(encoding="utf-8")).get("guids", []))
    except (OSError, ValueError):
        return set()
CATS = (("quest", re.compile(r"/QuestItem", re.I)),
        ("collectible", re.compile(r"/Item/Collectibles/|/Pickups/Collectibles/", re.I)))
ANY = re.compile("|".join(p.pattern for _c, p in CATS), re.I)
RECORD = re.compile(rb"(.{16})\x02\x00\x00\x00(.{4})\x05\x00\x00\x00ASHF", re.S)
FLAG = re.compile(rb"\x01\x02\x01\x07(.)", re.S)


def category(path):
    return next((c for c, p in CATS if p.search(path)), None)


# --- game files -----------------------------------------------------------------------------

class _Pkg:
    def __init__(self, raw):
        self.z = z = ZenPackage(raw)
        self.imp = z.imported_packages()
        n = (z.export_map_off - z.import_map_off) // 8
        self.imap = struct.unpack_from(f"<{n}Q", z.data, z.import_map_off)
        self.level = next((i for i, e in enumerate(z.exports) if e["name"] == "PersistentLevel"), None)
        self.children = {}
        for i, e in enumerate(z.exports):
            self.children.setdefault(e["outer"], []).append(i)

    def cls(self, idx):
        if idx >> 62 == 1:
            return props.script().get(idx)
        if idx >> 62 == 2:
            return self.imp[(idx >> 32) & 0x3FFFFFFF]
        return None

    def ref(self, r):
        """Package path of an object reference (FPackageIndex) or soft path."""
        if isinstance(r, str):
            return r
        if r < 0:
            return self.cls(self.imap[-r - 1])
        if r > 0:
            return self.cls(self.z.exports[r - 1]["class"])
        return None

    def read(self, i, native):
        schema = usmap.mappings().schema(native)
        v = props.Reader(self.z.export_data(self.z.exports[i]), self.z.names).properties(schema)
        return {schema[k][0]: x for k, x in v.items()}

    def actor(self, i):
        for _ in range(12):
            o = self.z.exports[i]["outer"]
            if o >> 62 or o == self.level:
                return i
            i = o
        return i

    def native(self, i):
        c = self.cls(self.z.exports[i]["class"]) or ""
        return c.rsplit(".", 1)[-1] if c.startswith("/Script/") else None

    def place(self, a):
        """(x, y, z) in cm of the actor's root component, and its save GUID."""
        loc, guid = None, None
        for j in self.children.get(a, []):
            n = self.native(j)
            if n == "ObsidianIDComponent":
                guid = self.read(j, n).get("ID")
            elif n and n.endswith("Component") and usmap.mappings().schema(n):
                try:
                    v = self.read(j, n)
                except Exception:
                    continue
                if "RelativeLocation" in v and ("AttachParent" not in v or loc is None):
                    loc = struct.unpack("<3d", v["RelativeLocation"])
        return loc, guid


def _refs(v, out):
    if isinstance(v, tuple) and len(v) == 2 and v[0] == "obj":
        out.append(v[1])
    elif isinstance(v, dict):
        for x in v.values():
            _refs(x, out)
    elif isinstance(v, (list, tuple)):
        for x in v:
            _refs(x, out)
    elif isinstance(v, str):
        out.append(v)
    return out


def _scan_cell(p):
    """[(actor export, item path, where)] of one cell package."""
    found = []
    for i, e in enumerate(p.z.exports):
        c = p.cls(e["class"]) or ""
        if ANY.search(c) and p.actor(i) == i:
            found.append((i, c, "ground"))
            continue
        n = c.rsplit(".", 1)[-1] if c.startswith("/Script/") else None
        if n == "Pickup":
            try:
                v = p.read(i, n)
            except Exception:
                continue
            for r in _refs([v.get("DefaultItemStack"), v.get("ItemStk")], []):
                path = p.ref(r)
                if path and ANY.search(path):
                    found.append((i, path, "ground"))
        elif n == "InventoryComponent":
            try:
                v = p.read(i, n)
            except Exception:
                continue
            for r in _refs([v.get("DefaultItemStacks"), v.get("Items")], []):
                path = p.ref(r)
                if path and ANY.search(path):
                    found.append((p.actor(i), path, "container"))
    return found


def _landmarks(p):
    """[(x, y, z cm, lowercase text)] of the cell's actors: actor name and static mesh name, e.g.
    "ts_core_ext_roof_4m_172 prot_crate_roof_4m"."""
    out = []
    for a, e in enumerate(p.z.exports):
        if e["outer"] != p.level:
            continue
        loc, mesh = None, ""
        for j in p.children.get(a, []):
            n = p.native(j)
            if not n or not n.endswith("Component") or not usmap.mappings().schema(n):
                continue
            try:
                v = p.read(j, n)
            except Exception:
                continue
            if v.get("RelativeLocation") and ("AttachParent" not in v or loc is None):
                loc = struct.unpack("<3d", v["RelativeLocation"])
            if n == "StaticMeshComponent" and v.get("StaticMesh") and not mesh:
                mesh = (p.ref(v["StaticMesh"][1]) or "").rsplit("/", 1)[-1]
        if loc:
            out.append((*loc, f"{e['name']} {mesh}".lower()))
    return out


CONTAINER_WORDS = (("corpse", "on a body"), ("chest", "in a chest"), ("bag", "in a bag"),
                   ("crate", "in a crate"), ("locker", "in a locker"), ("safe", "in a safe"))


def spot(pos, marks, where, actor_name=""):
    """Short hint where the item is, from what lies around it in the level (cm; checked 2026-12-02
    on a collectible on a roof: roof tiles 1.9 m below it, wall tops 2.9 m below)."""
    x, y, z = pos
    near = [(math.hypot(mx - x, my - y) / 100, (mz - z) / 100, t) for mx, my, mz, t in marks]

    def has(pat, h, lo, hi):
        return any(d <= h and lo <= dz <= hi and pat.search(t) for d, dz, t in near)

    parts = []
    if where == "container":
        a = actor_name.lower()
        parts.append(next((s for w, s in CONTAINER_WORDS if w in a), "in a container"))
    if where == "ground":  # what it lies on, if anything
        for pat, h, lo, text in SUPPORTS:
            if has(pat, h, lo, 0.3):
                parts.append(text)
                break
    # interior pieces around it win over a roof below: an upper floor stands on the roof of the one
    # below (a table "on a roof" was a table upstairs)
    if has(INSIDE, 4, -1, 6):
        parts.append("indoors")
    elif has(ROOF, 3, -3.5, 0.2):
        parts.append("on a roof")
    elif where == "ground":
        parts.append("outdoors")
    return ", ".join(parts)


# whole words in actor and mesh names ("portable" is no table; tile kit interiors are *_int_*)
ROOF = re.compile(r"roof")
INSIDE = re.compile(r"(?<![a-z])int(?![a-z])|interior|ceil")
SHELF = re.compile(r"(?<![a-z])shel(?:f|ves)")
TABLE = re.compile(r"(?<![a-z])(?:side|coffee|dining|lab|office|work|end)?(?:tables?|desks?|counters?|workbench)(?![a-z])")
CRATE = re.compile(r"(?<![a-z])(?:box|boxes|crates?|pallets?)(?![a-z])")
BARREL = re.compile(r"(?<![a-z])barrels?(?![a-z])")
# (pattern, max horizontal m, lowest m below the item, text); checked 2026-12-02 on a collectible
# 12 m above the player that looked like it floated: farm boxes 0.1 m away, 0.5 and 1.0 m below
SUPPORTS = ((SHELF, 1.2, -2, "on a shelf"), (TABLE, 1.2, -1.5, "on a table"),
            (CRATE, 1.0, -1.5, "on a crate"), (BARREL, 1.0, -1.5, "on a barrel"))


EXAMINE_DIR = re.compile(r"/Examinables/", re.I)
_exam = {}  # blueprint path -> examine-only


def _examinable(s, lower, path, depth=0):
    """True for actors you can only look at (Examine), not take. Checked 2026-12-02: two models on
    the player ship that the map showed as quest items offer only Examine in the game; both are
    blueprints in a QuestItems/.../Examinables/ folder whose parent class is ExaminableActorBase_BP.
    Across the game files 39 blueprints have that parent and 41 lie in such a folder (40 of them on
    the ship); either one counts. The one in that folder with another parent (an interactable) is
    left out by the folder name only, not checked in the game."""
    if EXAMINE_DIR.search(path) or re.search(r"/ExaminableActorBase", path, re.I):
        return True
    if depth > 6 or not path.startswith("/Game/"):
        return False
    if path not in _exam:
        _exam[path] = False
        idx = lower.get("../../../arkansas/content/" + path[len("/Game/"):].lower() + ".uasset")
        if idx is not None:
            p = _Pkg(s.read_chunk(idx))
            for i in range(len(p.z.exports)):
                e = p.z.export_entry(i)
                if (p.cls(e["class_index"]) or "").endswith("BlueprintGeneratedClass"):
                    parent = p.cls(e["super_index"]) or ""
                    _exam[path] = _examinable(s, lower, parent, depth + 1)
                    break
    return _exam[path]


def _scan(code):
    s = game.store()
    lower = {k.lower(): i for k, i in s.files.items()}
    want = f"/{code.lower()}_p.umap"
    key = next((k for k in lower if k.endswith(want)), None)
    if key is None:
        return []
    main = _Pkg(s.read_chunk(lower[key]))
    layers, cells = {}, []
    for i, e in enumerate(main.z.exports):
        n = main.native(i)
        if n in ("DataLayerInstanceWithAsset", "DataLayerInstance"):
            layers[e["name"]] = main.read(i, n).get("InitialRuntimeState") or 0
        elif n == "WorldPartitionRuntimeLevelStreamingCell":
            cells.append(main.read(i, n))
    live = []  # (package index, starts active, content bounds (minx, miny, minz, maxx, maxy, maxz) cm)
    for c in cells:
        if c.get("bIsHLOD"):
            continue
        ls = c.get("LevelStreaming")
        if not ls or ls[1] <= 0:
            continue
        pkg = main.read(ls[1] - 1, "WorldPartitionLevelStreamingDynamic").get("PackageNameToLoad")
        names = (c.get("DataLayers") or {}).get("DataLayers") or []
        idx = lower.get("../../../arkansas/content/" + pkg[len("/Game/"):].lower() + ".umap") if pkg else None
        if idx is None:
            continue
        box = None
        rd = c.get("RuntimeCellData")
        if rd and rd[1] > 0:
            b = main.read(rd[1] - 1, "WorldPartitionRuntimeCellDataHashSet").get("ContentBounds")
            box = struct.unpack("<6d", b[:48]) if b else None
        live.append((idx, all(layers.get(n) == 2 for n in names), box))
    out = []
    for idx, start, _box in live:
        p = _Pkg(s.read_chunk(idx))
        if not any(ANY.search(n) for n in p.imp):
            continue
        for a, path, where in _scan_cell(p):
            if _examinable(s, lower, path):
                continue
            loc, guid = p.place(a)
            if loc is not None:
                out.append({"item": path, "cat": category(path), "where": where, "pos": loc,
                            "guid": guid, "start": start, "_actor": p.z.exports[a]["name"]})
    # what lies around an item may sit in a neighbouring cell (2026-12-02: the boxes under a
    # collectible were in another cell than the collectible), so read every cell that starts
    # active and whose content reaches within 8 m of the item
    marks = {}
    for it in out:
        x, y, _z = it["pos"]
        near = []
        for idx, start, box in live:
            if not start or box is None:
                continue
            # 2D grid cells (bIs2D) carry 0 for both z bounds, so only x and y are compared
            if box[0] - 800 <= x <= box[3] + 800 and box[1] - 800 <= y <= box[4] + 800:
                if idx not in marks:
                    marks[idx] = _landmarks(_Pkg(s.read_chunk(idx)))
                near += marks[idx]
        it["spot"] = spot(it["pos"], near, it["where"], it.pop("_actor"))
    return out


def static(code):
    """Items of a region from the game files, cached per game build and this file."""
    import hashlib

    h = hashlib.sha1((game.game_version() + code).encode() + Path(__file__).read_bytes()).hexdigest()[:16]
    f = CACHE / f"{code}-{h}.pkl"
    if f.exists():
        return pickle.loads(f.read_bytes())
    items = _scan(code)
    CACHE.mkdir(parents=True, exist_ok=True)
    for old in CACHE.glob(f"{code}-*.pkl"):
        old.unlink()
    tmp = f.with_suffix(".tmp")
    tmp.write_bytes(pickle.dumps(items))
    tmp.replace(f)
    return items


# --- save -----------------------------------------------------------------------------------

_had = {}  # backup folder -> set of item paths in its inventory
_empty = {}  # (backup folder, region) -> GUIDs of containers emptied in it


def _inventory_paths(d):
    return {it["path"] for it in ts.inventory(ts.player(d))}


def _backups(code):
    """Reads every copy in save-backups/ not read yet (each one once per region)."""
    for f in BACKUPS.glob("*/SaveGame.dat") if BACKUPS.exists() else []:
        k = f.parent.name
        if k in _had and (k, code) in _empty:
            continue
        try:
            d = ts.load(f)
            _had[k] = _inventory_paths(d)
            _empty[(k, code)] = emptied(_level(d, code))
        except Exception:
            _had.setdefault(k, set())
            _empty[(k, code)] = set()


def ever_had(d, code):
    """Item paths in the inventory of this save and of every copy in save-backups/."""
    _backups(code)
    return set(_inventory_paths(d)).union(*_had.values())


def ever_emptied(d, code):
    """GUIDs of containers emptied in this save or in any copy in save-backups/. Added 2026-12-04
    for the body whose loose stacks were taken on 2026-11-29, which from 2026-12-02 23:36 on read
    like a container never opened. That was the reader, not the save: its block went from version
    0b to 0c and the old reader only knew 0b (2026-12-05: with inventory_block it is emptied in
    every copy from 2026-11-29 22:19 on, 667 of 671). Kept as a safety net."""
    _backups(code)
    return emptied(_level(d, code)).union(*(v for (_k, c), v in _empty.items() if c == code))


def _level(d, code):
    e = ts.entries(d)
    k = next((k for k in e if k.startswith(f"{code}_P_")), None)
    if k is None:
        return b""
    st, sz = e[k]
    return d[st : st + sz]


def flags(lvl):
    """{guid: state byte} of the actor records in a region's level state."""
    out = {}
    for m in RECORD.finditer(lvl):
        (size,) = struct.unpack("<I", m.group(2))
        f = FLAG.search(lvl, m.start() + 24, m.start() + 24 + size)
        out[m.group(1)] = f.group(1)[0] if f else None
    return out


ACTOR_HEAD = b"\xf4\x03\x00\x00\x01\x05"


def hidden(lvl):
    """GUIDs of actors the save marks hidden. After `f4 03 00 00 01 05` in the record's ASHF part:
    [u32 has transform][6 doubles: position cm, rotation, when 1][u32 hidden]. Checked 2026-12-02:
    the quest pickup picked up between 16:26 and 16:29 went from 0 to 1, with a position equal to
    the level data; two quest pickups that the player couldn't find at their spots had 1 in every
    save copy."""
    out = set()
    for m in RECORD.finditer(lvl):
        (size,) = struct.unpack("<I", m.group(2))
        a = lvl.find(ACTOR_HEAD, m.start() + 24, m.start() + 24 + min(size, 64))
        if a < 0:
            continue
        q = a + len(ACTOR_HEAD)
        (has_t,) = struct.unpack_from("<I", lvl, q)
        if has_t > 1:
            continue
        q += 4 + (48 if has_t else 0)
        if struct.unpack_from("<I", lvl, q)[0] == 1:
            out.add(m.group(1))
    return out


def destroyed(lvl):
    """GUIDs of actors removed from the world (a picked-up collectible): the level state ends
    with [u32 n][n x 16-byte GUID][u32 m][m x 16-byte GUID][u32 0], and the first list is the one.
    Checked 2026-12-02 on two collectibles: their record went away and their GUID showed up in the
    first list in the save where the item entered the inventory.
    The second list is mostly empty, so the tail used to be read as 8 zero bytes. Across the 656
    save backups (2026-12-04) it was not empty in 2 saves before (4 GUIDs on 0201_PI on 2026-12-02 16:12,
    one save on 0203_Vox) and in every save on 0201_PI since the autosave of 2026-12-04 23:27 (one
    GUID); there the old reading found no list at all, and every picked-up collectible came back on
    the map. On those 2415 level states the new reading gives the old result wherever the old one
    found a list. The one GUID still has a record in the level state (state byte 0), so the second
    list isn't removed actors; what it holds isn't known, and it isn't used."""
    u32 = lambda q: struct.unpack_from("<I", lvl, q)[0]  # noqa: E731
    end = len(lvl) - 4
    if end < 8 or u32(end) != 0:
        return set()
    for m in range(0, min(100000, (end - 4) // 16 + 1)):
        q2 = end - 16 * m - 4
        if u32(q2) != m:
            continue
        for n in range(0, min(100000, (q2 - 4) // 16 + 1)):
            q = q2 - 16 * n - 4
            if u32(q) == n:
                return {lvl[q + 4 + 16 * i : q + 20 + 16 * i] for i in range(n)}
    return set()


SUB = re.compile(rb"\x05\x00\x00\x00CSHF\x00")
INV_VERSIONS = (0x0B, 0x0C)  # a new version byte after a patch must be checked and added here
ENTRY = re.compile(rb"\x02\x00\x00\x00\x01\x00\x00\x00.{4}(\x02?)\x01\x0b\x01\x00", re.S)


def inventory_block(lvl, st, end):
    """(payload start, payload end, count) of the inventory sub-record in the actor record
    lvl[st:end], or None. An actor record holds sub-records `05 00 00 00 "CSHF" 00` [u32 type][u32]
    [u32 index][u32 len][payload]; the inventory payload is `01 02 <version>` [u32 count], then
    either the entries from +15 on (as in Player.dat: kind byte at +63, 1 = stack, 2 = gear; a mod
    item has one extra byte 02 after its id and no kind byte, it is a stack) or, with count 0,
    [u32][u32][u32 1] and zeros (len 47, 51, 52 or 56). Checked 2026-12-05 on every 5th copy in
    save-backups/ (134 copies, 494 level states): in each level state exactly one type number has
    entries at +15, every other payload of that type is such an empty block, and no payload of
    another type looks like one; on all 670 copies the entries found match the count in every
    block. The version byte (third byte) is 0b in every copy and 0c from the first save on game
    2.1.0 (2026-12-02 22:46) on; saves since then hold both. Other record types start `01 02 0b` or
    `01 02 0c` too, so the version alone doesn't find the block, and payloads `01 02 01` of another
    type can look like an empty block, so the version is checked (INV_VERSIONS)."""
    for s in SUB.finditer(lvl, st, end):
        ln = struct.unpack_from("<I", lvl, s.end() + 12)[0]
        p = s.end() + 16
        if ln < 19 or p + ln > end or lvl[p : p + 2] != b"\x01\x02" or lvl[p + 2] not in INV_VERSIONS:
            continue
        (count,) = struct.unpack_from("<I", lvl, p + 3)
        if (count and ENTRY.match(lvl, p + 15)) or (not count and struct.unpack_from("<I", lvl, p + 15)[0] == 1):
            return p, p + ln, count
    return None


def emptied(lvl):
    """GUIDs of containers (chests, bodies) the player has taken the loose items from: the record
    holds an inventory block (see inventory_block) with no stack left, only gear or nothing. Checked
    2026-12-02 on a body whose two default stacks (a quest item and a drug) were taken between two
    saves: the block went from 2 stacks + 2 gear to 2 gear. A container without the block hasn't
    been opened. Taking only some stacks isn't seen."""
    out = set()
    for m in RECORD.finditer(lvl):
        (size,) = struct.unpack("<I", m.group(2))
        b = inventory_block(lvl, m.start() + 24, m.start() + 24 + size)
        if b is None:
            continue
        p, end, _count = b
        kinds = [1 if e.group(1) else lvl[e.start() + 63] for e in ENTRY.finditer(lvl, p + 15, end)]
        if 1 not in kinds:
            out.add(m.group(1))
    return out


def gone(d, code):
    """GUIDs of actors that can't be found in the world now: destroyed, hidden, or switched off
    (state 0)."""
    lvl = _level(d, code)
    return destroyed(lvl) | hidden(lvl) | {g for g, f in flags(lvl).items() if f == 0}


class Explored:
    """Is a world spot (cm) lifted in the fog of war of a save?"""

    def __init__(self, d, code):
        import worldmap

        self.code = code
        self.floors = []
        for f in worldmap.floors(code):
            fg = worldmap.fog(d, code, f)
            self.floors.append((f, fg))
        self.default = max(self.floors, key=lambda x: _area(x[0]["bounds"]), default=(None, None))
        self.stacked = bool(worldmap.stacked(code))

    @staticmethod
    def _lit(fg, x, y):
        if fg is None:
            return False
        m, b = fg
        n = m.width
        px = int((x - b[0]) / (b[2] - b[0]) * n)
        py = int((y - b[3]) / (b[1] - b[3]) * n)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if 0 <= px + dx < n and 0 <= py + dy < n and m.getpixel((px + dx, py + dy)):
                    return True
        return False

    def __call__(self, x, y, z=None):
        if self.stacked and z is not None:  # floors on top of each other: the one whose volume holds the spot
            import worldmap

            name = worldmap.floor_at(self.code, x, y, z)
            hit = [fg for f, fg in self.floors if f["floor"] == name]
            if hit:
                return self._lit(hit[0], x, y)
        subs = [(f, fg) for f, fg in self.floors if f is not self.default[0] and _inside(f["bounds"], x, y)]
        if subs:
            return any(self._lit(fg, x, y) for _f, fg in subs)
        return self._lit(self.default[1], x, y)


def _area(b):
    return abs(b[2] - b[0]) * abs(b[3] - b[1])


def _inside(b, x, y):
    return min(b[0], b[2]) <= x <= max(b[0], b[2]) and min(b[1], b[3]) <= y <= max(b[1], b[3])


def compass(dx, dy):
    """8-point direction of a world offset. North is -Y (up on the map), east +X. Checked
    2026-12-02: the north tick on the game's minimap ring sat 245 deg clockwise from the facing
    direction in a screenshot taken 2 s before a quicksave with yaw 25.7, i.e. north at yaw -89."""
    a = math.degrees(math.atan2(dx, -dy)) % 360
    return ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[round(a / 45) % 8]


def visible(code, d):
    """Items still in the world and on explored ground: [{pos, cat, where, spot, dz, dist, dir}]
    (no names; dz, dist (level) in metres and dir from where the player stood in this save)."""
    items = static(code)
    me = ts.position(ts.player(d))
    off = gone(d, code)
    dropped = removed()
    boxes = any(i["where"] == "container" for i in items)
    empty = ever_emptied(d, code) if boxes else set()
    had = ever_had(d, code) if boxes else set()
    seen = Explored(d, code)
    out = []
    for it in items:
        if not it["start"] or it["cat"] is None:
            continue
        if it["guid"] in off or it["guid"].hex() in dropped:  # pickup or container gone; removed by hand
            continue
        if it["where"] == "container" and (it["item"] in had or it["guid"] in empty):
            continue
        x, y, z = it["pos"]
        if seen(x, y, z):
            dx, dy = (it["pos"][0] - me[0]) / 100, (it["pos"][1] - me[1]) / 100
            out.append({"pos": it["pos"], "cat": it["cat"], "where": it["where"], "spot": it.get("spot", ""),
                        "dz": round((it["pos"][2] - me[2]) / 100), "dist": round(math.hypot(dx, dy)),
                        "dir": compass(dx, dy)})
    return out


# --- background state for the page ----------------------------------------------------------

_lock = threading.Lock()
_state = {"key": None, "code": None, "items": [], "error": None, "busy": False}


def current():
    """{code, items, error, pending} for the newest save's region. Worked out in the background
    (the first time per region and game build also reads the game files, about 10 s); until then
    the previous save's items, with pending=True."""
    save = ts.latest_save()
    key = (str(save), save.stat().st_mtime, REMOVED.stat().st_mtime if REMOVED.exists() else 0) if save else None
    with _lock:
        out = {k: _state[k] for k in ("code", "items", "error")} | {"pending": _state["key"] != key}
        if _state["key"] == key or _state["busy"] or key is None:
            return out
        _state["busy"] = True

    def work():
        res = {"key": key, "code": None, "items": [], "error": None}
        try:
            d = ts.load(save)
            res["code"] = ts.region(d)
            if res["code"]:
                res["items"] = visible(res["code"], d)
        except Exception as e:
            res["error"] = f"{type(e).__name__}: {e}"
        with _lock:
            _state.update(res, busy=False)

    threading.Thread(target=work, daemon=True).start()
    return out


if __name__ == "__main__":
    import collections
    import sys

    save = ts.latest_save()
    d = ts.load(save)
    code = sys.argv[1] if len(sys.argv) > 1 else ts.region(d)
    t = time.time()
    items = static(code)
    print(f"{code}: {len(items)} items in the game files ({time.time() - t:.1f} s)",
          dict(collections.Counter((i["cat"], i["where"], i["start"]) for i in items)))
    v = visible(code, d)
    print(f"visible in {save.parent.name}: {len(v)}", dict(collections.Counter((i["cat"], i["where"]) for i in v)))
