# The Outer Worlds 2: Inventory Companion

A small Windows app that shows your The Outer Worlds 2 inventory in its own window, for a second
monitor. It reads your newest save and refreshes a few seconds after the game saves (autosave or
quicksave). Tiles, item icons and fonts are taken from your own game install, so it looks like the
game's inventory.

- Items grouped by the game's categories (weapons, ammo, armor, helmets, mods, throwables,
  gadgets, food and drink, resources, recipes, junk, quest items, collectibles), with counts.
- Bits in the header.
- Click an item for its description, maker and, for junk, what it breaks down into.
- Gear marked as junk is listed under junk, like in the game; the primer in the inhaler is listed
  with the gadgets.
- Tiles are coloured by item rarity like in the game (uncommon green, unique orange, science
  blue; mods on their orange grid tile). This needs the mappings file, see below. Items that are
  new or whose count changed glow briefly.
- Category filters and search; the window remembers its position and size.

It only reads files. Saves and the game install are never changed, and nothing is injected into
the game.

## Requirements

- Windows 10 or 11 with the WebView2 runtime (built into Windows 11).
- The Outer Worlds 2 on Steam. Tested on game version 1.2.0.1.
- Python 3.11 or newer, with `kraken-decompressor`, `pillow` and `pywebview`
  (`python -m pip install --user -r requirements.txt`; `start.bat` does this when they are missing).

## Use

- `start.bat` waits in the background for the game. When the game starts, it opens the window;
  a minute after the game exits, it closes the window and the server.
- `pythonw app.py --open` opens the window right away, also without the game running.
- `python app.py --serve` serves the page at http://127.0.0.1:8771/ for any browser.
- To start the watcher with Windows, put a shortcut in the Startup folder (`Win+R`,
  `shell:startup`) that runs `pythonw.exe app.py --watch` with this folder as "Start in".

The first start extracts icons, tile art and fonts into `cache/` (git-ignored), and again after a
game update.

### Rarity colours: mappings file

Item rarity is a blueprint value stored without names. To read it, the app needs the game's
mappings (a `.usmap` file with the layout of the game's classes). Download "Up-To-Date Unreal
Mappings" from Nexus Mods (The Outer Worlds 2, mod 103), the file for your game version, with
"Manual download", and put the `.usmap` from the zip into `cache/mappings/`. Without it the app
works the same, with plain tiles. After a game update, get the matching mappings again.

## Not included

Prices, the amounts of breakdown materials and weapon stats are not shown: in the game files they
are binary blueprint properties, not text.

## How it works

- `save.py` parses the save: the zlib container, the inventory entries in `Player.dat` and how an
  entry maps to its item class. The format notes are in its docstring. The container and
  `Player.dat` basics are also documented in
  [swallace17/tow2-save-bridge](https://github.com/swallace17/tow2-save-bridge).
- `game.py` and `iostore.py` read the game install (Unreal Engine 5 IoStore and pak): item names
  and descriptions from the game text, icons from the item blueprints, textures and fonts.
- `usmap.py` reads the mappings; `props.py` reads blueprint values with them (unversioned
  properties, following each item's parent blueprints up to its native class).
- `app.py` joins the two, serves `index.html` and runs the window (pywebview) and the game watcher.

## Notes

No files from the game are part of this repository; everything shown is read from your own
install at run time.

This is an unofficial fan project. It is not made, endorsed or supported by Obsidian
Entertainment or Xbox Game Studios.
