# QUACK: Questionably Useful Auxiliary Companion Kit

*For The Outer Worlds 2. Results may vary. Results may not occur.*

A small Windows app for a second monitor, next to The Outer Worlds 2: your inventory, the locks
and checks you can't pass yet, the quest items and collectibles still lying on explored ground,
and a read-aloud button. It reads your newest save and refreshes a few seconds after the game
saves (autosave or quicksave). Tiles, item icons and fonts are taken from your own game install,
so it looks like the game.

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
- Views in this order: **Map**, **Locked**, **Inventory**, **Read**, **Level up**.
- **Map** view: the region map (and the Local map of a cave, town or building you're in) with where
  you last saved, your own notes, the Locked spots and the quest items and collectibles still lying
  around (see below).
- **Locked** view: locks and checks you can't pass yet, picked up from your Steam screenshots (see
  below).
- **Read** view: play and pause for a separate read-aloud program (see below).
- **Level up** view: the order for your next skill points, from your level and skills in the newest
  save (a skill can't go above your level): the planned skills up to their goal, then the fewest
  points that open the most checks in Locked, then the skills that wait. Below it the perks: the
  ones you bought (from the save), when the next perk point comes, and the order to buy the next
  ones with what each still needs. The advice is in the `PLAN`, `LATER` and `PERKS` lists in
  `index.html`.
- **Save backups**: every save the game writes is copied into `save-backups/` (see below).

It only reads files. Saves and the game install are never changed, and nothing is injected into
the game.

## Requirements

- Windows 10 or 11 with the WebView2 runtime (built into Windows 11).
- The Outer Worlds 2 on Steam. Tested on game version 1.2.0.1.
- Python 3.11 or newer, with `kraken-decompressor`, `pillow`, `pywebview` and `winocr`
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

### Map: your notes, Locked spots and items

The game's own map image, shown only where the fog of war in your newest save is lifted, so it
shows nothing you haven't explored. The region you're in is always open; other regions (the ship,
places you've left) open with a click on their heading. Needs the mappings file (see below).

- **Local**: when your newest save is in a cave, town or building that has its own map (the
  game's Local tab), that map comes first, with its own explored part, and the region map waits
  collapsed below it. Items and Locked spots inside it are on it too; notes show on both maps.

- **You**: a blue dot where you stood in your newest save; it moves with every save.
- **Your notes**: the game's map only takes one waypoint without text, so notes live here. Click
  the map, pick Danger, Come back or Note, type a few words (optional) and press Enter. Click your
  own dot to put a note where you stand. Click a note to change or remove it (Remove asks twice).
  Notes are kept in `cache/markers.json` (git-ignored) in world coordinates, so they stay on their
  spot as the explored part of the map grows; a removed note is only flagged, not deleted.
- **Locked spots**: numbered like in the Locked view (green: open now); click one to jump to its
  entry there. "show on map" (or the small map) on a Locked entry jumps back here.
- **Quest items and collectibles** still lying in the region you're in
  (orange: quest item, blue: collectible, dashed: in a container), only on explored ground and
  without names. They come from the game's level data; the ones you've taken are left out using
  your newest save, so the map updates with every save. Hover a marker for a hint where it is
  (on a roof, indoors, on a table or shelf, in a chest, on a body ... read from what lies around
  it in the level), how far away and in which direction (N is up on the map), and how far above
  or below it is, from where you last saved.
  Not included: items from random loot and items a character carries. Details in `worlditems.py`.

### Locked: checks to come back to

When you find a lock or a check you can't pass yet, press F12 (Steam screenshot) while the prompt is
on screen. The app reads every new Steam screenshot of the game with the Windows text recognition
(OCR); when a requirement is shown in red ("Lockpick 3", "Medical 4", "Trait: ..."), the screenshot
lands in the Locked view, grouped by skill and sorted by level. Other screenshots are ignored, so
F12 stays your normal screenshot key. Trait requirements are left out of the view (traits can't be
taken later in the game); they stay in `cache/locked.json`.

- Each entry shows the screenshot (click to enlarge), a small map around the spot, the other ways
  through that check, the map code and the time. "Remove" (click twice) hides an entry for good.
  The small map and "show on map" open the Map view with that entry's spot highlighted.
- The spot comes from a save: the first quicksave (F5) or manual save made within 45 seconds after
  F12, picked up as soon as the game has written it; otherwise the save closest in time.
  Autosaves sometimes lack the map, so quicksave. "Use latest save" on an entry takes your newest
  save instead: quicksave at the spot, then click it.
- Needs the Windows OCR language pack for English (en-US) and the `winocr` package; the app
  installs the package itself when it is missing.
- Not checked yet: dialogue checks. The app doesn't read skills from the save yet, so it can't
  tell you when a check opens up.

### Read aloud

The Read view is a play / pause button and the text for a separate read-aloud program (not part
of this repository). The app talks to it through a small local interface on 127.0.0.1:8773:
`GET /state` returns `{"state": "playing" | "paused" | "idle", "text", "time", "shot"}`,
`POST /play` resumes or reads the last text again, `POST /pause` pauses, and `POST /volume` with
`{"volume": 0-100}` sets the volume (shown as a slider when `/state` carries `"volume"`). Without
that program the view says it isn't running. `--reader=URL` points the app at another address.

To start the reader along with the app, put its command line in `reader-start.txt` next to
`app.py` (git-ignored), e.g. `~\tools\reader.bat`; a leading `~` is your home folder. When the
watcher finds the game (or with `--open`) and the reader doesn't answer, the app runs that command
without any window (no console, no Windows Terminal), so the reader should log its own errors. When
the game exits (or `--open` closes with the game not running), the app sends the reader
`POST /quit`; a reader that has its own window can answer 409 and keep running.

### Save backups

The game deletes saves without the Recycle Bin, overwrites its three autosave and three quicksave
slots in turn, and Steam Cloud follows the local folder when the game exits. So the watcher (and
`--open`) copies every new version of every save into `save-backups/` (git-ignored), one folder per
copy named `<date> <time> <slot>` after the time the game wrote it. A save is copied once it has
been unchanged for 5 seconds; nothing in `save-backups/` is overwritten or removed, so the folder
keeps growing (about 0.7 MB per copy). `python backup.py` makes the copies once and prints the
total.

To put a save back, close the game and copy the files of a backup folder into a slot folder of the
same name in `%USERPROFILE%\Saved Games\TheOuterWorlds2\` (the last part of the backup's name).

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
- `locked.py` reads the game's Steam screenshots for red requirements (Windows OCR through
  `winocr`) and pairs each with the nearest save. `worldmap.py` rebuilds the region map from the
  game's virtual texture, reads the map bounds and the save's fog of war, and places the entries,
  your position and your notes (`markers.py`).
- `backup.py` copies new saves into `save-backups/`.
- `app.py` joins the two, serves `index.html` and runs the window (pywebview) and the game watcher.

## Notes

No files from the game are part of this repository; everything shown is read from your own
install at run time.

This is an unofficial fan project. It is not made, endorsed or supported by Obsidian
Entertainment or Xbox Game Studios.
