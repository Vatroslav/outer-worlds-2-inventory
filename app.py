"""QUACK (Questionably Useful Auxiliary Companion Kit) for The Outer Worlds 2: a small local
server and a window that shows your inventory from the newest save, styled with the game's own
tiles, icons and fonts.

How it works:
- Save: save.py (stacks, counts, item class, junk flag, installed mods).
- Game files: game.py (item name and description from the game text, icon and breakdown
  materials from the item blueprint; weapons take their type name and icon from the _BASE parent).
- Extracted assets go to cache/ (git-ignored): icons, tile art, fonts, items.json. Nothing from
  the game is part of this repository.
- The page (index.html) asks /state every 1.5 s; the server re-reads the save only when the newest
  SaveGame.dat changes, i.e. when the game saves.
- Locked view: locked.py reads new Steam screenshots in the background (/locked, /shot/<name>,
  POST /locked/remove, POST /locked/latest-save); worldmap.py adds the region map, shown only where
  the fog of war is lifted, with each entry's spot on it.
- Map view: the same region map from /locked, plus where you stood in the newest save and your own
  markers (markers.py; POST /markers/add {code, u, v, kind, text, floor}, /markers/edit {id, kind,
  text}, /markers/remove {id}). In a cave, town or building the Local map comes first (/locked
  "local"); a note added on it sends its floor, so u, v are on that floor's map.
- Read aloud view: play and pause for the separate read-aloud reader (/reader/state,
  POST /reader/play, POST /reader/pause, POST /reader/volume; see reader_call). The app can start
  the reader too (reader-start.txt, see start_reader).
- Save backups: backup.py copies every new save into save-backups/ (watcher and --open).

- Weapon DPS, armor rating and the effects of armor and helmets come from stats.py (blueprint
  values, the installed mods and the Guns skill in the save); the Weapons tab groups by weapon kind.

Not shown (yet): prices, amounts of breakdown materials.

Usage:
  python app.py            # extract assets and print a summary
  python app.py --serve    # server only, http://127.0.0.1:8771/ (--port=N for another port;
                           # --save=PATH reads that SaveGame.dat as the newest, for tests)
  pythonw app.py --open    # window right away, also without the game (server lives with it)
  pythonw app.py --watch   # wait for the game; open the window when it starts (start.bat)
"""

import json
import re
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import backup
import locked
import save as ts

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "cache"
ASSETS = CACHE / "assets"
PAGE = ROOT / "index.html"
PORT = 8771
_tg = None


def tg():
    """Game file reader (needs kraken_decompressor), loaded on first use."""
    global _tg
    if _tg is None:
        import game

        _tg = game
    return _tg


# --- item data from the game ------------------------------------------------------------

GAME_PATH = re.compile(rb"/Game/(?:(?!/Game/)[A-Za-z0-9_/\-])+")


def _texts(raw, table):
    """FText references `01 03 [u32 id]` in file order. Ids below 10 count only inside a run of
    FTexts (name, description, ...): elsewhere they are false hits in numeric data."""
    out = []
    for m in re.finditer(rb"\x01\x03(?=.{4})", raw, re.S):
        a = m.start()
        sid = int.from_bytes(raw[a + 2 : a + 6], "little")
        chained = raw[a + 6 : a + 8] == b"\x01\x03" or raw[a - 6 : a - 4] == b"\x01\x03"
        if (sid >= 10 or chained) and sid in table and table[sid] not in out:
            out.append(table[sid])
    return out


def _is_name(t):
    return len(t) <= 48 and not t.rstrip().endswith((".", "!", "?")) and "\n" not in t


_brands = None


def brand_names():
    """Brand names (/Game/Blueprints/Item/Brands/*): never an item's own name."""
    global _brands
    if _brands is None:
        table = tg().item_texts()
        _brands = set()
        s = tg().store()
        for k in s.files:
            if "/Content/Blueprints/Item/Brands/" in k and k.endswith(".uasset"):
                for t in _texts(s.read_chunk(s.files[k]), table):
                    if _is_name(t):
                        _brands.add(t)
    return _brands


