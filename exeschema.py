"""Property layout of native classes and structs read from the game exe (read-only), for the ones
the .usmap mappings get wrong after a game patch.

Why: the newest mappings on Nexus (mod 103) are for 1.2.0.1. Patch 2.1.0 (2026-12-02) added
properties to some classes and structs, e.g. FireMode got bAllowPartialAmmoShot,
ShotIndexDeathClass and bModuloShotIndexDeathClass, and ArmorSet got CoveredAccessoryRegions and
AccessoryAppearanceOverrides (of a struct the mappings do not have at all), so every later index
was off and the reader failed or read garbage. The exe still carries the reflection data the
engine builds its classes from, in declaration order, which is the order of unversioned
properties.

Layout (UE 5.x UHT code, checked 2026-12-05 on 2.1.0: weapon fire modes, skills and body armor
then read to exactly 4 bytes before their end):
- FClassParams: PropertyArray (pointer), then 8 bytes later a u32 bit field: 4 bits dependencies,
  11 bits functions, 11 bits NumProperties (bits 15-25), 6 bits interfaces (FireMode: 95 entries).
- FStructParams: +8 SuperFunc, +24 NameUTF8, +32 PropertyArray, +40 u16 NumProperties
  (DamageDescription: 35 entries).
- PropertyArray: pointers to FPropertyParamsBase: +0 NameUTF8, +24 u8 gen flags (low 6 bits =
  type; 0x40 = object pointer or native bool), +48 u16 ArrayDim; a struct property has its
  Z_Construct_UScriptStruct function at +56, whose first rip-relative LEA loads the struct's
  FStructParams (that is how a struct property's type name is found; the super struct the same
  way from SuperFunc).
- Inner properties come right before their container: array/set element (same name), map value
  (same name) then key (`<name>_Key`), enum underlying type (`UnderlyingType`).

A class is found from one of its property names: the name string, the params struct pointing to
it, the array entry pointing to that struct, and the params block whose PropertyArray covers the
entry; a struct by its name. The usmap layout is replaced only when every usmap property is in the
exe list in the same order (the patch only added properties) and every added property has a type
the exe fully gives. Results are cached in cache/exeschema.json per exe (size and time).
"""

import json
import re
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "cache" / "exeschema.json"
VERSION = 2  # of the cache layout

GEN = {
    0x00: "ByteProperty", 0x01: "Int8Property", 0x02: "Int16Property", 0x03: "IntProperty",
    0x04: "Int64Property", 0x05: "UInt16Property", 0x06: "UInt32Property", 0x07: "UInt64Property",
    0x0A: "FloatProperty", 0x0B: "DoubleProperty", 0x0C: "BoolProperty", 0x0D: "SoftObjectProperty",
    0x0E: "WeakObjectProperty", 0x0F: "LazyObjectProperty", 0x10: "SoftObjectProperty",
    0x11: "ObjectProperty", 0x12: "ObjectProperty", 0x13: "InterfaceProperty", 0x14: "NameProperty",
    0x15: "StrProperty", 0x16: "ArrayProperty", 0x17: "MapProperty", 0x18: "SetProperty",
    0x19: "StructProperty", 0x1A: "DelegateProperty", 0x1B: "MulticastDelegateProperty",
    0x1D: "TextProperty", 0x1E: "EnumProperty", 0x1F: "FieldPathProperty",
}
LEA = re.compile(rb"[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]")


def exe_path():
    import game

    return game.GAME / "Arkansas" / "Binaries" / "Win64" / "TheOuterWorlds2-Win64-Shipping.exe"


