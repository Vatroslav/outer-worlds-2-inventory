"""Region map for the Map view (and the Locked view's mini maps): the game's own map image, shown only
where the fog of war in the newest save is lifted, with world positions placed on it: Locked entries,
quest items and collectibles (worlditems.py), your own markers (markers.py) and where you stood in
the newest save.

- Region code = the persistent level (save.region). Its map data is the one MapInformation package
  the level imports (map_package; the names don't always match the level's, checked 2026-12-04
  on all 28 levels named *_P under /Maps/: each imports exactly one), else
  /Game/Maps/MapInformationData/<code>_MapInformation (class MapInformation; needs the usmap
  mappings). Areas -> Floors hold MapImage, MapMinBounds and MapMaxBounds (Vector2D, cm). The
  region's own floor is the one with the largest bounds; interiors are smaller floors in the same
  world coordinates. u = (X - Min.X) / (Max.X - Min.X), v = (Y - Max.Y) / (Min.Y - Max.Y): Min.Y
  holds the bottom edge. u, v run over the drawn part of the image (content_box), not over the
  whole image (to_px, from_px; see Padding). Checked 2026-12-01 on 0201_PI with the whole image: the
  8 interior floors' bounds fall on buildings in the image, and 8 player positions from saves fall
  on lifted fog (too coarse to tell the two apart: they differ by at most 1.7 % of the map).
- Stacked floors: a building that is a level of its own has several floors with the same bounds
  (2026-12-04: 8 in the first such level; the player ship has 2). The floor shown is the one whose
  MapFloorVolume (FloorName, BrushComponent RelativeLocation/RelativeRotation/RelativeScale3D,
  BodySetup AggGeom ConvexElems VertexData) holds where you stood in the newest save (floor_for);
  checked 2026-12-04 on one save: the player stood in the ground floor's volume and on that
  floor's lifted fog. The fog of war blob is per floor, so only that floor's explored part shows,
  and items on other floors are left off the map.
- Local map (the game's Local tab): in a region that isn't stacked, the sub-floor (cave, town,
  building) whose MapFloorVolume holds where you stood in the newest save and whose own fog of war
  is lifted at that spot (local_floor) is shown above the region map, with its own fog. Checked
  2026-12-04 on one save in a cave: the position was in that cave floor's volume only, on its lifted
  fog, and the fogged floor image had the cave shape of Vatra's screenshot of the Local tab.
- Padding: every floor image checked (2026-12-04, all 36 floors of 0201_PI, 0101_JP, 0202_Tower,
  0502_PlayerShip) is framed by one uniform colour, (104, 67, 33) after decoding, from 1.7 % of the
  width on 0201_PI to half of it on a cave. The crop leaves it out. The bounds fill the drawn part
  inside it, not the whole image: on all 36 the drawn part is centred and its size is the bounds
  times one scale, 3.96 px/m at the texture's full size or 2, 4 times that (a capture padded to a
  power-of-two image); and on 2026-12-04 two saves in a cave (12:46 and 13:03) fell within 2 px of
  the player arrow on Vatra's screenshots of the game's Local map, where the whole-image mapping
  drew the 13:03 one 149 px (38 m on that map) away, outside the cave. Whether the game draws the
  frame is not checked.
- Map image: a virtual texture in the .ubulk. Header after the pixel format name: NumLayers,
  WidthInBlocks, HeightInBlocks, TileSize, TileBorderSize, TileDataOffsetPerLayer[], NumMips, Width,
  Height, ChunkIndexPerMip[], BaseOffsetPerMip[], TileOffsetData[] (Width, Height, MaxAddress,
  Addresses[], Offsets[]), three empty arrays, layer pixel format names, fallback colours, then the
  chunks (20-byte hash, u32 size, ... 37 bytes each with one layer). Codec RawGPU: tiles are plain
  DXT1, (tile + 2 * border) px square, and a mip's tiles are in Morton order. The chunk sizes add up
  to the .ubulk size exactly (0201_PI, 1.2.0.1); anything else is refused. One mip of at most
  2048 px is rebuilt into cache/assets/maps/.
- Fog of war: save blob FOW_<code>_MapInformation_<area>_<floor>_<hash>.blob. After its name: f32
  cell size (cm), u32 n, u32 bands, 4 doubles bounds (same order as the map bounds), u32 byte count,
  then bands of 8 rows: byte [(y // 8) * n + x], bit y % 8 set = cell (x, y) lifted. Byte count is
  always n * bands. A blob written by patch 2.1.0 (byte 14 of the blob 0x28 instead of 0x27) has an
  extra u32 (0 on the one checked, meaning unknown) before the byte count; blobs the game has not
  rewritten since keep the old layout (2026-12-02).
"""