def _parent(path, names):
    """Parent blueprint: the package path in the names with the longest shared class prefix."""
    own = path.rsplit("/", 1)[-1].lower()
    best, best_len = None, 0
    for n in names:
        if not n.startswith("/Game/Blueprints/") or n == path:
            continue
        last = n.rsplit("/", 1)[-1].lower()
        k = 0
        while k < min(len(own), len(last)) and own[k] == last[k]:
            k += 1
        if k > best_len and k >= len(last) * 0.6:
            best, best_len = n, k
    return best


def item_info(path, depth=0):
    """{name, brand, texts, icon, mats} for an item blueprint; missing parts come from parents."""
    raw = tg().package_bytes(path)
    if raw is None:
        return {"name": None, "brand": None, "texts": [], "icon": None, "mats": []}
    names = tg().ZenPackage(raw).names
    texts = _texts(raw, tg().item_texts())
    brands = brand_names()
    brand = next((t for t in texts if t in brands), None)
    texts = [t for t in texts if t not in brands]
    name = next((t for t in texts if _is_name(t)), None)
    soft = [m.group().decode() for m in GAME_PATH.finditer(raw)]
    icon = next((s for s in soft if "/UI/Art/HUD/InventoryItems/" in s), None)
    mats = []
    for s in soft:
        if "/Crafting/Materials/" in s and s != path and s not in mats:
            mats.append(s)
    if brand is None and "/WEAP/Class_" in path and name:
        # on weapons the maker is the second short text after the type name
        brand = next((t for t in texts[texts.index(name) + 1 :] if _is_name(t)), None)
        texts = [t for t in texts if t != brand]
    info = {"name": name, "brand": brand, "texts": [t for t in texts if t != name], "icon": icon, "mats": mats}
    if name is None and "/Recipes/" in path:
        # recipes have no name of their own: "Recipe: " + the crafted item (the last item path in
        # the recipe blueprint). Derived here; the game may word it differently.
        out = [s for s in soft if "/Game/Blueprints/" in s and s != path and "/Crafting/Materials/" not in s]
        if out and depth == 0:
            what = item_info(out[-1], depth + 1)["name"]
            info["name"] = f"Recipe: {what}" if what else None
        info["mats"] = []  # a recipe's materials are its ingredients, not breakdown output
    if (info["name"] is None or info["icon"] is None) and depth < 4:
        par = _parent(path, names)
        others = [par] if par else []
        if info["icon"] is None:  # e.g. unique armor takes its look from the outfit it is based on
            others += [n for n in names if n.startswith("/Game/Blueprints/") and n != path and n != par]
        for other in others:
            pi = item_info(other, depth + 1)
            if info["name"] is None and other == par:
                info["name"] = pi["name"]
                info["texts"] = info["texts"] or pi["texts"]
                info["brand"] = info["brand"] or pi.get("brand")
                info["mats"] = info["mats"] or pi["mats"]
            info["icon"] = info["icon"] or pi["icon"]
            if info["icon"] and info["name"]:
                break
    return info


def item_db(paths):
    """cache/items.json: {path: info}; only missing items are read, all again after a game update
    or a new mappings file (an item whose rarity could not be read with the old one gets another try)."""
    import usmap

    f = CACHE / "items.json"
    m = usmap.mappings()
    ver = f"{tg().game_version()}|{m.path.name if m else ''}"
    db = {}
    if f.exists():
        old = json.loads(f.read_text(encoding="utf-8"))
        if old.get("version") == ver:
            db = old["items"]
    missing = [p for p in paths if p not in db]
    for p in missing:
        db[p] = item_info(p)
    for p in missing:
        for m in db[p]["mats"]:
            if m not in db:
                db[m] = item_info(m)
    # rarity needs the usmap mappings; read once they are there (None = could not be read)
    no_rarity = [p for p in paths if "rarity" not in db[p]] if m else []
    if no_rarity:
        import props

        for p in no_rarity:
            db[p]["rarity"] = props.rarity(p)
    if missing or no_rarity or not f.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"version": ver, "items": db}, ensure_ascii=False, indent=0), encoding="utf-8")
    return db


