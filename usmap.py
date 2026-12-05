"""Reader for .usmap mappings: the property layout of the game's classes and structs, needed to read
unversioned properties in cooked packages (the game stores blueprint values without names).

The mappings file is not part of this repository. Download "Up-To-Date Unreal Mappings" (Nexus Mods,
The Outer Worlds 2, mod 103; file for the game version you have) and put the .usmap into
cache/mappings/. Without it the app still runs, without rarity colours.

Format (usmap version 4, uncompressed; checked on the 1.2.0.1 file):
  u16 magic 0x30C4, u8 version, [version>=1: i32 has_versioning (+ versions if set)],
  u8 compression (0 = none), u32 compressed size, u32 size, then the data:
  names    u32 count, each [u16 len][bytes]
  enums    u32 count, each [u32 name][u16 count] + count x [u64 value][u32 name]
  structs  u32 count, each [u32 name][u32 super or -1][u16 prop count][u16 serialized count]
           + serialized count x [u16 index][u8 array dim][u32 name][type]
  type     u8 id; Enum: [type][u32 enum]; Struct: [u32 struct]; Array, Set, Optional: [type];
           Map: [type][type]
  then an optional UE4SS extension block starting with "CEXT" (ignored).
"""

import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIR = ROOT / "cache" / "mappings"

TYPES = [
    "ByteProperty", "BoolProperty", "IntProperty", "FloatProperty", "ObjectProperty", "NameProperty",
    "DelegateProperty", "DoubleProperty", "ArrayProperty", "StructProperty", "StrProperty",
    "TextProperty", "InterfaceProperty", "MulticastDelegateProperty", "WeakObjectProperty",
    "LazyObjectProperty", "AssetObjectProperty", "SoftObjectProperty", "UInt64Property",
    "UInt32Property", "UInt16Property", "Int64Property", "Int16Property", "Int8Property",
    "MapProperty", "SetProperty", "EnumProperty", "FieldPathProperty", "OptionalProperty",
    "Utf8StrProperty", "AnsiStrProperty",
]


class Mappings:
    def __init__(self, path):
        self.path = Path(path)
        b = self.path.read_bytes()
        magic, ver = struct.unpack_from("<HB", b, 0)
        if magic != 0x30C4:
            raise ValueError("not a usmap file")
        q = 3
        if ver >= 1:
            (has_ver,) = struct.unpack_from("<i", b, q)
            q += 4
            if has_ver:
                raise ValueError("usmap with version info: not supported")
        comp, csize, size = struct.unpack_from("<BII", b, q)
        q += 9
        if comp != 0:
            raise ValueError(f"compressed usmap ({comp}): not supported")
        self.version = ver
        self._own, self._missing = {}, set()
        self._b, self._q = b, q
        n = self._u32()
        self.names = []
        for _ in range(n):
            ln = self._u16() if ver >= 2 else self._u8()
            self.names.append(b[self._q : self._q + ln].decode("utf-8", "replace"))
            self._q += ln
        self.enums = {}
        for _ in range(self._u32()):
            name = self.names[self._u32()]
            cnt = self._u16() if ver >= 3 else self._u8()
            vals = {}
            for i in range(cnt):
                if ver >= 4:
                    v = struct.unpack_from("<Q", b, self._q)[0]
                    self._q += 8
                else:
                    v = i
                vals[v] = self.names[self._u32()]
            self.enums[name] = vals
        self.structs = {}
        for _ in range(self._u32()):
            name = self.names[self._u32()]
            sup = self._u32()
            prop_count = self._u16()
            ser = self._u16()
            props = {}
            for _ in range(ser):
                idx = self._u16()
                dim = self._u8()
                pname = self.names[self._u32()]
                t = self._type()
                for k in range(dim):
                    props[idx + k] = (pname, t)
            self.structs[name] = {
                "super": None if sup == 0xFFFFFFFF else self.names[sup],
                "count": prop_count,
                "props": props,
            }
        # UE4SS appends an extension block ("CEXT": package paths ...), not needed here
        if self._q != len(b) and b[self._q : self._q + 4] != b"CEXT":
            raise ValueError(f"usmap: {len(b) - self._q} bytes left over")
        del self._b

    def _u8(self):
        v = self._b[self._q]
        self._q += 1
        return v

    def _u16(self):
        (v,) = struct.unpack_from("<H", self._b, self._q)
        self._q += 2
        return v

    def _u32(self):
        (v,) = struct.unpack_from("<I", self._b, self._q)
        self._q += 4
        return v

    def _type(self):
        tid = self._u8()
        t = TYPES[tid] if tid < len(TYPES) else f"?{tid}"
        if t == "EnumProperty":
            inner = self._type()
            return (t, inner, self.names[self._u32()])
        if t == "StructProperty":
            return (t, self.names[self._u32()])
        if t in ("ArrayProperty", "SetProperty", "OptionalProperty"):
            return (t, self._type())
        if t == "MapProperty":
            return (t, self._type(), self._type())
        return (t,)

    def own(self, name):
        """(own {index: (name, type)}, own count) of a class or struct. When the game exe shows
        properties a patch added after these mappings were made, the layout comes from the exe
        (exeschema.py); without an exe or on any doubt, from the mappings."""
        if name not in self._own:
            s = self.structs[name]
            try:
                import exeschema

                p = exeschema.patched(name, s["props"])
            except Exception:
                p = None
            self._own[name] = (p, len(p)) if p else (s["props"], s["count"])
        return self._own[name]

    def known(self, name):
        """Whether a class or struct is in the mappings or, added by a later patch, in the exe."""
        if name not in self.structs and name not in self._missing:
            try:
                import exeschema

                s = exeschema.new_struct(name)
            except Exception:
                s = None
            if s is None:
                self._missing.add(name)
            else:
                self.structs[name] = {"super": s["super"], "count": len(s["props"]), "props": s["props"]}
                self._own[name] = (s["props"], len(s["props"]))
        return name in self.structs

    def schema(self, name):
        """Property index -> (name, type) for a class or struct, super properties after its own
        (unversioned order); None if the class is not in the mappings."""
        if not self.known(name):
            return None
        out, base, cur = {}, 0, name
        while cur:
            if not self.known(cur):
                return None
            props, count = self.own(cur)
            for i, v in props.items():
                out[base + i] = v
            base += count
            cur = self.structs[cur]["super"]
        return out


_m = None


def mappings():
    """The newest .usmap in cache/mappings/, or None if there is none."""
    global _m
    if _m is None:
        files = sorted(DIR.glob("*.usmap"), key=lambda f: f.stat().st_mtime)
        _m = Mappings(files[-1]) if files else False
    return _m or None