class Exe:
    def __init__(self, path):
        self.b = b = path.read_bytes()
        pe = struct.unpack_from("<I", b, 0x3C)[0]
        nsec = struct.unpack_from("<H", b, pe + 6)[0]
        optsz = struct.unpack_from("<H", b, pe + 20)[0]
        opt = pe + 24
        self.base = struct.unpack_from("<Q", b, opt + 24)[0]
        self.secs = []
        for i in range(nsec):
            q = opt + optsz + 40 * i
            vsize, va, rsize, raw = struct.unpack_from("<IIII", b, q + 8)
            self.secs.append((va, vsize, raw, rsize))

    def va(self, off):
        for va, _vs, raw, rs in self.secs:
            if raw <= off < raw + rs:
                return self.base + va + off - raw
        return None

    def off(self, va):
        r = va - self.base
        for sva, _vs, raw, rs in self.secs:
            if sva <= r < sva + rs:
                return raw + r - sva
        return None

    def q(self, off):
        return struct.unpack_from("<Q", self.b, off)[0]

    def cstr(self, va):
        o = self.off(va) if va else None
        if o is None:
            return None
        e = self.b.find(b"\0", o, o + 256)
        if e < 0:
            return None
        try:
            s = self.b[o:e].decode("ascii")
        except UnicodeDecodeError:
            return None
        return s if s and s.isprintable() else None

    def find_all(self, pat, limit=64):
        out, i = [], self.b.find(pat)
        while i != -1 and len(out) < limit:
            out.append(i)
            i = self.b.find(pat, i + 1)
        return out

    def pointers_into(self, lo_va, hi_va):
        """File offsets of 8-aligned qwords whose value is in [lo_va, hi_va]."""
        out = []
        for block in range(lo_va >> 16, (hi_va >> 16) + 1):
            pat = struct.pack("<Q", block << 16)[2:]
            i = self.b.find(pat)
            while i != -1:
                o = i - 2
                if o % 8 == 0 and lo_va <= self.q(o) <= hi_va:
                    out.append(o)
                i = self.b.find(pat, i + 1)
        return out

    def struct_params_name(self, fn_va):
        """Name of the struct whose FStructParams the function at fn_va loads first, or None."""
        fo = self.off(fn_va) if fn_va else None
        if fo is None:
            return None
        code = self.b[fo : fo + 96]
        for m in LEA.finditer(code):
            i = m.start()
            tgt = fn_va + i + 7 + struct.unpack_from("<i", code, i + 3)[0]
            to = self.off(tgt)
            if to is not None:
                name = self.cstr(self.q(to + 24))
                if name:
                    return name
        return None

    def entries(self, arr_va, n):
        """[(name, gen flags, array dim, struct name or None)] of a PropertyArray."""
        o = self.off(arr_va)
        out = []
        for k in range(n):
            po = self.off(self.q(o + 8 * k))
            if po is None:
                return None
            name = self.cstr(self.q(po))
            if name is None:
                return None
            g = self.b[po + 24]
            dim = struct.unpack_from("<H", self.b, po + 48)[0]
            sname = self.struct_params_name(self.q(po + 56)) if g & 0x3F == 0x19 else None
            out.append((name, g, dim, sname))
        return out

    def arrays_with(self, prop):
        """[(PropertyArray va, count, struct name or None)] of property arrays holding `prop`."""
        found = []
        for so in self.find_all(b"\0" + prop.encode() + b"\0"):
            sva = self.va(so + 1)
            # one name string, a params struct for every class or struct with such a property
            for po in self.find_all(struct.pack("<Q", sva), limit=4000):
                for eo in self.find_all(struct.pack("<Q", self.va(po))):
                    if eo % 8:
                        continue
                    evap = self.va(eo)
                    for ho in self.pointers_into(evap - 8 * 4000, evap):
                        arr = self.q(ho)
                        if (evap - arr) % 8:
                            continue
                        name = self.cstr(self.q(ho - 8))
                        if name is not None:  # FStructParams
                            n = struct.unpack_from("<H", self.b, ho + 8)[0]
                        else:  # FClassParams: bit field word, NumProperties in bits 15-25
                            n = struct.unpack_from("<I", self.b, ho + 16)[0] >> 15 & 0x7FF
                        if 0 < n and arr <= evap < arr + 8 * n:
                            found.append((arr, n, name))
        return list(dict.fromkeys(found))

    def struct_by_name(self, name):
        """(items, super name or None) of the struct `name`, or None."""
        for so in self.find_all(b"\0" + name.encode() + b"\0"):
            sva = self.va(so + 1)
            for po in self.find_all(struct.pack("<Q", sva), limit=4000):
                if po % 8:
                    continue
                base = po - 24
                arr = self.q(base + 32)
                n = struct.unpack_from("<H", self.b, base + 40)[0]
                if self.off(arr) is None or not 0 < n < 2000:
                    continue
                ents = self.entries(arr, n)
                if not ents:
                    continue
                return top_level(ents), self.struct_params_name(self.q(base + 8))
        return None


def top_level(entries):
    """Container-aware list [(name, gen, dim, struct name, inner)]: inner properties folded in."""
    stack = []
    for name, g, dim, sname in entries:
        t = g & 0x3F
        item = [name, t, dim, sname, None]
        if t in (0x16, 0x18) and stack:  # array, set: element right before
            item[4] = [stack.pop()]
        elif t == 0x17 and len(stack) >= 2:  # map: value, then key, right before
            key, val = stack.pop(), stack.pop()
            item[4] = [key, val]
        elif t == 0x1E and stack and stack[-1][0] == "UnderlyingType":
            item[4] = [stack.pop()]
        stack.append(item)
    return stack