import struct
import threading
from pathlib import Path

import game
import save as ts
import usmap
from iostore import ZenPackage

ROOT = Path(__file__).resolve().parent
MAPS = ROOT / "cache" / "assets" / "maps"
MAX_SIZE = 2048
PAD = 120  # px around the lifted fog in the cropped map

_lock = threading.Lock()
_info = {}
_render = {}
_pkg = {}
_vol = {}


def _level_keys(code):
    """IoStore keys of a persistent level (<code>_P.umap) and its world partition cells."""
    s = game.store()
    main = f"/{code.lower()}_p.umap"
    cells = f"/{code.lower()}_p/_generated_/"
    return [k for k in s.files if k.lower().endswith(main) or (cells in k.lower() and k.lower().endswith(".umap"))]


def map_package(code):
    """Game path of a region's MapInformation package: the one its persistent level imports, else
    /Game/Maps/MapInformationData/<code>_MapInformation."""
    if code not in _pkg:
        path = f"/Game/Maps/MapInformationData/{code}_MapInformation"
        s = game.store()
        main = f"/{code.lower()}_p.umap"
        key = next((k for k in s.files if k.lower().endswith(main)), None)
        if key is not None:
            imps = ZenPackage(s.read_chunk(s.files[key])).imported_packages()
            found = [n for n in imps if n.startswith("/Game/Maps/MapInformationData/")]
            if len(found) == 1:
                path = found[0]
        _pkg[code] = path
    return _pkg[code]


def floors(code):
    """[{image, area, floor, bounds: (minx, miny, maxx, maxy), pkg}] of every floor of a region: its
    own floor and the sub-floors (towns, caves, buildings) in the same world coordinates. pkg is the
    MapInformation package name, the start of the floors' fog of war blob names."""
    if code in _info:
        return _info[code]
    out = []
    m = usmap.mappings()
    path = map_package(code) if m else None
    raw = game.package_bytes(path) if path else None
    if raw is not None:
        import props

        z = ZenPackage(raw)
        schema = m.schema("MapInformation")
        vals = props.Reader(z.export_data(z.exports[0]), z.names).properties(schema)
        vals = {schema[k][0]: v for k, v in vals.items()}
        for area, group in vals.get("Areas") or []:
            for f in group["Floors"]:
                lo = struct.unpack("<2d", f["MapMinBounds"])
                hi = struct.unpack("<2d", f["MapMaxBounds"])
                out.append({"image": f["MapImage"].split(".")[0], "area": area,
                            "floor": f["FloorVolumeName"], "bounds": (*lo, *hi),
                            "pkg": path.rsplit("/", 1)[-1]})
    _info[code] = out
    return out


def _area(f):
    b = f["bounds"]
    return abs(b[2] - b[0]) * abs(b[3] - b[1])


def _rot(pitch, yaw, roll):
    """Rows X, Y, Z axis of an FRotator (degrees), as in UE's FRotationMatrix."""
    import math

    sp, cp = math.sin(math.radians(pitch)), math.cos(math.radians(pitch))
    sy, cy = math.sin(math.radians(yaw)), math.cos(math.radians(yaw))
    sr, cr = math.sin(math.radians(roll)), math.cos(math.radians(roll))
    return ((cp * cy, cp * sy, sp),
            (sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp),
            (-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp))


