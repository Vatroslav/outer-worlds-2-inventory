"""Read-only access to The Outer Worlds 2 install: packages, textures, game text, fonts.

Nothing in the game folder is ever changed.

- Packages: the IoStore containers `*-Windows.utoc/.ucas` (blueprints, textures, text), via
  iostore.py, seen as one. Up to 1.2.0.1 that was a single `Arkansas-Windows.utoc`; patch 2.1.0
  (2026-12-02) split the game into `pakchunk0-Windows` and `pakchunk1-Windows` (same format, no
  path in both). `global.utoc` (script objects) and mods in `~mods` are not part of it.
- Fonts and other raw files: the legacy `*-Windows.pak` files (v11, unencrypted index,
  Oodle-compressed blocks).
- Text: `/Game/Exported/BaseGame/Localized/enus/Text/Text_enus` holds records
  `[u32 id] 00 09 [u32 id][i32 len][text]`, several tables back to back. Items are in the table
  whose id 965 is "Necklace". An FText in an item blueprint is `01 03 [u32 id]`.
- Textures: pixel format from the package names (PF_DXT1, PF_DXT5, PF_BC7, PF_B8G8R8A8); mip 0 is
  inline after a small header and followed by [SizeX][SizeY][1].
"""

import functools
import hashlib
import pickle
import re
import struct
from pathlib import Path

from PIL import Image

from iostore import IoStore, ZenPackage, kraken_decompress

APPID = "1449110"
ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "cache"