def to_type(item):
    """usmap-style type tuple from an item, or None if the exe does not say enough."""
    _name, t, _dim, sname, inner = item
    k = GEN.get(t)
    if k is None:
        return None
    if k == "StructProperty":
        return (k, sname) if sname else None
    if k in ("ArrayProperty", "SetProperty"):
        it = to_type(inner[0]) if inner else None
        return (k, it) if it else None
    if k == "MapProperty":
        if not inner:
            return None
        kt, vt = to_type(inner[0]), to_type(inner[1])
        return (k, kt, vt) if kt and vt else None
    if k == "EnumProperty":
        ut = to_type(inner[0]) if inner else ("ByteProperty",)
        return (k, ut, "?") if ut else None
    return (k,)


_exe = None
_cache = None


def _exe_obj():
    global _exe
    if _exe is None:
        _exe = Exe(exe_path())
    return _exe


def _load_cache():
    global _cache
    if _cache is None:
        st = exe_path().stat()
        key = f"{st.st_size}-{int(st.st_mtime)}"
        try:
            data = json.loads(CACHE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        ok = data.get("exe") == key and data.get("v") == VERSION
        _cache = data if ok else {"exe": key, "v": VERSION, "layouts": {}, "structs": {}}
    return _cache


def _save_cache():
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(_cache), encoding="utf-8")
    tmp.replace(CACHE)


def own_names(name, usmap_names):
    """Top-level property items of class or struct `name` in exe order, or None if not found.

    usmap_names: its own property names from the mappings (used to find and check it)."""
    cache = _load_cache()
    if name in cache["layouts"]:
        return cache["layouts"][name]
    result = None
    if usmap_names:
        exe = _exe_obj()
        structs, classes = {}, {}
        for anchor in sorted(set(usmap_names), key=len, reverse=True)[:3]:
            for arr, n, sname in exe.arrays_with(anchor):
                if sname is not None and sname != name:
                    continue
                ents = exe.entries(arr, n)
                if not ents:
                    continue
                items = top_level(ents)
                names = [i[0] for i in items]
                if _subsequence(usmap_names, names):
                    (structs if sname else classes)[arr] = items
        if len(structs) == 1:  # a struct of this very name
            result = next(iter(structs.values()))
        elif not structs:
            # a class (its params carry no name): only a few added properties, and only one fit;
            # a wider match is more likely another class sharing these property names
            fits = [i for i in classes.values() if len(i) - len(usmap_names) <= max(3, len(usmap_names) // 4)]
            if len(fits) == 1:
                result = fits[0]
    cache["layouts"][name] = result
    _save_cache()
    return result


def _subsequence(small, big):
    it = iter(big)
    return all(any(x == y for y in it) for x in small)


def _layout(items, known=None):
    """{index: (name, type)} from exe items; types of `known` names from the mappings."""
    out = []
    for item in items:
        if known and item[0] in known:
            out.extend((item[0], t) for t in known[item[0]])
            continue
        t = to_type(item)
        if t is None:
            return None
        out.extend((item[0], t) for _ in range(max(1, item[2])))
    return dict(enumerate(out))


def patched(name, usmap_props):
    """{index: (name, type)} for own properties if the exe shows added ones, else None.

    usmap_props: the mappings' own {index: (name, type)} (static arrays repeat a name)."""
    order = [usmap_props[i] for i in sorted(usmap_props)]
    names = list(dict.fromkeys(n for n, _t in order))
    if not names:
        return None
    try:
        items = own_names(name, names)
    except OSError:
        return None
    if not items or [i[0] for i in items] == names:
        return None
    known = {}
    for n, t in order:
        known.setdefault(n, []).append(t)
    return _layout(items, known)


def new_struct(name):
    """{"super": name or None, "props": {index: (name, type)}} of a struct the mappings lack."""
    cache = _load_cache()
    if name not in cache["structs"]:
        try:
            found = _exe_obj().struct_by_name(name)
        except OSError:
            found = None
        cache["structs"][name] = list(found) if found else None
        _save_cache()
    found = cache["structs"][name]
    if not found:
        return None
    props = _layout(found[0])
    return None if props is None else {"super": found[1], "props": props}