def volumes(code):
    """[(floor name, (minx, miny, minz, maxx, maxy, maxz) cm)] of a region's MapFloorVolumes: the
    world box around each volume's convex hull."""
    if code in _vol:
        return _vol[code]
    import worlditems

    s = game.store()
    out = []
    for k in _level_keys(code):
        raw = s.read_chunk(s.files[k])
        if b"MapFloorVolume" not in raw:
            continue
        p = worlditems._Pkg(raw)
        for i, e in enumerate(p.z.exports):
            if p.actor(i) != i or p.native(i) != "MapFloorVolume":
                continue
            name = p.read(i, "MapFloorVolume").get("FloorName")
            comp = next((j for j in p.children.get(i, []) if p.native(j) == "BrushComponent"), None)
            if not name or comp is None:
                continue
            c = p.read(comp, "BrushComponent")
            loc = struct.unpack("<3d", c["RelativeLocation"]) if "RelativeLocation" in c else (0, 0, 0)
            scale = struct.unpack("<3d", c["RelativeScale3D"]) if "RelativeScale3D" in c else (1, 1, 1)
            rot = _rot(*struct.unpack("<3d", c["RelativeRotation"])) if "RelativeRotation" in c else None
            pts = []
            for g in p.children.get(comp, []):
                if p.native(g) != "BodySetup":
                    continue
                for el in (p.read(g, "BodySetup").get("AggGeom") or {}).get("ConvexElems") or []:
                    for vb in el.get("VertexData") or []:
                        v = [a * b for a, b in zip(struct.unpack("<3d", vb), scale)]
                        if rot:
                            v = [v[0] * rot[0][n] + v[1] * rot[1][n] + v[2] * rot[2][n] for n in range(3)]
                        pts.append([a + b for a, b in zip(v, loc)])
            if pts:
                out.append((name, (*(min(q[n] for q in pts) for n in range(3)), *(max(q[n] for q in pts) for n in range(3)))))
    _vol[code] = out
    return out


def floors_at(code, x, y, z):
    """Names of the floors whose volumes hold a world spot (cm), smallest volume first."""
    hit = sorted((abs((b[3] - b[0]) * (b[4] - b[1]) * (b[5] - b[2])), n) for n, b in volumes(code)
                 if b[0] <= x <= b[3] and b[1] <= y <= b[4] and b[2] <= z <= b[5])
    return list(dict.fromkeys(n for _v, n in hit))


def floor_at(code, x, y, z):
    """Name of the floor whose volume holds a world spot (cm), the smallest such volume; or None."""
    hit = floors_at(code, x, y, z)
    return hit[0] if hit else None


def local_floor(code, d, pos):
    """The cave, town or building of a region you stand in (the game's Local map): the sub-floor
    whose volume holds pos (x, y, z cm), smallest first, with its fog of war in save d lifted at
    pos. None outside them, and in a level of stacked floors (floor_for picks among those)."""
    fl = floors(code)
    if not fl or stacked(code):
        return None
    own = max(fl, key=_area)
    for name in floors_at(code, *pos):
        for f in fl:
            if f is own or f["floor"] != name:
                continue
            fg = fog(d, code, f)
            if fg:
                m, fb = fg
                u, v = uv(fb, pos[0], pos[1])
                if 0 <= u < 1 and 0 <= v < 1 and m.getpixel((int(u * m.width), int(v * m.height))):
                    return f
    return None


def stacked(code):
    """The floors that share the region's largest bounds, if more than one (a building of stacked
    floors), else []."""
    fl = floors(code)
    if not fl:
        return []
    big = max(_area(f) for f in fl)
    top = [f for f in fl if _area(f) == big]
    return top if len(top) > 1 else []


def floor_for(code, pos=None):
    """The floor of a region to show: its own floor (largest bounds); among stacked floors the one
    whose volume holds pos (x, y, z cm), else the first. None if the region has no map data."""
    fl = floors(code)
    if not fl:
        return None
    top = stacked(code)
    if top and pos is not None:
        name = floor_at(code, *pos)
        hit = next((f for f in top if f["floor"] == name), None)
        if hit:
            return hit
    return max(fl, key=_area)


def info(code):
    """The region's own floor (the one with the largest bounds), or None."""
    return floor_for(code)