def icon_file(game_path):
    """Icon PNG in cache/assets/icons/ (extracted once); returns its URL or None."""
    if not game_path:
        return None
    name = game_path.rsplit("/", 1)[-1]
    f = ASSETS / "icons" / f"{name}.png"
    if not f.exists():
        img = None
        for suffix in ("_128", ""):
            img = tg().texture(game_path + suffix)
            if img:
                break
        if img is None:
            return None
        f.parent.mkdir(parents=True, exist_ok=True)
        img.save(f)
    return f"icons/{f.name}"


UI_ART = [
    "GridItem_BG_Up", "GridItem_BG_Hover", "GridItem_BG_Focused", "GridItem_BG_Down",
    "GridItem_OuterFrame_Active", "GridItem_OuterFrame_Focused", "GridItem_InnerBG_Filigree",
    "GridItem_WeaponUnique", "GridItem_WeaponUncommon", "GridItem_WeaponPristine",
    "GridItem_WeaponScience", "NewItemGlow", "ItemViewerDivider", "EquippedItem_Divider_Horizontal",
    "ItemBacker", "ModItem_BG_Up", "ModItem_BG_Hover", "ModItem_InnerBG_Grid",
]
RARITY_ART = {"uncommon": "Uncommon", "unique": "Unique", "science": "Science"}


