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
- Gear with a mod gets a coloured tile. The game colours tiles by item rarity (green, orange),
  which the app does not read yet. Items that are new or whose count changed glow briefly.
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
- `app.py` joins the two, serves `index.html` and runs the window (pywebview) and the game watcher.

## Notes

No files from the game are part of this repository; everything shown is read from your own
install at run time.

This is an unofficial fan project. It is not made, endorsed or supported by Obsidian
Entertainment or Xbox Game Studios.
