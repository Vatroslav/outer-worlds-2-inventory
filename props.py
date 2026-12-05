"""Item blueprint properties (rarity, ...) read from the game's packages with the usmap mappings.

- Cooked blueprints store unversioned properties: a header of fragments (u16: skip 7 bits,
  has-zeroes bit 7, last bit 8, value count from bit 9), an optional zero mask, then the values
  in schema order without names or sizes. The schema (index -> name, type) comes from usmap.py:
  a class's own properties first, then its super's.
- An item blueprint (X_C) is a data-only class: on every item checked its CDO parses with the
  native class schema alone, i.e. the blueprint adds no properties (checked by reading the whole
  CDO and ending exactly before its 4 trailing zero bytes, see chain()).
- A CDO holds only values that differ from its template (the parent class CDO). The template is
  in the export map: a package import (parent blueprint, resolved through the imported package
  names) or a script import (the native class CDO, resolved through global.utoc ScriptObjects).
  So a value is looked up from the item up its template chain; not found = the native default.
"""

import struct

import game
import iostore
import usmap
from iostore import ZenPackage

# Structs with their own binary layout (not unversioned properties). Sizes as in UE 5.4 with
# double precision vectors.
FIXED = {
    "Vector": 24, "Vector2D": 16, "Vector4": 32, "Rotator": 24, "Quat": 32, "Vector3f": 12,
    "Vector2f": 8, "Vector4f": 16, "Rotator3f": 12, "Quat4f": 16, "IntPoint": 8, "IntVector": 12,
    "IntVector2": 8, "IntVector4": 16, "Color": 4, "LinearColor": 16, "Plane": 32, "Guid": 16,
    "DateTime": 8, "Timespan": 8, "FrameNumber": 4, "Box": 49, "Box2D": 33, "Box2f": 17,
    "Matrix": 128, "TwoVectors": 48, "SimpleCurveKey": 8, "RichCurveKey": 27, "FrameRate": 8,
    "NavAgentSelector": 4,
    # FKeyHandleMap writes nothing outside the editor's undo buffer, yet a curve can list it
    # (the skill curves of Guns_Skill, 2026-12-05: with 0 bytes the CDO reads to its exact end)
    "KeyHandleMap": 0,
}

_script = None


def script():
    global _script
    if _script is None:
        _script = iostore.script_objects(game.PAKS / "global.utoc")
    return _script