def _srgb(c):
    c = min(1.0, max(0.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def _lum(p):
    return 0.299 * p[0] + 0.587 * p[1] + 0.114 * p[2]


def export_rarity():
    """Rarity overlays (cache/assets/ui/Rarity_<rarity>.png): the game draws a tile overlay through
    a material instance (MI_GridItem_Weapon<Rarity>) with two colours, Color1 and Color2. Here the
    overlay texture is recoloured from Color1 to Color2 by its brightness; that formula is ours,
    matched to a screenshot (Unique tile 163,119,48 here, 164,119,46 in the game, 2026-11-30).
    Needs the usmap mappings to read the material; without them nothing is made."""
    from PIL import Image

    import props

    ui = ASSETS / "ui"
    for key, n in RARITY_ART.items():
        f, src = ui / f"Rarity_{key}.png", ui / f"GridItem_Weapon{n}.png"
        if f.exists() or not src.exists():
            continue
        cols = props.material_colors(f"/Game/UI/Inventory/Art/MI_GridItem_Weapon{n}")
        if "Color1" not in cols or "Color2" not in cols:
            continue
        c1 = [255 * _srgb(v) for v in cols["Color1"][:3]]
        c2 = [255 * _srgb(v) for v in cols["Color2"][:3]]
        im = Image.open(src).convert("RGBA")
        px = list(im.getdata())
        vis = [_lum(p) for p in px if p[3] > 20]
        lo, hi = min(vis), max(vis)
        out = []
        for p in px:
            t = min(1.0, max(0.0, (_lum(p) - lo) / ((hi - lo) or 1)))
            out.append(tuple(round(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)) + (p[3],))
        im.putdata(out)
        im.save(f)
    grid, src = ui / "ModGrid.png", ui / "ModItem_InnerBG_Grid.png"
    if not grid.exists() and src.exists():
        # white lines on black: brightness becomes alpha; the orange is our pick, close to the game
        im = Image.open(src).convert("RGBA")
        im.putdata([(232, 140, 40, round(_lum(p) * p[3] / 255)) for p in im.getdata()])
        im.save(grid)
FONTS = ["OBSTOW_Bold", "TwCenMT_Regular", "TwCenMT_Bold", "TwCenMT_Condensed", "TwCenMT_CondensedBold"]


def export_ui():
    """Tile art and fonts from the game into cache/assets/ui and /fonts (once)."""
    for n in UI_ART:
        f = ASSETS / "ui" / f"{n}.png"
        if not f.exists():
            img = tg().texture(f"/Game/UI/Inventory/Art/T_Inventory_{n}")
            if img:
                f.parent.mkdir(parents=True, exist_ok=True)
                img.save(f)
    idx = None
    for n in FONTS:
        if list((ASSETS / "fonts").glob(f"{n}.*")):
            continue
        idx = idx or tg().pak_index()
        key = next(k for k in idx if k.endswith(f"/{n}.ufont"))
        data = tg().pak_file(key)
        ext = "otf" if data[:4] == b"OTTO" else "ttf"
        (ASSETS / "fonts").mkdir(parents=True, exist_ok=True)
        (ASSETS / "fonts" / f"{n}.{ext}").write_bytes(data)
    export_rarity()


# --- state for the page -------------------------------------------------------------------

# Page order; RULES are checked in their own order (recipes and mods before weapons and armor,
# since their paths look like /Crafting/Recipes/Mods/Armor/...).
TABS = ["Weapons", "Ammo", "Armor", "Helmets", "Mods", "Throwables", "Gadgets", "Food & Drink",
        "Resources", "Recipes", "Junk", "Quest Items", "Collectibles", "Other"]
RULES = [
    ("Recipes", r"/Crafting/Recipes/"),
    ("Mods", r"/Item/Mods/"),
    ("Quest Items", r"/QuestItem"),
    ("Collectibles", r"/Item/Collectibles/"),
    ("Junk", r"/Item/Junk/"),
    ("Ammo", r"/WEAP/Ammo/"),
    ("Weapons", r"/WEAP/Class_"),
    ("Helmets", r"/Armor/HeadGear/|/Helmet_|/Headgear_|/HeadGear_"),
    ("Armor", r"/Armor/"),
    ("Throwables", r"/Throwables/"),
    ("Gadgets", r"/Item/Gadgets/|/Item/Inhaler/"),
    ("Food & Drink", r"/Item/Consumable/"),
    ("Resources", r"/Item/Crafting/|/Item/Resources/|Lockpick|Bypass_Kit"),
]


def tab_of(path):
    for name, pat in RULES:
        if re.search(pat, path):
            return name
    return "Other"


# Inventory objects the game does not list in any inventory tab: character customization such as
# a prosthetic limb (it showed up as "The Aviator (Wrapped)", 2026-11-30).
NOT_SHOWN = re.compile(r"/Armor/Accessories/")


def shown_mods(r):
    """Installed mods as the item card lists them. The save links an armor Materials mod to every
    weapon too (ArmorMod_Material_*), which the weapon card in the game does not list (Vatra's
    screenshots of 4 weapon cards, 2026-12-05); on armor it stays (not compared with the game)."""
    mods = r.get("mods", [])
    if tab_of(r["path"]) == "Weapons":
        mods = [m for m in mods if "/Mods/Armor/Materials/" not in m]
    return mods


def gear_stats(r, guns, perks):
    """Weapon DPS or armor rating and effects for the Weapons, Armor and Helmets tabs (stats.py);
    {} for other items, {"stats_error"} if the blueprint could not be read."""
    tab = tab_of(r["path"])
    if tab not in ("Weapons", "Armor", "Helmets"):
        return {}
    try:
        import stats

        if tab == "Weapons":
            w = stats.weapon(r["path"], r.get("mods", []), guns, perks)
            keep = ("label", "mode", "damage", "pellets", "rate", "dps", "estimate", "guns", "notes")
            return {"weapon": {k: w[k] for k in keep}}
        return {"armor": stats.armor(r["path"])}
    except Exception as e:  # a blueprint the readers do not understand: no stats, not a broken page
        return {"stats_error": f"{type(e).__name__}: {e}"}


def build_state():
    save = ts.latest_save()
    p = ts.player(ts.load(save))
    inv = ts.inventory(p) + ts.inhaler_items(p)
    try:
        guns, perks = ts.skills(p).get("Guns", 0), ts.perks(p)
    except Exception:  # skills not found in this save: DPS without the Guns skill
        guns, perks = 0, []
    try:
        slots = ts.equipped(p)  # {position in inventory(): slot name}
    except Exception:  # record not found: nothing marked as equipped
        slots = {}
    db = item_db(tuple(sorted({r["path"] for r in inv} | {m for r in inv for m in r.get("mods", [])})))
    items, bits, hidden = [], 0, []
    for pos, r in enumerate(inv):
        if r["path"].endswith("/Bit_Cartridge"):
            bits += r["count"]
            continue
        if NOT_SHOWN.search(r["path"]):
            hidden.append(r["cls"])
            continue
        info = db.get(r["path"], {})
        if not icon_file(info.get("icon")):
            # no icon: an internal object the game does not show (e.g. the weapon behind a gadget)
            hidden.append(r["cls"])
            continue
        mats = []
        for m in info.get("mats", []):
            mi = db.get(m, {})
            mats.append({"name": mi.get("name") or m.rsplit("/", 1)[-1], "icon": icon_file(mi.get("icon"))})
        items.append(
            {
                "id": r["id"],
                "name": info.get("name") or r["cls"].removesuffix("_C"),
                "brand": info.get("brand"),
                "texts": info.get("texts", []),
                "icon": icon_file(info.get("icon")),
                "count": r["count"],
                # gear marked as junk is in the game's Junk tab only
                "tab": "Junk" if r["junk"] else tab_of(r["path"]),
                "junk": r["junk"],
                # slot it is equipped in ("Weapon 1", "Armor", ...), None if not equipped
                "equipped": slots.get(pos),
                # tile colour = Item.ItemRarity (props.py); matched the game on every coloured
                # tile of the 2026-11-30 screenshots. Mod items have their own orange tile instead.
                "rarity": info.get("rarity"),
                "mod": "/Item/Mods/" in r["path"],
                "mats": mats if r["junk"] else [],
                # installed mods: name and the game's own effect text (first text of the mod item)
                "mods": [
                    {
                        "name": db.get(m, {}).get("name") or m.rsplit("/", 1)[-1],
                        "text": (db.get(m, {}).get("texts") or [None])[0],
                        "icon": icon_file(db.get(m, {}).get("icon")),
                    }
                    for m in shown_mods(r)
                ],
                **gear_stats(r, guns, perks),
            }
        )
    st = save.stat()
    return {
        "save": save.parent.name,
        "saved": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
        "mtime": st.st_mtime,
        "bits": bits,
        "bits_icon": icon_file(db.get("/Game/Blueprints/Item/Currency/Bit_Cartridge", {}).get("icon")),
        "hidden": len(hidden),
        "guns": guns,
        "tabs": TABS,
        "items": items,
    }


_cache = {"key": None, "state": None, "error": None}
_lock = threading.Lock()


def current_state():
    with _lock:
        save = ts.latest_save()
        key = (str(save), save.stat().st_mtime)
        if key != _cache["key"]:
            try:
                _cache["state"] = build_state()
                _cache["error"] = None
                _cache["key"] = key
            except Exception as e:  # the save may be mid-write; the next request tries again
                _cache["error"] = f"{type(e).__name__}: {e}"
        return _cache["state"], _cache["error"]


# Read-aloud reader: a separate process (its own repo) with a local HTTP control interface. The
# Read aloud view goes through this server: GET /state {state: playing|paused|idle, text, time,
# shot}, POST /play (resume, or read the last text again), POST /pause.
# POST /volume takes {"volume": 0-100}; /state carries "volume" too (readers without it show no slider).
# --reader=URL points the app at another reader (tests).
READER = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--reader=")), "http://127.0.0.1:8773")


def reader_call(method, path, data=None):
    """(status, body) from the reader, or (None, None) when it isn't running."""
    import urllib.error
    import urllib.request

    body = data if data is not None else (b"" if method == "POST" else None)
    req = urllib.request.Request(READER + path, method=method, data=body,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except OSError:
        return None, None


# Optional: the app starts and stops the reader too. reader-start.txt (git-ignored, next to app.py)
# holds one command line: the reader's launcher and its arguments (a leading ~ is the home folder;
# "#" lines are comments). It runs when the watcher finds the game, and with --open, if the reader
# doesn't answer; without any window (CREATE_NO_WINDOW: no console, no Windows Terminal), so the
# reader has to log its errors itself. When the game exits (and when --open closes with the game not
# running) the app sends the reader POST /quit; a reader with its own window answers 409 and keeps
# running (Vatra, 2026-12-04). Never with --reader=URL (tests).
READER_START = ROOT / "reader-start.txt"


def reader_command():
    if any(a.startswith("--reader=") for a in sys.argv) or not READER_START.exists():
        return ""
    lines = (s.strip() for s in READER_START.read_text(encoding="utf-8-sig").splitlines())
    return next((s for s in lines if s and not s.startswith("#")), "")


def start_reader(note=print):
    cmd = reader_command()
    if not cmd:
        return
    if reader_call("GET", "/state")[0] is not None:
        note("reader already running")
        return
    import subprocess

    exe, _, args = cmd[1:].partition('"') if cmd.startswith('"') else cmd.partition(" ")
    try:
        subprocess.Popen(["cmd.exe", "/c", str(Path(exe).expanduser()), *args.split()], cwd=str(ROOT),
                         creationflags=subprocess.CREATE_NO_WINDOW)
        note(f"reader started: {cmd}")
    except OSError as e:
        note(f"reader not started ({cmd}): {type(e).__name__}: {e}")


def stop_reader(note=print):
    if not reader_command():
        return
    code, _body = reader_call("POST", "/quit")
    if code == 200:
        note("reader stopped")
    elif code is not None:
        note(f"reader left running (POST /quit: {code})")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(ASSETS), **k)

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", PAGE.read_bytes())
        elif self.path.startswith("/state"):
            state, err = current_state()
            body = json.dumps({"state": state, "error": err}, ensure_ascii=False).encode("utf-8")
            self._send(200, "application/json; charset=utf-8", body)
        elif self.path.startswith("/locked"):
            import worldmap

            body = json.dumps(worldmap.annotate(locked.state()), ensure_ascii=False).encode("utf-8")
            self._send(200, "application/json; charset=utf-8", body)
        elif self.path.startswith("/reader/state"):
            code, body = reader_call("GET", "/state")
            if code == 200:
                st = json.loads(body) | {"running": True}
            else:
                st = {"running": False}
            self._send(200, "application/json; charset=utf-8", json.dumps(st, ensure_ascii=False).encode("utf-8"))
        elif self.path.startswith("/shot/"):
            name, _, query = self.path[len("/shot/") :].partition("?")
            f = locked.shot_file(name, thumb="thumb=1" in query)
            if f:
                self._send(200, "image/png" if f.suffix == ".png" else "image/jpeg", f.read_bytes())
            else:
                self._send(404, "text/plain", b"not found")
        else:
            super().do_GET()

    def do_POST(self):
        # the custom header keeps other web pages from posting here (it would need a CORS preflight)
        actions = {"/locked/remove": locked.remove, "/locked/latest-save": locked.use_latest_save}
        if self.path in actions and self.headers.get("X-TOW2") == "1":
            name = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")
            ok = actions[self.path](name)
            self._send(200 if ok else 404, "application/json", b"{}")
        elif self.path in ("/markers/add", "/markers/edit", "/markers/remove") and self.headers.get("X-TOW2") == "1":
            import markers
            import worldmap

            try:
                b = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if self.path == "/markers/add":
                    xy = worldmap.click_to_world(str(b["code"]), float(b["u"]), float(b["v"]),
                                                 str(b["floor"]) if b.get("floor") else None)
                    ok = xy is not None and bool(markers.add(b["code"], *xy, b["kind"], b.get("text")))
                elif self.path == "/markers/edit":
                    ok = markers.edit(str(b["id"]), b["kind"], b.get("text"))
                else:
                    ok = markers.remove(str(b["id"]))
            except (ValueError, KeyError, TypeError):
                self._send(400, "application/json", b"{}")
                return
            self._send(200 if ok else 404, "application/json", b"{}")
        elif self.path in ("/reader/play", "/reader/pause") and self.headers.get("X-TOW2") == "1":
            code, _body = reader_call("POST", self.path[len("/reader") :])
            self._send(code or 503, "application/json", b"{}")
        elif self.path == "/reader/volume" and self.headers.get("X-TOW2") == "1":
            try:
                v = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))["volume"]
                data = json.dumps({"volume": max(0, min(100, round(float(v))))}).encode()
            except (ValueError, KeyError, TypeError):
                self._send(400, "application/json", b"{}")
                return
            code, _body = reader_call("POST", "/volume", data)
            self._send(code or 503, "application/json", b"{}")
        else:
            self._send(404, "text/plain", b"not found")

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# --- window and game watcher ----------------------------------------------------------------

