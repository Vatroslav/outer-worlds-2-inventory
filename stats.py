"""Weapon and armor stats for the Inventory, read from the game's blueprints (props.py) and the
player's skills in the save.

What the numbers are (patch 2.1.0, read from the game files 2026-12-05):
- Weapon kind: WeaponCategory on the weapon blueprint (WeaponCategory.Ranged.Pistol, ...).
- Damage and fire timing: the weapon's PrimaryMode subobject (class FireMode).
  DamageDescription.BaseDamage per projectile, ShotsPerShot projectiles per shot (shotguns), ShotTime
  seconds between shots, FireMode (EFireMode). A derived blueprint overrides the subobject of the
  same name, so a value comes from the nearest layer that has it: the item, its parents, then the
  FireMode blueprint class (FireMode_LongGun_C, ...). A zero-masked value is an explicit 0; a value
  set nowhere is the native default, which is not in the game files (taken as 1 projectile per shot).
- Mods and the weapon itself: WeaponStatModifiers [{RpgStat, Value, ModifierType, Group}].
  Counted here: DamageRanged_Stat and GunShotsPerShot_Stat multipliers, multiplied together. For a
  mod the list of its root blueprint counts (the generic mod, not the per-weapon variant): the Force
  Charger variant for the machine pistol sets x0.9 but the card matches its parent's x0.8 (one
  weapon checked). The weapon's own list: the nearest blueprint that sets it. A mod's
  OverrideFireMode changes the fire mode.
- Guns skill: Guns_Skill.SkillStatMods, DamageRanged_Stat multiplier on a linear curve 0 -> 1.0,
  20 -> 3.0 and constant beyond, i.e. +10 % per level up to 20. The level is the points in the save
  (save.skills): skill bonuses from gear are not in the save and not counted.
- Sharpshooter (perk): Spell_Perk_Sharpshooter gives marksman, sniper and assault rifles
  DamageRanged_Stat x1.3 at 20 m (2000 units) or more and x0.85 closer, each with the filter "not
  preview damage", so the item card in the game leaves it out; shown as a note, not in the DPS.
- Armor rating: the armor's ArmorType (light/medium/heavy data asset) maps the armor Tier to a
  value, DamageThresholdForTier (heavy: 9, 13, 18, 22, 27, 32, 37 for tiers One to Seven).
- Effects of armor types and helmets: StatModifierStatusEffect subobjects of their spell
  blueprints (ArmorType.Spell, Item.ItemEquippedSpell), merged with the parent spell by name.

DPS = BaseDamage x projectiles per shot x Guns x mod multipliers / seconds per shot, seconds per
shot = ShotTime + ReChamberTime (when bRequiresReChamberOnFire: bolt and pump action). Checked
against the item cards in the game (Show Base Item Stats off, save of 2026-12-05 18:30): sniper
rifle 55, marksman rifle 47, machine pistol with Force Charger and Double Barrel 330, all exact.
Not matched: shotguns. Cards of 2026-12-05 21:04 (Guns 5): Trench Shotgun (pump, 22 x 8 pellets,
ShotTime 0.3 + ReChamberTime 0.5) 252 where this formula gives 330, Triple Barrel Shotgun (15 x 8,
ShotTime 0.4, LastShotShotTime 0.533, PostBurstDelay 0.2) 248 where it gives 450; no combination of
the fire mode values, ammo, falloff curve, perks or gear found fits both. The game computes the card
DPS in native code (EItemStat::DPS), so shotguns get no DPS and no comparison. Burst timing is an
estimate (no burst weapon checked): shown as approximate and not compared either. The card's own
"Damage" line is not this damage x Guns (it shows about x2 of BaseDamage for most weapons), so the
page shows no damage per shot.
"""

import re

import props
import usmap

FIRE_MODES = {1: "Automatic", 2: "Burst", 3: "Charge", 4: "Semi-automatic", 5: "Burst charge"}
TIERS = ["One", "Two", "Three", "Four", "Five", "Six", "Seven"]
MODIFIER = {0: "pre-add", 1: "multiplier", 2: "post-add"}
SHARPSHOOTER = {"MarksmanRifle", "SniperRifle", "AssaultRifle"}
GUNS_PER_LEVEL, GUNS_MAX_LEVEL = 0.1, 20


def _num(v):
    return 0 if v is None else v


def _merge(layers):
    """Values of the nearest layer first; dicts (structs) merged field by field."""
    out = {}
    for vals in reversed(layers):
        for k, v in vals.items():
            if isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = _merge([v, out[k]])
            else:
                out[k] = v
    return out


def _parse(z, i, cls):
    """Properties of export i read with a native class schema; None unless it reads to the end."""
    data = z.export_data(z.exports[i])
    sch = usmap.mappings().schema(cls)
    r = props.Reader(data, z.names)
    vals = r.properties(sch)
    if r.q != len(data) - 4:
        return None
    return {sch[k][0]: v for k, v in vals.items()}