def uv(bounds, x, y):
    minx, miny, maxx, maxy = bounds
    return (x - minx) / (maxx - minx), (y - maxy) / (miny - maxy)


def world(bounds, u, v):
    """Inverse of uv: world X, Y (cm) of a spot (u, v over the bounds)."""
    minx, miny, maxx, maxy = bounds
    return minx + u * (maxx - minx), maxy + v * (miny - maxy)


def _px(bounds, cb, x, y):
    """Pixel (float) of a world spot (cm) on a floor image whose drawn part is cb."""
    u, v = uv(bounds, x, y)
    return cb[0] + u * (cb[2] - cb[0]), cb[1] + v * (cb[3] - cb[1])


def to_px(inf, x, y):
    """Pixel (float) of a world spot (cm) on a floor's map image (as built in cache/assets/maps)."""
    return _px(inf["bounds"], content_box(inf)[0], x, y)


def from_px(inf, px, py):
    """Inverse of to_px: world X, Y (cm) of a pixel on a floor's map image."""
    cb = content_box(inf)[0]
    return world(inf["bounds"], (px - cb[0]) / (cb[2] - cb[0]), (py - cb[1]) / (cb[3] - cb[1]))


_me = {"key": None, "value": None}
_me_lock = threading.Lock()  # the page's requests come in on several threads


def player():
    """{code, x, y, z, save, time, local} of where you stood in the newest save (cm), cached per save
    file. Region as in worlditems (save.region: the persistent level, else the area music tag);
    local = the floor of local_floor, or None."""
    save = ts.latest_save()
    key = (str(save), save.stat().st_mtime)
    with _me_lock:
        if _me["key"] != key:
            import time

            d = ts.load(save)
            x, y, z = ts.position(ts.player(d))
            code = ts.region(d)
            me = {"code": code, "x": x, "y": y, "z": z, "save": save.parent.name,
                  "time": time.strftime("%H:%M", time.localtime(key[1])), "local": None}
            try:  # the region map works without it
                me["local"] = local_floor(code, d, (x, y, z)) if code else None
            except Exception as ex:
                me["local_error"] = f"Local map: {type(ex).__name__}: {ex}"
            _me.update(key=key, value=me)
        return _me["value"]


def _morton(a):
    x = y = 0
    for i in range(16):
        x |= ((a >> (2 * i)) & 1) << i
        y |= ((a >> (2 * i + 1)) & 1) << i
    return x, y


