"""Region map for the Map view (and the Locked view's mini maps): the game's own map image, shown only
where the fog of war in the newest save is lifted, with world positions placed on it: Locked entries,
quest items and collectibles (worlditems.py), your own markers (markers.py) and where you stood in
the newest save.

- Map data: /Game/Maps/MapInformationData/<code>_MapInformation (class MapInformation; needs the
  usmap mappings). Areas -> Floors hold MapImage, MapMinBounds and MapMaxBounds (Vector2D, cm). The
  region's own floor is the one with the largest bounds; interiors are smaller floors in the same
  world coordinates. u = (X - Min.X) / (Max.X - Min.X), v = (Y - Max.Y) / (Min.Y - Max.Y): Min.Y
  holds the bottom edge. Checked 2026-12-01 on 0201_PI: the 8 interior floors' bounds fall on
  buildings in the image, and 8 player positions from saves fall on lifted fog.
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


def floors(code):
    """[{image, area, floor, bounds: (minx, miny, maxx, maxy)}] of every floor of a region: its own
    floor and the sub-floors (towns, caves, buildings) in the same world coordinates."""
    if code in _info:
        return _info[code]
    out = []
    m = usmap.mappings()
    raw = game.package_bytes(f"/Game/Maps/MapInformationData/{code}_MapInformation") if m else None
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
                            "floor": f["FloorVolumeName"], "bounds": (*lo, *hi)})
    _info[code] = out
    return out


def info(code):
    """The region's own floor (the one with the largest bounds), or None."""
    return max(floors(code), key=lambda f: abs(f["bounds"][2] - f["bounds"][0]) * abs(f["bounds"][3] - f["bounds"][1]),
               default=None)


def uv(bounds, x, y):
    minx, miny, maxx, maxy = bounds
    return (x - minx) / (maxx - minx), (y - maxy) / (miny - maxy)


def world(bounds, u, v):
    """Inverse of uv: world X, Y (cm) of a spot on the full region map."""
    minx, miny, maxx, maxy = bounds
    return minx + u * (maxx - minx), maxy + v * (miny - maxy)


_me = {"key": None, "value": None}


def player():
    """{code, x, y, save, time} of where you stood in the newest save (cm), cached per save file.
    Region as in worlditems (save.region: the area music tag, else LevelRefs.dat)."""
    save = ts.latest_save()
    key = (str(save), save.stat().st_mtime)
    if _me["key"] != key:
        import time

        d = ts.load(save)
        x, y, _z = ts.position(ts.player(d))
        _me["value"] = {"code": ts.region(d), "x": x, "y": y, "save": save.parent.name,
                        "time": time.strftime("%H:%M", time.localtime(key[1]))}
        _me["key"] = key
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


def image(code):
    """The region map image (cache/assets/maps/<code>.png, built once), or None."""
    from PIL import Image

    inf = info(code)
    if inf is None:
        return None
    f = MAPS / f"{code}.png"
    if not f.exists():
        MAPS.mkdir(parents=True, exist_ok=True)
        _vt_image(inf["image"]).save(f)
    return Image.open(f).convert("RGB")


def fog(d, code, inf):
    """(mask as PIL L image n x n, bounds) of the region floor's fog of war in a save, or None."""
    from PIL import Image

    # case differs between the map data and the save: floor Fairfield is FOW_..._FairField_FairField_
    prefix = f"FOW_{code}_MapInformation_{inf['area']}_{inf['floor']}_".lower()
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