GAME_EXES = {"theouterworlds2-win64-shipping.exe", "theouterworlds2.exe"}
WINDOW_GEO = CACHE / "window.json"


def running_exes():
    """Lowercase names of running processes, read in this process through the Windows API
    (Toolhelp snapshot). Not tasklist: a new tasklist.exe every 5 s gets caught by Windows shutdown,
    which no longer lets new processes start, and shows a "tasklist.exe - Application Error
    (0xc0000142)" dialog (2026-12-03)."""
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k32 = ctypes.WinDLL("kernel32")
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snap is None or snap == wintypes.HANDLE(-1).value:
        raise OSError("CreateToolhelp32Snapshot failed")
    names = set()
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            names.add(entry.szExeFile.lower())
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return names


def app_icon():
    """Window icon (.ico) made from the game's Bit Cartridge item icon."""
    ico = CACHE / "app.ico"
    src = ASSETS / "icons" / "Bit_Cartridge.png"
    if not ico.exists() and src.exists():
        from PIL import Image

        Image.open(src).save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128)])
    return str(ico) if ico.exists() else None


def _portrait_workarea():
    """Work area of the first monitor that is taller than wide: {x, y, width, height} or None."""
    import ctypes
    from ctypes import wintypes

    found = []

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    def cb(hmon, _hdc, _rect, _data):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        r = mi.rcWork
        if r.bottom - r.top > r.right - r.left:
            found.append({"x": r.left, "y": r.top, "width": r.right - r.left, "height": r.bottom - r.top})
        return True

    proc = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    ctypes.windll.user32.SetProcessDPIAware()
    ctypes.windll.user32.EnumDisplayMonitors(None, None, proc(cb), 0)
    return found[0] if found else None