def _stat(z, ref):
    """'DamageRanged_Stat' for an RpgStat reference."""
    if not isinstance(ref, tuple):
        return None
    return props.resolve(z, ref[1])[1]


def stat_label(name):
    """'ToxicityDepletionRate_Stat' -> 'Toxicity Depletion Rate'."""
    base = (name or "?").removesuffix("_Stat")
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base)


def _modifiers(cdos, key):
    """[(stat, type, value)] of the nearest CDO that sets the list `key`."""
    for pkg, vals in cdos:
        if key in vals:
            z = props.package(pkg)
            return [(_stat(z, e.get("RpgStat")), _num(e.get("ModifierType")), _num(e.get("Value"))) for e in vals[key] or []]
    return []


def _subobject(cdos, prop):
    """Layers (nearest first) of the subobject a CDO property points to, plus its class defaults."""
    name = None
    for pkg, vals in cdos:
        v = vals.get(prop)
        if isinstance(v, tuple) and v[1] > 0:
            name = props.package(pkg).exports[v[1] - 1]["name"]
            break
    if name is None:
        return []
    layers, last = [], None
    for pkg, _vals in cdos:
        z = props.package(pkg)
        for i, e in enumerate(z.exports):
            if e["name"] == name:
                layers.append(_parse(z, i, "FireMode") or {})
                last = (z, i)
    if last:
        c = last[0].export_entry(last[1])["class_index"]
        if c >> 62 == 2:
            cls_pkg = last[0].imported_packages()[(c >> 32) & 0x3FFFFFFF]
            ccdos, _nat = props.chain(cls_pkg)
            layers += [v for _p, v in ccdos]
    return layers


def _category(cdos):
    for _pkg, vals in cdos:
        tag = (vals.get("WeaponCategory") or {}).get("TagName")
        if tag:
            return tag.rsplit(".", 1)[-1]
    return None


def weapon_base(path, mods):
    """Stats of a weapon with its installed mods, before skills: {kind, label, mode, damage,
    pellets, rate, dps_base, notes}. Cached per (path, mods)."""
    key = (path, tuple(mods))
    if key in _weapon_cache:
        return _weapon_cache[key]
    cdos, _nat = props.chain(path)
    kind = _category(cdos)
    fm = _merge(_subobject(cdos, "PrimaryMode"))
    dd = fm.get("DamageDescription") or {}
    damage = _num(dd.get("BaseDamage"))
    pellets = fm.get("ShotsPerShot")
    pellets = 1 if "ShotsPerShot" not in fm else _num(pellets)
    mode = _num(fm.get("FireMode"))
    mods_out, dmg_mult, pellet_mult = [], 1.0, 1.0
    effects = _modifiers(cdos, "WeaponStatModifiers")
    for mp in mods:
        try:
            mcdos, _mnat = props.chain(mp)
        except Exception:
            continue
        effects += _modifiers(list(reversed(mcdos)), "WeaponStatModifiers")  # root mod first
        for _p, v in mcdos:
            if v.get("OverrideFireMode"):
                mode = v["OverrideFireMode"]
                break
    for stat, mtype, value in effects:
        if stat == "DamageRanged_Stat" and mtype == 1:
            dmg_mult *= value
        elif stat == "GunShotsPerShot_Stat" and mtype == 1:
            pellet_mult *= value
    shot = _num(fm.get("ShotTime"))
    if fm.get("bRequiresReChamberOnFire"):
        shot += _num(fm.get("ReChamberTime"))
    notes, rate, estimate = [], None, False
    if mode in (1, 4) and shot > 0:
        rate = 1 / shot
    elif mode == 2 and shot > 0:
        burst = _num(fm.get("BurstDuration"))
        n = fm.get("ShotsPerBurst") or round(burst / shot) + 1
        cycle = burst + _num(fm.get("PostBurstDelay"))
        rate = n / cycle if cycle > 0 else None
        estimate = True
        notes.append("Burst: shots per second is an estimate, so this DPS is approximate and not compared")
    elif mode in (3, 5):
        notes.append("Charge weapon: no DPS (depends on how long you charge)")
    pellets_total = pellets * pellet_mult
    dmg = damage * dmg_mult
    dps = dmg * pellets_total * rate if rate else None
    if kind == "Shotgun":  # the mismatch may be in the timing too, so no shots per second either
        dps, rate = None, None
        notes.append("Shotguns: no DPS. QUACK's formula does not match the game cards (Trench Shotgun 330 here, 252 in the game; Triple Barrel Shotgun 450 here, 248 in the game), so shotguns are not compared")
    out = {
        "kind": kind,
        "label": stat_label(kind) if kind else "Other",
        "mode": FIRE_MODES.get(mode, "?"),
        "damage": dmg,
        "pellets": pellets_total,
        "rate": rate,
        "dps_base": dps,
        "estimate": estimate,
        "notes": notes,
        "sharpshooter": kind in SHARPSHOOTER,
    }
    _weapon_cache[key] = out
    return out


