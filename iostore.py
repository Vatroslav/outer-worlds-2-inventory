"""Read-only access to Unreal Engine 5 IoStore containers (.utoc/.ucas) and Zen packages.

Written for The Outer Worlds 2 (UE 5.4, unencrypted container, Oodle compression). Nothing is
ever written to the game folder; chunks are read into memory.

Oodle blocks are decompressed with the `kraken_decompressor` package (an open-source Oodle/Kraken
decoder). Its Python wrapper allocates the output buffer at exactly the requested size, while the
decoder may write up to 64 bytes past the end, which can corrupt the heap on some blocks. So the
native function is called directly with padded buffers (see `_kraken_raw`).
"""

import struct
import threading
from pathlib import Path


def _be40(b):
    return int.from_bytes(b, "big")


def _kraken_raw():
    """The internal Kraken_Decompress from the kraken_decompressor .pyd, called with own buffers.

    Its address is the only E8 call inside the wrapper function (function bounds from .pdata).
    """
    import ctypes

    from kraken_decompressor import kraken_decompressor as kmod

    d = Path(kmod.__file__).read_bytes()
    (pe,) = struct.unpack_from("<I", d, 0x3C)
    (nsec,) = struct.unpack_from("<H", d, pe + 6)
    (optsz,) = struct.unpack_from("<H", d, pe + 20)
    secs = {}
    for i in range(nsec):
        s = pe + 24 + optsz + 40 * i
        vsz, va, _rsz, raw = struct.unpack_from("<IIII", d, s + 8)
        secs[d[s : s + 8].rstrip(b"\0")] = (va, vsz, raw)
    base = ctypes.WinDLL(kmod.__file__)._handle
    ml = ctypes.c_void_p.from_address(id(kmod.decompress) + 16).value  # PyCFunctionObject.m_ml
    rva = ctypes.c_void_p.from_address(ml + 8).value - base  # PyMethodDef.ml_meth
    va, vsz, raw = secs[b".pdata"]
    funcs = [struct.unpack_from("<II", d, raw + 12 * i) for i in range(vsz // 12)]
    begin, end = next(f for f in funcs if f[0] <= rva < f[1])
    tva, _, traw = secs[b".text"]
    code = d[traw + begin - tva : traw + end - tva]
    starts = {f[0] for f in funcs}
    targets = []
    for i in range(len(code) - 5):
        if code[i] == 0xE8:
            t = begin + i + 5 + struct.unpack_from("<i", code, i + 1)[0]
            if t in starts:
                targets.append(t)
    if len(targets) != 1:
        raise RuntimeError(f"Kraken_Decompress is ambiguous: {targets}")
    proto = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
    fn = proto(base + targets[0])

    def decompress(src, size):
        s = ctypes.create_string_buffer(src + bytes(64), len(src) + 64)
        out = ctypes.create_string_buffer(size + 256)
        if fn(s, len(src), out, size) != size:
            raise ValueError("Kraken block could not be decompressed")
        return out.raw[:size]

    return decompress


_kraken = None


def kraken_decompress(src, size):
    global _kraken
    if _kraken is None:
        _kraken = _kraken_raw()
    return _kraken(src, size)


class IoStore:
    """One IoStore container (.utoc + .ucas)."""

    def __init__(self, utoc):
        self.utoc = Path(utoc)
        self.ucas = self.utoc.with_suffix(".ucas")
        d = self.utoc.read_bytes()
        if d[:16] != b"-==--==--==--==-":
            raise ValueError("not an IoStore TOC")
        self.version = d[16]
        (hs, ec, cbec, cbes, cmnc, cmnl, cbs, dis, _pc) = struct.unpack_from("<9I", d, 20)
        self.flags = d[80]
        if self.flags & 2:
            raise ValueError("container is encrypted")
        (phs,) = struct.unpack_from("<I", d, 84)
        (nophs,) = struct.unpack_from("<I", d, 96)
        self.block_size = cbs
        p = hs
        # chunk ids: [u64 id][u16 index][u8 pad][u8 type]; for package data the id is the package id
        self.chunk_ids = [struct.unpack_from("<QHxB", d, p + 12 * i) for i in range(ec)]
        p += 12 * ec
        self.offlen = []
        for i in range(ec):
            e = d[p + 10 * i : p + 10 * i + 10]
            self.offlen.append((_be40(e[:5]), _be40(e[5:])))
        p += 10 * ec
        p += 4 * phs + 4 * nophs
        self.blocks = []
        for i in range(cbec):
            e = d[p + cbes * i : p + cbes * i + cbes]
            off = int.from_bytes(e[0:5], "little")
            csize = int.from_bytes(e[5:8], "little")
            usize = int.from_bytes(e[8:11], "little")
            self.blocks.append((off, csize, usize, e[11]))
        p += cbes * cbec
        self.methods = [""]
        for i in range(cmnc):
            self.methods.append(d[p + cmnl * i : p + cmnl * (i + 1)].rstrip(b"\0").decode())
        p += cmnl * cmnc
        if self.flags & 4:  # signed
            (sig_size,) = struct.unpack_from("<i", d, p)
            p += 4 + 2 * sig_size + 20 * cbec
        self.files = {}
        if self.flags & 8 and dis:
            self._read_dir_index(d[p : p + dis])
        self._fh = None
        # one file handle for the container: seek + read must not interleave between threads (the
        # page's requests and worlditems' background read; 2026-12-04 that gave "Kraken block could
        # not be decompressed")
        self._fh_lock = threading.Lock()

    def _read_dir_index(self, b):
        def fstr(q):
            (n,) = struct.unpack_from("<i", b, q)
            q += 4
            if n < 0:
                return b[q : q - 2 * n].decode("utf-16-le").rstrip("\0"), q - 2 * n
            return b[q : q + n].rstrip(b"\0").decode("latin-1"), q + n

        mount, q = fstr(0)
        (nd,) = struct.unpack_from("<i", b, q)
        q += 4
        dirs = [struct.unpack_from("<4I", b, q + 16 * i) for i in range(nd)]
        q += 16 * nd
        (nf,) = struct.unpack_from("<i", b, q)
        q += 4
        files = [struct.unpack_from("<3I", b, q + 12 * i) for i in range(nf)]
        q += 12 * nf
        (ns,) = struct.unpack_from("<i", b, q)
        q += 4
        strings = []
        for _ in range(ns):
            s, q = fstr(q)
            strings.append(s)
        none = 0xFFFFFFFF

        def walk(di, path):
            name, first_child, _next_sib, first_file = dirs[di]
            if name != none:
                path = path + strings[name] + "/"
            f = first_file
            while f != none:
                fname, nxt, user = files[f]
                self.files[path + strings[fname]] = user
                f = nxt
            c = first_child
            while c != none:
                walk(c, path)
                c = dirs[c][2]

        walk(0, mount)

    def read_chunk(self, index):
        off, length = self.offlen[index]
        bs = self.block_size
        first = off // bs
        last = (off + length - 1) // bs
        out = bytearray()
        for bi in range(first, last + 1):
            boff, csize, usize, meth = self.blocks[bi]
            with self._fh_lock:
                if self._fh is None:
                    self._fh = open(self.ucas, "rb")
                self._fh.seek(boff)
                raw = self._fh.read(csize)
            if meth == 0:
                out += raw[:usize]
            elif self.methods[meth].lower() == "oodle":
                out += kraken_decompress(raw, usize)
            else:
                raise ValueError(f"unknown compression {self.methods[meth]}")
        start = off - first * bs
        return bytes(out[start : start + length])


def script_objects(global_utoc):
    """{FPackageObjectIndex: "/Script/Module.Object"} from the ScriptObjects chunk (type 5) of
    global.utoc: a name batch, then [i32 count] x [u32 name][u32 number][u64 global index]
    [u64 outer][u64 cdo class]."""
    g = IoStore(global_utoc)
    i = next(k for k, c in enumerate(g.chunk_ids) if c[2] == 5)
    d = g.read_chunk(i)
    names, p = ZenPackage._read_names(d, 0)
    (n,) = struct.unpack_from("<i", d, p)
    p += 4
    rows = {}
    for k in range(n):
        ni, nn, gi, outer, _cdo = struct.unpack_from("<IIQQQ", d, p + 32 * k)
        base = names[ni & 0x3FFFFFFF]
        rows[gi] = (f"{base}_{nn - 1}" if nn else base, outer)
    out = {}
    for gi, (name, outer) in rows.items():
        parts = [name]
        seen = 0
        while outer in rows and seen < 16:
            parts.append(rows[outer][0])
            outer = rows[outer][1]
            seen += 1
        parts.reverse()
        out[gi] = parts[0] + ("." + ".".join(parts[1:]) if len(parts) > 1 else "")
    return out


class ZenPackage:
    """Cooked package (Zen format, UE 5.3+): names, export map, export data."""

    def __init__(self, data):
        self.data = data
        (
            has_ver,
            self.header_size,
            _name_idx,
            _name_num,
            _flags,
            self.cooked_header_size,
            _imp_hashes,
            self.import_map_off,
            self.export_map_off,
            self.export_bundle_off,
            _dep_headers,
            _dep_entries,
            _imp_pkg_names,
        ) = struct.unpack_from("<IIIIIIiiiiiii", data, 0)
        p = 52
        if has_ver:
            p += 4 + 8 + 4
            (n,) = struct.unpack_from("<i", data, p)
            p += 4 + 20 * n
        self.names, p = self._read_names(data, p)
        n_exp = (self.export_bundle_off - self.export_map_off) // 72
        self.exports = []
        for i in range(n_exp):
            q = self.export_map_off + 72 * i
            off, size, ni, nn = struct.unpack_from("<QQII", data, q)
            outer, cls, _sup, _tmpl = struct.unpack_from("<4Q", data, q + 24)
            self.exports.append(
                {"name": self.name(ni, nn), "offset": self.header_size + off, "size": size, "outer": outer, "class": cls}
            )

    @staticmethod
    def _read_names(d, p):
        (count,) = struct.unpack_from("<I", d, p)
        p += 4
        if count == 0:
            return [], p
        p += 4 + 8 + 8 * count
        headers = [(d[p + 2 * i], d[p + 2 * i + 1]) for i in range(count)]
        p += 2 * count
        names = []
        for h0, h1 in headers:
            n = ((h0 & 0x7F) << 8) | h1
            if h0 & 0x80:
                p += p & 1
                names.append(d[p : p + 2 * n].decode("utf-16-le"))
                p += 2 * n
            else:
                names.append(d[p : p + n].decode("latin-1"))
                p += n
        return names, p

    def export_entry(self, i):
        """Export i with its class, super and template as FPackageObjectIndex (u64)."""
        q = self.export_map_off + 72 * i
        outer, cls, sup, tmpl = struct.unpack_from("<4Q", self.data, q + 24)
        return dict(self.exports[i], outer=outer, class_index=cls, super_index=sup, template=tmpl)

    def imported_packages(self):
        """Names of the imported packages (name batch at ImportedPackageNamesOffset, UE 5.3+)."""
        (off,) = struct.unpack_from("<i", self.data, 48)
        names, _p = self._read_names(self.data, off)
        return names

    def name(self, index, number):
        base = self.names[index & 0x3FFFFFFF]
        return f"{base}_{number - 1}" if number else base

    def export_data(self, e):
        return self.data[e["offset"] : e["offset"] + e["size"]]