def window_main(keep=False, selftest=False):
    """Own window (pywebview on the Windows WebView2 runtime). Remembers position and size
    (cache/window.json); first time it opens on a portrait monitor if there is one. Filters persist
    (storage in cache/webview). Closes itself a minute after the game exits, unless keep=True."""
    import ctypes

    import webview

    # own taskbar button; the ID keeps the old name so a pinned button still matches
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TOW2Inventory")
    geo = {"width": 1080, "height": 1850, "x": None, "y": None}
    geo.update(_portrait_workarea() or {})
    if WINDOW_GEO.exists():
        geo.update(json.loads(WINDOW_GEO.read_text(encoding="utf-8")))
    win = webview.create_window(
        "QUACK - Questionably Useful Auxiliary Companion Kit", f"http://127.0.0.1:{PORT}/",
        width=geo["width"], height=geo["height"],
        x=geo["x"], y=geo["y"], background_color="#070c16", min_size=(400, 400),
    )

    # pywebview reports the outer frame (borders included) but creates the window from these
    # numbers; the difference is measured once it is shown, so a saved size doesn't grow each time
    frame = {}

    def on_shown():
        time.sleep(0.5)
        frame.update(dx=win.x - (geo["x"] or win.x), dy=win.y - (geo["y"] or win.y),
                     dw=win.width - geo["width"], dh=win.height - geo["height"])

    win.events.shown += on_shown

    def save_geo():
        try:
            if win.width and win.height and win.width > 200 and frame:
                g = {"x": win.x - frame["dx"], "y": win.y - frame["dy"],
                     "width": win.width - frame["dw"], "height": win.height - frame["dh"]}
                WINDOW_GEO.parent.mkdir(parents=True, exist_ok=True)
                WINDOW_GEO.write_text(json.dumps(g), encoding="utf-8")
        except Exception:
            pass

    win.events.closing += save_geo

    def guard():
        if selftest:
            win.events.loaded.wait(20)
            n = 0
            for _ in range(20):
                n = win.evaluate_js("document.querySelectorAll('.item').length") or 0
                if n:
                    break
                time.sleep(0.5)
            print("window:", win.title, "| tiles on the page:", n)
            win.destroy()
            return
        last = time.time()
        while True:
            time.sleep(5)
            try:
                seen = bool(running_exes() & GAME_EXES)
            except OSError:
                seen = True  # can't tell: keep the window
            if seen:
                last = time.time()
            elif not keep and time.time() - last > 60:
                save_geo()
                win.destroy()
                return

    webview.start(guard, private_mode=False, storage_path=str(CACHE / "webview"), icon=app_icon())