def render(code):
    """{img, w, h, x0, y0, size, bounds} of the region map cropped to the lifted fog of the newest
    save (cache/assets/maps/<code>_fog.png); rebuilt when the newest save changes. None if the
    region has no readable map."""
    from PIL import Image, ImageFilter

    save = ts.latest_save()
    key = (str(save), save.stat().st_mtime)
    with _lock:
        if code in _render and _render[code]["key"] == key:
            return _render[code]["out"]
        inf = info(code)
        base = image(code) if inf else None
        if base is None:
            return None
        size = base.width
        mask = Image.new("L", base.size, 0)
        fg = fog(ts.load(save), code, inf)
        if fg:
            m, fb = fg
            (u0, v0), (u1, v1) = uv(inf["bounds"], fb[0], fb[3]), uv(inf["bounds"], fb[2], fb[1])
            x0, y0, x1, y1 = round(u0 * size), round(v0 * size), round(u1 * size), round(v1 * size)
            mask.paste(m.resize((x1 - x0, y1 - y0), Image.BILINEAR), (x0, y0))
            mask = mask.filter(ImageFilter.GaussianBlur(6))
        out = Image.composite(base, Image.new("RGB", base.size, (7, 12, 22)), mask)
        box = mask.point(lambda p: 255 if p > 40 else 0).getbbox() or (0, 0, size, size)
        box = (max(0, box[0] - PAD), max(0, box[1] - PAD), min(size, box[2] + PAD), min(size, box[3] + PAD))
        crop = out.crop(box)
        f = MAPS / f"{code}_fog.png"
        crop.save(f)
        res = {"img": f"maps/{f.name}?v={int(key[1])}", "w": crop.width, "h": crop.height,
               "x0": box[0], "y0": box[1], "size": size, "bounds": inf["bounds"]}
        _render[code] = {"key": key, "out": res}
        return res


def annotate(state):
    """Adds the region maps to a Locked state and each placed entry's spot on its map (mx, my in
    pixels of the cropped map). A region without a readable map is left out. The map of the
    newest save's region is always there, with its quest items and collectibles (worlditems.py)
    in state["world"]: {code, items: [{mx, my, cat, where, spot, dz, dist, dir}], error, pending}."""
    import worlditems

    maps = {}

    def get(code):
        if code not in maps:
            try:
                maps[code] = render(code)
            except Exception as ex:  # keep the list working without the map
                maps[code] = None
                state["map_error"] = f"{type(ex).__name__}: {ex}"
        return maps[code]

    def spot(r, x, y):
        u, v = uv(r["bounds"], x, y)
        return round(u * r["size"] - r["x0"]), round(v * r["size"] - r["y0"])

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
            mx, my = spot(r, it["pos"][0], it["pos"][1])
            if 0 <= mx <= r["w"] and 0 <= my <= r["h"]:
                items.append({"mx": mx, "my": my, **{k: it[k] for k in ("cat", "where", "spot", "dz", "dist", "dir")}})
    state["world"] = {"code": w["code"] if r else None, "items": items, "error": w["error"], "pending": w["pending"]}
    # where you stood in the newest save, and your own notes (markers.py)
    state["player"] = None
    try:
        me = player()
        r = get(me["code"]) if me["code"] else None
        if r:
            mx, my = spot(r, me["x"], me["y"])
            if 0 <= mx <= r["w"] and 0 <= my <= r["h"]:
                state["player"] = {"code": me["code"], "mx": mx, "my": my, "save": me["save"], "time": me["time"]}
    except (OSError, ValueError, KeyError) as ex:  # no save yet, or one mid-write
        state["player_error"] = f"{type(ex).__name__}: {ex}"
    import markers

    state["markers"] = []
    for m in markers.active():
        r = get(m["code"])
        if r:
            mx, my = spot(r, m["x"], m["y"])
            state["markers"].append({"mx": mx, "my": my, **{k: m[k] for k in ("id", "code", "kind", "text", "time")}})
    # x0, y0, size: where the cropped map sits on the full one, for turning a click into a world spot
    state["maps"] = {k: {x: r[x] for x in ("img", "w", "h", "x0", "y0", "size")} for k, r in maps.items() if r}
    return state


def click_to_world(code, u, v):
    """World X, Y (cm) of a click on the full region map (u, v from 0 to 1), or None."""
    inf = info(code)
    if inf is None or not (0 <= u <= 1 and 0 <= v <= 1):
        return None
    return world(inf["bounds"], u, v)


if __name__ == "__main__":
    import json
    import sys

    code = sys.argv[1] if len(sys.argv) > 1 else "0201_PI"
    print(json.dumps(info(code), default=str))
    print(render(code))