_weapon_cache = {}


def guns_multiplier(level):
    return 1 + GUNS_PER_LEVEL * min(level, GUNS_MAX_LEVEL)


def weapon(path, mods, guns, perks=()):
    """weapon_base + DPS and damage with the Guns skill; Sharpshooter as a note."""
    b = dict(weapon_base(path, mods))
    g = guns_multiplier(guns)
    b["dps"] = b["dps_base"] * g if b["dps_base"] else None
    b["damage"] = b["damage"] * g
    b["guns"] = guns
    b["notes"] = list(b["notes"])
    if "Sharpshooter" in perks and b["sharpshooter"]:
        b["notes"].append("Sharpshooter: +30% damage at 20 m or more, -15% closer (not on the game card)")
    return b


# --- armor ---------------------------------------------------------------------------------


def spell_effects(path, depth=0):
    """{subobject name: {stat, type, value}} of a spell blueprint's stat modifiers, merged with
    its parent spells (the nearer one wins field by field)."""
    z = props.package(path)
    if z is None or depth > 6:
        return {}
    own, parent = {}, {}
    for i, e in enumerate(z.exports):
        ent = z.export_entry(i)
        c = ent["class_index"]
        if c >> 62 == 1 and (props.script().get(c) or "").endswith(".StatModifierStatusEffect"):
            vals = _parse(z, i, "StatModifierStatusEffect")
            if vals is None:
                continue
            sm = vals.get("StatModifier") or {}
            d = {}
            if "RpgStat" in sm:
                d["stat"] = _stat(z, sm["RpgStat"])
            if "ModifierType" in sm:
                d["type"] = _num(sm["ModifierType"])
            if "Value" in sm:
                d["value"] = _num(sm["Value"])
            if vals.get("AttackFilterConditionals") or vals.get("Conditionals"):
                d["conditional"] = True
            own[e["name"]] = d
        elif e["name"].startswith("Default__") and ent["template"] >> 62 == 2:
            t = ent["template"]
            parent = spell_effects(z.imported_packages()[(t >> 32) & 0x3FFFFFFF], depth + 1)
    out = {k: dict(v) for k, v in parent.items()}
    for k, v in own.items():
        out[k] = {**out.get(k, {}), **v}
    return out


def effect_text(e):
    v, t = e.get("value", 0), e.get("type", 0)
    amount = f"x{v:g}" if t == 1 else f"{v:+g}"
    return f"{stat_label(e.get('stat'))} {amount}" + (" (conditional)" if e.get("conditional") else "")


def _spell_texts(z, ref):
    pkg, _name = props.resolve(z, ref[1]) if isinstance(ref, tuple) else (None, None)
    if not pkg or pkg == "/Script":
        return []
    return [effect_text(e) for e in spell_effects(pkg).values() if e.get("stat")]


def armor(path):
    """{kind (Light/Medium/Heavy), tier, rating, effects} of body armor or a helmet; helmets have
    no ArmorType and so no rating. Cached per path."""
    if path not in _armor_cache:
        _armor_cache[path] = _armor(path)
    return _armor_cache[path]


_armor_cache = {}


def _armor(path):
    cdos, _nat = props.chain(path)
    out = {"kind": None, "tier": None, "rating": None, "effects": []}
    tier = next((_num(v["Tier"]) for _p, v in cdos if "Tier" in v), None)
    out["tier"] = tier + 1 if tier is not None else None
    for pkg, vals in cdos:
        ref = vals.get("ArmorType")
        if not isinstance(ref, tuple):
            continue
        tpath, _n = props.resolve(props.package(pkg), ref[1])
        tz = props.package(tpath) if tpath else None
        if tz is None:
            break
        ti = next((i for i, e in enumerate(tz.exports) if e["name"] == tpath.rsplit("/", 1)[-1]), 0)
        t = _parse(tz, ti, "ArmorType") or {}
        out["kind"] = ((t.get("ArmorTypeTag") or {}).get("TagName") or "").rsplit(".", 1)[-1] or None
        table = dict(t.get("DamageThresholdForTier") or [])
        if tier is not None and tier < len(TIERS):
            out["rating"] = table.get(f"EItemTier::{TIERS[tier]}")
        if t.get("Spell"):
            out["effects"] += _spell_texts(tz, t["Spell"])
        break
    for pkg, vals in cdos:
        if isinstance(vals.get("ItemEquippedSpell"), tuple):
            out["effects"] += _spell_texts(props.package(pkg), vals["ItemEquippedSpell"])
            break
    return out