class Reader:
    def __init__(self, data, names):
        self.b, self.q, self.names = data, 0, names
        self.m = usmap.mappings()

    def take(self, n):
        v = self.b[self.q : self.q + n]
        if len(v) != n:
            raise ValueError("read past the end")
        self.q += n
        return v

    def unpack(self, fmt):
        v = struct.unpack_from(fmt, self.b, self.q)
        self.q += struct.calcsize(fmt)
        return v[0] if len(v) == 1 else v

    def name(self):
        i, n = self.unpack("<II")
        base = self.names[i & 0x3FFFFFFF] if (i & 0x3FFFFFFF) < len(self.names) else f"?{i}"
        return f"{base}_{n - 1}" if n else base

    def fstring(self):
        n = self.unpack("<i")
        if n < 0:
            return self.take(-2 * n).decode("utf-16-le").rstrip("\0")
        return self.take(n).decode("utf-8", "replace").rstrip("\0")

    def text(self):
        _flags = self.unpack("<I")
        hist = self.unpack("<b")
        if hist == -1:
            if self.unpack("<I"):
                return self.fstring()
            return ""
        if hist == 0:
            ns, key, src = self.fstring(), self.fstring(), self.fstring()
            return src
        if hist == 11:
            return (self.name(), self.fstring())
        raise ValueError(f"FText history {hist}")

    def soft_path(self):
        pkg, asset = self.name(), self.name()
        sub = self.fstring()
        return f"{pkg}.{asset}" + (f":{sub}" if sub else "")

    def struct(self, sname):
        if sname in FIXED:
            return self.take(FIXED[sname])
        if sname in ("SoftObjectPath", "SoftClassPath"):
            return self.soft_path()
        if sname == "GameplayTagContainer":
            return [self.name() for _ in range(self.unpack("<i"))]
        schema = self.m.schema(sname)
        if schema is None:
            raise ValueError(f"struct {sname} not in mappings")
        return {schema[i][0]: v for i, v in self.properties(schema).items()}

    def value(self, t, zero=False, inner=False):
        """inner: an element of an array, set or map. There an enum is an FName (EItemTier::Four),
        at the top level its integer (the armor tier map of ArmorType_Player_Heavy, 2026-12-05)."""
        k = t[0]
        if zero:
            return None
        if k in ("BoolProperty", "ByteProperty", "Int8Property"):
            return self.take(1)[0]
        if k in ("IntProperty",):
            return self.unpack("<i")
        if k in ("UInt32Property",):
            return self.unpack("<I")
        if k == "FloatProperty":
            return self.unpack("<f")
        if k == "DoubleProperty":
            return self.unpack("<d")
        if k in ("Int64Property",):
            return self.unpack("<q")
        if k in ("UInt64Property",):
            return self.unpack("<Q")
        if k == "Int16Property":
            return self.unpack("<h")
        if k == "UInt16Property":
            return self.unpack("<H")
        if k in ("ObjectProperty", "InterfaceProperty", "WeakObjectProperty"):
            return ("obj", self.unpack("<i"))
        if k == "LazyObjectProperty":
            return self.take(16)
        if k == "NameProperty":
            return self.name()
        if k in ("StrProperty", "Utf8StrProperty", "AnsiStrProperty"):
            return self.fstring()
        if k == "TextProperty":
            return self.text()
        if k in ("SoftObjectProperty", "AssetObjectProperty"):
            return self.soft_path()
        if k == "EnumProperty":
            return self.name() if inner else self.value(t[1])
        if k == "StructProperty":
            return self.struct(t[1])
        if k == "ArrayProperty":
            return [self.value(t[1], inner=True) for _ in range(self.unpack("<i"))]
        if k == "SetProperty":
            for _ in range(self.unpack("<i")):
                self.value(t[1], inner=True)
            return [self.value(t[1], inner=True) for _ in range(self.unpack("<i"))]
        if k == "MapProperty":
            for _ in range(self.unpack("<i")):
                self.value(t[1], inner=True)
            out = []
            for _ in range(self.unpack("<i")):
                out.append((self.value(t[1], inner=True), self.value(t[2], inner=True)))
            return out
        if k == "DelegateProperty":
            return (self.unpack("<i"), self.name())
        if k == "MulticastDelegateProperty":
            return [(self.unpack("<i"), self.name()) for _ in range(self.unpack("<i"))]
        if k == "FieldPathProperty":
            path = [self.name() for _ in range(self.unpack("<i"))]
            self.unpack("<i")
            return path
        if k == "OptionalProperty":
            return self.value(t[1]) if self.take(1)[0] else None
        raise ValueError(f"property type {k}")

    def properties(self, schema):
        """Unversioned header + values: {index: value}; zero-masked values are None."""
        frags = []
        while True:
            v = self.unpack("<H")
            frags.append((v & 0x7F, bool(v & 0x80), v >> 9))
            if v & 0x100:
                break
        nz = sum(n for _s, z, n in frags if z)
        mask = 0
        if nz:
            nbytes = 1 if nz <= 8 else 2 if nz <= 16 else 4 * ((nz + 31) // 32)
            mask = int.from_bytes(self.take(nbytes), "little")
        out, idx, zi = {}, 0, 0
        for skip, has_zero, num in frags:
            idx += skip
            for _ in range(num):
                zero = False
                if has_zero:
                    zero = bool(mask >> zi & 1)
                    zi += 1
                if idx not in schema:
                    raise ValueError(f"property index {idx} not in schema")
                out[idx] = self.value(schema[idx][1], zero)
                idx += 1
        return out


def chain(path):
    """([(package path, CDO properties by name)], native class) from the item up its templates."""
    m = usmap.mappings()
    cdos, cur = [], path
    for _ in range(12):
        raw = game.package_bytes(cur)
        if raw is None:
            raise ValueError(f"package {cur} not found")
        z = ZenPackage(raw)
        i = next(k for k, e in enumerate(z.exports) if e["name"].startswith("Default__"))
        e = z.export_entry(i)
        cdos.append((cur, z, i))
        t = e["template"]
        if t >> 62 == 1:  # script import: the native class CDO
            native = script()[t].rsplit(".", 1)[-1].removeprefix("Default__")
            break
        if t >> 62 == 2:  # package import: the parent blueprint
            cur = z.imported_packages()[(t >> 32) & 0x3FFFFFFF]
            continue
        raise ValueError(f"{cur}: CDO template {t:x}")
    else:
        raise ValueError(f"{path}: template chain too long")
    schema = m.schema(native)
    if schema is None:
        raise ValueError(f"{native} not in mappings")
    out = []
    for pkg, z, i in cdos:
        data = z.export_data(z.exports[i])
        r = Reader(data, z.names)
        vals = r.properties(schema)
        # every CDO ends with 4 zero bytes after its properties (all 80 items of a save, 1.2.0.1)
        if r.q != len(data) - 4 or data[-4:] != bytes(4):
            raise ValueError(f"{pkg}: CDO read ends at {r.q} of {len(data)}")
        out.append((pkg, {schema[k][0]: v for k, v in vals.items()}))
    return out, native


_pkgs = {}


def package(path):
    """ZenPackage of a /Game/... path (kept in memory), or None if the game has no such package."""
    if path not in _pkgs:
        raw = game.package_bytes(path)
        _pkgs[path] = ZenPackage(raw) if raw else None
    return _pkgs[path]


def resolve(z, idx):
    """An object reference ('obj', idx) of package z -> (package path, object name).

    idx > 0 is export idx-1 of z itself; idx < 0 is import -idx-1: a u64 in the import map, top
    bits 2 = another package (package index in bits 32-61, the low 32 bits index the imported public
    export hashes; the object is the export of that package whose public hash matches, u64 at +56 of
    its export map entry), top bits 1 = a script object (/Script/...). (None, None) for null."""
    if idx > 0:
        return (None, z.exports[idx - 1]["name"])
    if idx == 0:
        return (None, None)
    (v,) = struct.unpack_from("<Q", z.data, z.import_map_off + 8 * (-idx - 1))
    if v >> 62 == 1:
        full = script().get(v)
        return ("/Script", full.rsplit(".", 1)[-1] if full else None)
    if v >> 62 != 2:
        return (None, None)
    path = z.imported_packages()[(v >> 32) & 0x3FFFFFFF]
    (hashes,) = struct.unpack_from("<i", z.data, 24)
    (h,) = struct.unpack_from("<Q", z.data, hashes + 8 * (v & 0xFFFFFFFF))
    t = package(path)
    if t is not None:
        for i, e in enumerate(t.exports):
            if struct.unpack_from("<Q", t.data, t.export_map_off + 72 * i + 56)[0] == h:
                return (path, e["name"])
    return (path, None)


def lookup(path, prop, default=None):
    """Value of a property for an item blueprint, from the nearest CDO that sets it."""
    cdos, _native = chain(path)
    for _pkg, vals in cdos:
        if prop in vals and vals[prop] is not None:
            return vals[prop]
    return default


def material_colors(path):
    """{parameter: (r, g, b, a) linear} of a material instance's vector parameters."""
    raw = game.package_bytes(path)
    if raw is None or usmap.mappings() is None:
        return {}
    z = ZenPackage(raw)
    name = path.rsplit("/", 1)[-1]
    e = next(e for e in z.exports if e["name"] == name)
    vals = Reader(z.export_data(e), z.names).properties(usmap.mappings().schema("MaterialInstanceConstant"))
    schema = usmap.mappings().schema("MaterialInstanceConstant")
    out = {}
    for k, v in vals.items():
        if schema[k][0] == "VectorParameterValues":
            for p in v:
                out[p["ParameterInfo"]["Name"]] = struct.unpack("<4f", p["ParameterValue"])
    return out


RARITY = {0: "common", 1: "uncommon", 2: "unique", 3: "science"}


def rarity(path):
    """common / uncommon / unique / science, or None without mappings or if unreadable."""
    if usmap.mappings() is None:
        return None
    try:
        return RARITY.get(lookup(path, "ItemRarity", 0))
    except Exception:
        return None