def _vt_image(path):
    """One mip (at most MAX_SIZE px) of a virtual texture map image as a PIL RGB image."""
    from PIL import Image

    z = ZenPackage(game.package_bytes(path))
    b = z.export_data(z.exports[0])
    bulk = game.bulk_bytes(path)
    fmt = b"PF_DXT1"
    q = b.index(struct.pack("<I", len(fmt) + 1) + fmt + b"\x00") + 4 + len(fmt) + 1 + 16
    u = lambda f: struct.unpack_from(f, b, q)  # noqa: E731

    def arr():
        nonlocal q
        (n,) = struct.unpack_from("<I", b, q)
        v = struct.unpack_from(f"<{n}I", b, q + 4)
        q += 4 + 4 * n
        return v

    layers, _wb, _hb, tile, border = u("<5I")
    q += 20
    tile_bytes = arr()
    nmips, width, _height = u("<3I")
    q += 12
    chunk_per_mip, base_per_mip = arr(), arr()
    offsets = []
    (n,) = struct.unpack_from("<I", b, q)
    q += 4
    for _ in range(n):
        w, h, maxa = u("<3I")
        q += 12
        offsets.append((w, h, maxa, arr(), arr()))
    for _ in range(3):
        arr()
    (n,) = struct.unpack_from("<i", b, q)
    q += 4
    if layers != 1 or b[q : q + n].rstrip(b"\x00") != fmt:
        raise ValueError(f"{path}: not a one-layer DXT1 virtual texture")
    q += n + 16
    (nchunks,) = struct.unpack_from("<I", b, q)
    sizes = [struct.unpack_from("<I", b, q + 4 + 20 + 37 * i)[0] for i in range(nchunks)]
    full = tile + 2 * border
    if sum(sizes) != len(bulk) or tile_bytes[0] != (full // 4) ** 2 * 8:
        raise ValueError(f"{path}: virtual texture layout not as expected")
    mip = 0
    while (width >> mip) > MAX_SIZE and mip + 1 < nmips:
        mip += 1
    starts = [sum(sizes[:i]) for i in range(nchunks)]
    base = starts[chunk_per_mip[mip]] + base_per_mip[mip]
    w, h, _maxa, addrs, offs = offsets[mip]
    img = Image.new("RGB", (w * tile, h * tile))
    for a in range(w * h):
        i = max(k for k in range(len(addrs)) if addrs[k] <= a)
        t = offs[i] + a - addrs[i]
        x, y = _morton(a)
        data = bulk[base + t * tile_bytes[0] : base + (t + 1) * tile_bytes[0]]
        piece = Image.frombytes("RGBA", (full, full), data, "bcn", 1).convert("RGB")
        img.paste(piece.crop((border, border, border + tile, border + tile)), (x * tile, y * tile))
    return img


def image(inf):
    """A floor's map image (cache/assets/maps/<image name>.png, built once), or None."""
    from PIL import Image

    if inf is None:
        return None
    f = MAPS / f"{inf['image'].rsplit('/', 1)[-1]}.png"
    if not f.exists():
        MAPS.mkdir(parents=True, exist_ok=True)
        _vt_image(inf["image"]).save(f)
    return Image.open(f).convert("RGB")


_content = {}


def content_box(inf, img=None):
    """((x0, y0, x1, y1), size) of a floor's map image (image(inf), or img): the drawn part without
    the padding frame, i.e. the bbox of the pixels that differ from the image's edge colour when one
    colour holds the whole edge, else the whole image; and the image width. Cached per image."""
    from PIL import Image, ImageChops

    name = inf["image"]
    if name not in _content:
        img = img or image(inf)
        w, h = img.size
        cols = set()
        for b in ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h)):
            s = img.crop(b)
            cols |= {c for _n, c in s.getcolors(s.width * s.height)}
        box = None
        if len(cols) == 1:
            diff = ImageChops.difference(img, Image.new("RGB", img.size, cols.pop())).convert("L")
            box = diff.point(lambda p: 255 if p > 6 else 0).getbbox()
        _content[name] = (box or (0, 0, w, h), w)
    return _content[name]