def _steam_libraries():
    """Steam library folders from the registry and libraryfolders.vdf."""
    roots = []
    try:
        import winreg

        for hive, key in ((winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam")):
            try:
                with winreg.OpenKey(hive, key) as k:
                    for val in ("SteamPath", "InstallPath"):
                        try:
                            roots.append(Path(winreg.QueryValueEx(k, val)[0]))
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass
    roots.append(Path(r"C:\Program Files (x86)\Steam"))
    libs = []
    for r in roots:
        vdf = r / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(encoding="utf-8", errors="replace")):
                libs.append(Path(m.group(1).replace("\\\\", "\\")))
        libs.append(r)
    return list(dict.fromkeys(libs))


def find_game():
    """(install folder, appmanifest) of The Outer Worlds 2 in any Steam library."""
    for lib in _steam_libraries():
        acf = lib / "steamapps" / f"appmanifest_{APPID}.acf"
        if acf.exists():
            m = re.search(r'"installdir"\s+"([^"]+)"', acf.read_text(encoding="utf-8", errors="replace"))
            if m:
                game = lib / "steamapps" / "common" / m.group(1)
                if (game / "Arkansas" / "Content" / "Paks").exists():
                    return game, acf
    raise FileNotFoundError("The Outer Worlds 2 (Steam) install not found")


GAME, MANIFEST = find_game()
PAKS = GAME / "Arkansas" / "Content" / "Paks"


def containers():
    """The game's IoStore TOCs, in name order (not global.utoc, not mods)."""
    found = sorted(PAKS.glob("*-Windows.utoc"))
    if not found:
        raise FileNotFoundError(f"no *-Windows.utoc in {PAKS}")
    return found


def game_version():
    m = re.search(r'"buildid"\s+"(\d+)"', MANIFEST.read_text(encoding="utf-8", errors="replace"))
    sts = [u.stat() for u in containers()]
    size, mtime = sum(st.st_size for st in sts), max(int(st.st_mtime) for st in sts)
    return f"{m.group(1) if m else '?'}-{size}-{mtime}"


def disk_cache(fn):
    """Caches a result that depends only on the install; key = game build + this file + args."""

    @functools.wraps(fn)
    def wrapper(*args):
        h = hashlib.sha1(game_version().encode())
        h.update(Path(__file__).read_bytes())
        h.update(repr(args).encode())
        path = CACHE / "pkl" / f"{fn.__name__}-{h.hexdigest()[:16]}.pkl"
        if path.exists():
            return pickle.loads(path.read_bytes())
        result = fn(*args)
        path.parent.mkdir(parents=True, exist_ok=True)
        for old in path.parent.glob(f"{fn.__name__}-*.pkl"):
            old.unlink()
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(pickle.dumps(result, protocol=pickle.HIGHEST_PROTOCOL))
        tmp.replace(path)
        return result

    return wrapper


class Containers:
    """Several IoStore containers seen as one: `files` maps a path to an opaque chunk reference
    (container, index) that `read_chunk` takes, like a single IoStore's path -> index."""

    def __init__(self, utocs):
        self.stores = [IoStore(u) for u in utocs]
        self.files = {}
        for n, s in enumerate(self.stores):
            for k, i in s.files.items():
                self.files.setdefault(k, (n, i))

    def read_chunk(self, ref):
        n, i = ref
        return self.stores[n].read_chunk(i)


_store = None
_lower = None


def store():
    global _store, _lower
    if _store is None:
        _store = Containers(containers())
        _lower = {k.lower(): v for k, v in _store.files.items()}
    return _store


def package_bytes(game_path):
    """Raw Zen package for a /Game/... path (no extension), or None."""
    s = store()
    key = "../../../arkansas/content/" + game_path[len("/Game/") :].lower() + ".uasset"
    i = _lower.get(key)
    return None if i is None else s.read_chunk(i)


def bulk_bytes(game_path):
    """The .ubulk next to a package (texture data stored outside it), or None."""
    s = store()
    i = _lower.get("../../../arkansas/content/" + game_path[len("/Game/") :].lower() + ".ubulk")
    return None if i is None else s.read_chunk(i)


SKILL_TIERS = ("One", "Two", "Three", "Four", "Five")
CHECK_DIFFICULTIES = ("Cosmetic", "Easy", "Medium", "Hard", "Extreme")


@disk_cache
def skill_checks():
    """The skill value a check asks for: {tier: [Cosmetic, Easy, Medium, Hard, Extreme]}.

    A check in the game files (a conversation's RequiredSkill, an interactable's SkillRequirement)
    stores a difficulty (ESkillDifficultyRange), not a number; the number comes from this table by
    the tier of the place (IndianaWorldSettings.SkillDifficultyTier, POIVolume / PointOfInterest
    overrides). Source: /Game/Blueprints/Stats/Globals/StatGlobals, IndianaStatGlobals
    .SkillChecksByTier = TMap<ESkillDifficultyTier, FSkillCheck>, FSkillCheck = int MinSkill[5].
    Read by hand, layout checked on patch 2.1.0: property header fragments (only property 0), map
    (u32 removed = 0, u32 count = 5), each entry an FName key "ESkillDifficultyTier::X" (u32 name,
    u32 number) and the struct (u16 header 0x0B00 = 5 values, last; 5 x i32), then 4 zero bytes.
    MinSkill index = ESkillDifficultyRange order (assumed: the values rise in that order in every
    tier; tier One matches all 23 checks Vatra met in the first area at levels 4-8). Terminals and
    locks use their own formulas (OwFormulas_BP, not decoded) and can ask more.
    """
    raw = package_bytes("/Game/Blueprints/Stats/Globals/StatGlobals")
    if raw is None:
        raise ValueError("StatGlobals not in the install")
    z = ZenPackage(raw)
    d = z.export_data(z.exports[0])
    q, idx, present = 0, 0, []
    while True:
        (h,) = struct.unpack_from("<H", d, q)
        q += 2
        if h & 0x80:
            raise ValueError("StatGlobals: unexpected zero mask")
        idx += h & 0x7F
        present += range(idx, idx + (h >> 9))
        idx += h >> 9
        if h & 0x100:
            break
    if present != [0]:
        raise ValueError(f"StatGlobals: properties {present}, expected only SkillChecksByTier")
    removed, count = struct.unpack_from("<II", d, q)
    q += 8
    if removed or count != len(SKILL_TIERS):
        raise ValueError(f"StatGlobals: map removed={removed} count={count}")
    out = {}
    for _ in range(count):
        ni, _num = struct.unpack_from("<II", d, q)
        q += 8
        name = z.names[ni] if ni < len(z.names) else ""
        (h,) = struct.unpack_from("<H", d, q)
        q += 2
        if not name.startswith("ESkillDifficultyTier::") or h != 0x0B00:
            raise ValueError(f"StatGlobals: entry {name!r} header {h:#x}")
        out[name.split("::", 1)[1]] = list(struct.unpack_from("<5i", d, q))
        q += 20
    if q != len(d) - 4 or d[-4:] != bytes(4) or sorted(out) != sorted(SKILL_TIERS):
        raise ValueError(f"StatGlobals: read ends at {q} of {len(d)}, tiers {sorted(out)}")
    return {t: out[t] for t in SKILL_TIERS}


# --- text -------------------------------------------------------------------------------

_TEXT_REC = re.compile(rb"(?=(.{4})\x00\x09\1(.{4}))", re.S)


@disk_cache
def text_tables():
    """List of tables [{id: text}] from Text_enus, in file order.

    Every position is tried (overlapping too) and a record only counts if its text ends with NUL;
    without that check a short record (id 9) got swallowed by a false match in the zeros before it."""
    raw = package_bytes("/Game/Exported/BaseGame/Localized/enus/Text/Text_enus")
    tables, cur, last = [], {}, None
    for m in _TEXT_REC.finditer(raw):
        if last is not None and m.start() < last:
            continue
        (sid,) = struct.unpack("<I", m.group(1))
        (n,) = struct.unpack("<i", m.group(2))
        q = m.start() + 14
        if n == 0 or abs(n) > 100000:
            continue
        if n < 0:
            end = q - 2 * n
            if raw[end - 2 : end] != b"\0\0":
                continue
            s = raw[q:end].decode("utf-16-le", "replace")
        else:
            end = q + n
            if raw[end - 1 : end] != b"\0":
                continue
            s = raw[q:end].decode("utf-8", "replace")
        if last is not None and m.start() - last > 64:
            tables.append(cur)
            cur = {}
        cur[sid] = s.rstrip("\0")
        last = end
    tables.append(cur)
    return tables


def item_texts():
    return next(t for t in text_tables() if t.get(965) == "Necklace")


# --- textures ---------------------------------------------------------------------------

_BCN = {"PF_DXT1": (1, 8), "PF_DXT5": (3, 16), "PF_BC7": (7, 16)}


def texture(game_path):
    """Mip 0 of a texture as a PIL RGBA image, or None if missing or not supported."""
    raw = package_bytes(game_path)
    if raw is None:
        return None
    z = ZenPackage(raw)
    fmt = next((n for n in z.names if n.startswith("PF_")), None)
    if fmt not in _BCN and fmt != "PF_B8G8R8A8":
        return None
    b = z.export_data(z.exports[0])
    # [SizeX][SizeY][PackedData][len][PF_name\0][u32 0][u32][u32 0][mip 0 data][SizeX][SizeY][1]
    # Mips stored outside the package (.ubulk) are not read: returns None.
    pf = b.find(struct.pack("<I", len(fmt) + 1) + fmt.encode() + b"\x00")
    w, h = struct.unpack_from("<ii", b, pf - 12)
    size = max(1, w // 4) * max(1, h // 4) * _BCN[fmt][1] if fmt in _BCN else w * h * 4
    start = pf + 4 + len(fmt) + 1 + 12
    if b[start + size : start + size + 12] != struct.pack("<iii", w, h, 1):
        return None
    data = b[start : start + size]
    if fmt in _BCN:
        return Image.frombytes("RGBA", (w, h), data, "bcn", _BCN[fmt][0])
    r, g, bb, a = Image.frombytes("RGBA", (w, h), data).split()
    return Image.merge("RGBA", (bb, g, r, a))


# --- legacy .pak (fonts) ----------------------------------------------------------------


def _fstr(b, q):
    (n,) = struct.unpack_from("<i", b, q)
    q += 4
    if n < 0:
        return b[q : q - 2 * n].decode("utf-16-le").rstrip("\0"), q - 2 * n
    return b[q : q + n].rstrip(b"\0").decode("latin-1"), q + n


def _decode_entry(enc, off):
    """Encoded pak entry (UE 4.26+, FPakEntry::DecodeFrom): (offset, size, method, blocks, block)."""
    (bits,) = struct.unpack_from("<I", enc, off)
    p = off + 4

    def num(fits32):
        nonlocal p
        fmt, n = ("<I", 4) if fits32 else ("<Q", 8)
        (v,) = struct.unpack_from(fmt, enc, p)
        p += n
        return v

    offset = num(bits & (1 << 31))
    usize = num(bits & (1 << 30))
    comp = (bits >> 23) & 0x3F
    csize = num(bits & (1 << 29)) if comp else usize
    nblocks = (bits >> 6) & 0xFFFF
    block_size = (bits & 0x3F) << 11
    blocks = []
    if comp and nblocks:
        if nblocks == 1 and not bits & (1 << 22):
            blocks = [csize]
        else:
            blocks = list(struct.unpack_from(f"<{nblocks}I", enc, p))
    return offset, usize, comp, blocks, block_size


@disk_cache
def pak_index():
    """{path: (pak file name, entry)} for the files in the game's *-Windows.pak files."""
    out = {}
    for pak in sorted(PAKS.glob("*-Windows.pak")):
        for path, entry in _pak_entries(pak).items():
            out.setdefault(path, (pak.name, entry))
    return out


def _pak_entries(pak):
    """{path: entry} for one legacy .pak."""
    with open(pak, "rb") as f:
        f.seek(0, 2)
        f.seek(f.tell() - 221)
        foot = f.read(221)
        magic, ver, idx_off, idx_size = struct.unpack_from("<IIQQ", foot, 17)
        if magic != 0x5A6F12E1 or ver != 11:
            raise ValueError(f"unknown pak: {magic:x} v{ver}")
        f.seek(idx_off)
        idx = f.read(idx_size)
        q = 0
        mount, q = _fstr(idx, q)
        q += 4 + 8  # entry count, path hash seed
        (has_phi,) = struct.unpack_from("<I", idx, q)
        q += 4
        if has_phi:
            q += 16 + 20
        q += 4
        fdi_off, fdi_size = struct.unpack_from("<QQ", idx, q)
        q += 16 + 20
        (enc_size,) = struct.unpack_from("<I", idx, q)
        q += 4
        encoded = idx[q : q + enc_size]
        f.seek(fdi_off)
        fdi = f.read(fdi_size)
    out = {}
    q = 0
    (ndirs,) = struct.unpack_from("<I", fdi, q)
    q += 4
    for _ in range(ndirs):
        dname, q = _fstr(fdi, q)
        (nf,) = struct.unpack_from("<I", fdi, q)
        q += 4
        for _ in range(nf):
            fname, q = _fstr(fdi, q)
            (eoff,) = struct.unpack_from("<i", fdi, q)
            q += 4
            out[mount + dname + fname] = _decode_entry(encoded, eoff)
    return out


def pak_file(path):
    """Contents of a file in the pak; each entry starts with its own header before the data."""
    pak, (offset, usize, comp, blocks, block_size) = pak_index()[path]
    head = 53 + (4 + 16 * len(blocks) if comp else 0)
    with open(PAKS / pak, "rb") as f:
        f.seek(offset + head)
        if not comp:
            return f.read(usize)
        out = bytearray()
        for i, cs in enumerate(blocks):
            n = min(block_size, usize - i * block_size)
            out += kraken_decompress(f.read(cs), n)
        return bytes(out)