def open_window():
    """Starts the window as its own process (pythonw); without pywebview, the default browser."""
    import subprocess

    try:
        import webview  # noqa: F401

        pyw = Path(sys.executable).with_name("pythonw.exe")
        exe = str(pyw if pyw.exists() else sys.executable)
        subprocess.Popen([exe, str(Path(__file__).resolve()), "--window"], cwd=str(ROOT))
    except ImportError:
        import webbrowser

        webbrowser.open(f"http://127.0.0.1:{PORT}/")


def watch(exes=GAME_EXES, window=True):
    """Waits for the game: when it starts, starts the server and opens the window; a minute after
    the game exits, stops the server. Started by start.bat."""
    log = CACHE / "watch.log"
    CACHE.mkdir(parents=True, exist_ok=True)

    def note(msg):
        with open(log, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")

    srv, last_seen = None, 0.0
    note("watch start")
    locked.start(note)
    backup.start(note)
    while True:
        try:
            if running_exes() & exes:
                last_seen = time.time()
                if srv is None:
                    export_ui()
                    try:
                        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
                    except OSError:
                        note("port in use - already running (--open)")
                        srv = False
                    if srv:
                        threading.Thread(target=srv.serve_forever, daemon=True).start()
                        note("game started, server up")
                    if window and srv:
                        open_window()
                    start_reader(note)
            elif srv is not None and time.time() - last_seen > 60:
                if srv:
                    srv.shutdown()
                    srv.server_close()
                note("game exited, server down")
                srv = None
                stop_reader(note)
        except Exception as e:
            note(f"error: {type(e).__name__}: {e}")
        time.sleep(5)


def main():
    if "--open" in sys.argv:
        export_ui()
        locked.start()
        backup.start()
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        start_reader()
        window_main(keep=True)
        srv.shutdown()
        if not running_exes() & GAME_EXES:  # with the game running, the watcher stops it on exit
            stop_reader()
        return
    if "--window" in sys.argv:
        window_main(keep="--keep" in sys.argv, selftest="--selftest" in sys.argv)
        return
    if "--watch" in sys.argv:
        exe = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--exe=")), None)
        watch({exe.lower()} if exe else GAME_EXES, window="--no-window" not in sys.argv)
        return
    export_ui()
    state, err = current_state()
    if err:
        raise SystemExit(err)
    print(f"save {state['save']} ({state['saved']}): {len(state['items'])} stacks, {state['bits']} bits, "
          f"{state['hidden']} hidden (no icon)")
    if "--serve" in sys.argv:
        locked.start()
        port = next((int(a.split("=", 1)[1]) for a in sys.argv if a.startswith("--port=")), PORT)
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        print(f"http://127.0.0.1:{port}/  (Ctrl+C to stop)")
        srv.serve_forever()


if __name__ == "__main__":
    main()