def fog(d, code, inf):
    """(mask as PIL L image n x n, bounds) of the region floor's fog of war in a save, or None."""
    from PIL import Image

    # case differs between the map data and the save: floor Fairfield is FOW_..._FairField_FairField_
    prefix = f"FOW_{inf['pkg']}_{inf['area']}_{inf['floor']}_".lower()
    for k, (st, sz) in ts.entries(d).items():
        if k.lower().startswith(prefix):
            b = d[st : st + sz]
            q = b.index(k[: -len(".blob")].encode() + b"\x00") + len(k) - len(".blob") + 1
            _cell, n, bands = struct.unpack_from("<fII", b, q)
            bounds = struct.unpack_from("<4d", b, q + 12)
            at = q + 44
            if struct.unpack_from("<I", b, at)[0] != n * bands:  # 2.1.0 layout: one u32 more
                at += 4
            (nbytes,) = struct.unpack_from("<I", b, at)
            if nbytes != n * bands:
                raise ValueError(f"{k}: fog of war {nbytes} bytes, expected {n * bands}")
            g = b[at + 4 : at + 4 + nbytes]
            m = Image.new("L", (n, n))
            m.putdata([255 if g[(y // 8) * n + x] >> (y % 8) & 1 else 0 for y in range(n) for x in range(n)])
            return m, bounds
    return None


def render(code, inf=None):
    """{img, w, h, x0, y0, size, bounds, floor} of a floor's map (default: the region's own floor)
    cropped to the lifted fog of the newest save (cache/assets/maps/<image name>_fog.png); rebuilt
    when the newest save changes. None if the region has no readable map."""
    from PIL import Image, ImageFilter

    save = ts.latest_save()
    inf = inf or info(code)
    key = (str(save), save.stat().st_mtime)
    ck = (code, inf and inf["image"])  # the region map and a local map of one region are cached apart
    with _lock:
        if ck in _render and _render[ck]["key"] == key:
            return _render[ck]["out"]
        base = image(inf) if inf else None
        if base is None:
            return None
        size = base.width
        cb = content_box(inf, base)[0]
        mask = Image.new("L", base.size, 0)
        fg = fog(ts.load(save), code, inf)
        if fg:
            m, fb = fg
            (x0, y0), (x1, y1) = _px(inf["bounds"], cb, fb[0], fb[3]), _px(inf["bounds"], cb, fb[2], fb[1])
            x0, y0, x1, y1 = round(x0), round(y0), round(x1), round(y1)
            mask.paste(m.resize((x1 - x0, y1 - y0), Image.BILINEAR), (x0, y0))
            mask = mask.filter(ImageFilter.GaussianBlur(6))
        out = Image.composite(base, Image.new("RGB", base.size, (7, 12, 22)), mask)
        box = mask.point(lambda p: 255 if p > 40 else 0).getbbox() or (0, 0, size, size)
        box = (max(cb[0], box[0] - PAD), max(cb[1], box[1] - PAD), min(cb[2], box[2] + PAD), min(cb[3], box[3] + PAD))
        if box[0] >= box[2] or box[1] >= box[3]:  # lifted fog only on the padding
            box = cb
        crop = out.crop(box)
        f = MAPS / f"{inf['image'].rsplit('/', 1)[-1]}_fog.png"
        crop.save(f)
        res = {"img": f"maps/{f.name}?v={int(key[1])}", "w": crop.width, "h": crop.height,
               "x0": box[0], "y0": box[1], "size": size, "bounds": inf["bounds"], "content": cb,
               "floor": inf["floor"]}
        _render[ck] = {"key": key, "out": res}
        return res


def annotate(state):
    """Adds the region maps to a Locked state and each placed entry's spot on its map (mx, my in
    pixels of the cropped map). A region without a readable map is left out. The map of the
    newest save's region is always there, with its quest items and collectibles (worlditems.py)
    in state["world"]: {code, items: [{mx, my, cat, where, spot, dz, dist, dir}], error, pending}.
    In a region of stacked floors its map is the floor you stood on in the newest save, and only
    the items on that floor (or in no floor volume) are placed."""
    import worlditems

    maps = {}
    shown = {}  # code -> the floor shown, where it isn't the region's own floor
    state["player"] = None
    me = None
    try:
        me = player()
        if me["code"] and stacked(me["code"]):
            shown[me["code"]] = floor_for(me["code"], (me["x"], me["y"], me["z"]))
    except (OSError, ValueError, KeyError) as ex:  # no save yet, or one mid-write
        state["player_error"] = f"{type(ex).__name__}: {ex}"

    def get(code):
        if code not in maps:
            try:
                maps[code] = render(code, shown.get(code))
            except Exception as ex:  # keep the list working without the map
                maps[code] = None
                state["map_error"] = f"{type(ex).__name__}: {ex}"
        return maps[code]

    def on_floor(code, r, pos):
        return code not in shown or floor_at(code, *pos) in (None, r["floor"])

    def spot(r, x, y):
        px, py = _px(r["bounds"], r["content"], x, y)
        return round(px - r["x0"]), round(py - r["y0"])

    for e in state["entries"]:
        code, pos = e.get("map"), e.get("pos")
        if not code or not pos:
            continue
        r = get(code)
        if r:
            e["mx"], e["my"] = spot(r, pos[0] * 100, pos[1] * 100)
    w = worlditems.current()
    items = []
    r = get(w["code"]) if w["code"] else None
    if r:
        for it in w["items"]:
            if not on_floor(w["code"], r, it["pos"]):
                continue
            mx, my = spot(r, it["pos"][0], it["pos"][1])
            if 0 <= mx <= r["w"] and 0 <= my <= r["h"]:
                items.append({"mx": mx, "my": my, **{k: it[k] for k in ("cat", "where", "spot", "dz", "dist", "dir")}})
    state["world"] = {"code": w["code"] if r else None, "items": items, "error": w["error"], "pending": w["pending"]}
    # where you stood in the newest save, and your own notes (markers.py)
    r = get(me["code"]) if me and me["code"] else None
    if r:
        mx, my = spot(r, me["x"], me["y"])
        if 0 <= mx <= r["w"] and 0 <= my <= r["h"]:
            state["player"] = {"code": me["code"], "mx": mx, "my": my, "save": me["save"], "time": me["time"]}
    import markers

    state["markers"] = []
    for m in markers.active():
        r = get(m["code"])
        if r:
            mx, my = spot(r, m["x"], m["y"])
            state["markers"].append({"mx": mx, "my": my, **{k: m[k] for k in ("id", "code", "kind", "text", "time")}})
    # x0, y0, size: where the cropped map sits on the full one, for turning a click into a world spot
    state["maps"] = {k: {x: r[x] for x in ("img", "w", "h", "x0", "y0", "size")} for k, r in maps.items() if r}
    state["local"] = _local(state, me, w)
    return state


def _local(state, me, w):
    """The Local map of where you stood in the newest save (local_floor), or None: {code, floor, img,
    w, h, x0, y0, size, player: {mx, my}, items, markers, pins: [{shot, mx, my}]}, each spot in
    pixels of that map. Items and Locked entries go on it when they are in its floor volume; your
    notes (no floor) when they fall on the cropped map."""
    import markers

    if me and me.get("local_error"):
        state["map_error"] = me["local_error"]
    if not me or not me.get("local"):
        return None
    code, inf = me["code"], me["local"]
    try:
        r = render(code, inf)
    except Exception as ex:  # keep the region map working without it
        state["map_error"] = f"{type(ex).__name__}: {ex}"
        return None
    if not r:
        return None

    def spot(x, y):
        px, py = _px(r["bounds"], r["content"], x, y)
        mx, my = round(px - r["x0"]), round(py - r["y0"])
        return (mx, my) if 0 <= mx <= r["w"] and 0 <= my <= r["h"] else None

    def here(pos):
        return inf["floor"] in floors_at(code, *pos)

    out = {"code": code, "floor": inf["floor"], **{k: r[k] for k in ("img", "w", "h", "x0", "y0", "size")},
           "player": None, "items": [], "markers": [], "pins": []}
    p = spot(me["x"], me["y"])
    if p:
        out["player"] = {"mx": p[0], "my": p[1]}
    for it in w["items"] if w["code"] == code else []:
        p = here(it["pos"]) and spot(it["pos"][0], it["pos"][1])
        if p:
            out["items"].append({"mx": p[0], "my": p[1], **{k: it[k] for k in ("cat", "where", "spot", "dz", "dist", "dir")}})
    for m in markers.active():
        p = m["code"] == code and spot(m["x"], m["y"])
        if p:
            out["markers"].append({"mx": p[0], "my": p[1], **{k: m[k] for k in ("id", "code", "kind", "text", "time")}})
    for e in state["entries"]:
        pos = e.get("pos")
        if e.get("map") != code or not pos or len(pos) < 3:
            continue
        p = here([v * 100 for v in pos]) and spot(pos[0] * 100, pos[1] * 100)
        if p:
            out["pins"].append({"shot": e["shot"], "mx": p[0], "my": p[1]})
    return out


def click_to_world(code, u, v, floor=None):
    """World X, Y (cm) of a click on a full floor map image (u, v from 0 to 1 over the whole image):
    the region map, or the region's floor named floor (the Local map); None if there is no such map."""
    inf = info(code) if floor is None else next((f for f in floors(code) if f["floor"] == floor), None)
    if inf is None or not (0 <= u <= 1 and 0 <= v <= 1):
        return None
    size = content_box(inf)[1]
    return from_px(inf, u * size, v * size)


if __name__ == "__main__":
    import json
    import sys

    code = sys.argv[1] if len(sys.argv) > 1 else "0201_PI"
    print(json.dumps(info(code), default=str))
    print(render(code))
