# QUACK (Questionably Useful Auxiliary Companion Kit) for The Outer Worlds 2

Windows companion app: local server + pywebview window showing the inventory from the newest save,
styled with tiles, icons and fonts extracted from the game install. Views, in this order since
2026-12-03 (Vatra's pick): Map (region map, the Local map of a cave, town or building above it since
2026-12-04, your position, your own notes, Locked spots, map items),
Locked, Inventory, Read (was "Read aloud"; the view id stays `reader`), Level up (added 2026-12-04,
Vatra's "Level up savjeti"; the advice in `PLAN`/`LATER`/`PERKS` in `index.html` follows the gaming notes,
update both together; at the bottom the skill check table read from the install, `game.skill_checks`). Python, no build step. Named QUACK on 2026-12-02 (Vatra's pick); before that
"TOW2 Inventory", repo and folder `outer-worlds-2-inventory`, Startup shortcut
`TOW2 Inventory.lnk` (now `QUACK.lnk`, start in this folder). The taskbar ID and the localStorage
keys keep the old names on purpose: renaming them breaks pins and saved filters. Changing the
Startup shortcut from a Claude session needs a script started through Explorer: Claude Desktop is
MSIX, and new files it writes under AppData land in its private copy.

## Rules

- **No spoilers.** Vatra is playing the game for the first time. Game files and saves contain
  character, quest, place, item and chapter names. Never write those in chat, commits or files
  unless Vatra mentioned them first or they are items he already has. Internal names from game
  files stay out of chat.
- Repo content (code, README, commits) is in English. Chat with Vatra is in Croatian.
- Read-only: never write to the game install or the save folder. Copies of saves live in
  `save-backups/` (`backup.py`, git-ignored); never delete them, and put one back into the save
  folder only on Vatra's yes, with the game closed.
- Nothing from the game goes into the repo (icons, textures, fonts, text dumps). Everything
  extracted lives in `cache/` (git-ignored).
- Writing outside `~/github` needs Vatra's explicit yes each time (Windows Startup, desktop
  shortcuts, game folder).
- Only Vatra can confirm that what the app shows matches the game.
- Format claims come from bytes checked on real saves and game files, not from memory. When a field
  is guessed, say so in the code.

## Where things are

- Save format and parsing: `save.py` docstring. Game files: `game.py`, `iostore.py`.
- Weapon DPS, armor rating, effects of armor and helmets, Sharpshooter: `stats.py` docstring.
  Blueprint values: `props.py` (unversioned properties); classes a patch changed after the usmap
  mappings were made get their layout from the game exe: `exeschema.py` docstring.
- Locked view (red requirements read from Steam screenshots with Windows OCR, paired with the
  nearest save): `locked.py` docstring; data in `cache/locked.json`. Region map, its bounds and the
  fog of war: `worldmap.py` docstring; the full map image (`cache/assets/maps/<code>.png`) shows
  unexplored places and must never be shown or described to Vatra, only the fogged crop. Steam screenshots are only
  read.
- Vatra's own notes on the map: `markers.py`, data in `cache/markers.json` (git-ignored on
  purpose: the repo is public). Test servers use `--markers=cache/markers-test.json` so they never
  touch his notes (launch config `tow2-quack-test-markers` in the gaming repo). `--save=PATH` pins
  the "newest save" to a backed-up one (config `tow2-quack-test-save`), for checks on a spot Vatra
  has since left.
- Quest items and collectibles on the region map (level cells, data layers, actor GUIDs, picked-up
  state in the save): `worlditems.py` docstring; cache in `cache/worlditems/`. Item names and
  places never go to the page or to chat: the page gets only spot, category and ground/container. Never send simulated keys or clicks to the game (a test elsewhere that simulated F8
  reloaded Vatra's game).
- Blueprint values (rarity, and the way to prices, weight, breakdown amounts): `props.py` with the
  usmap mappings from `usmap.py`; the `.usmap` (Nexus mod 103) lives in `cache/mappings/`, not in
  the repo. Every item CDO must read to exactly 4 bytes before its end, otherwise the layout is off.
- Vatra's notes about the game, the app's decisions and what is still unverified: `~/github/gaming`,
  file `igre/the-outer-worlds-2.md`, section "QUACK".
- Run: `start.bat` (watcher), `pythonw app.py --open` (window now), `python app.py --window
  --selftest` (opens the window against a running server, counts tiles, closes).
- Restarting the watcher from a Claude session: only through Explorer, i.e. `Start-Process
  explorer.exe` with the quoted path of the Startup folder's `QUACK.lnk` as its argument, so Explorer
  is the parent. `Start-Process` on the `.lnk`
  itself (or on `start.bat`) makes the watcher a child of the session, and it dies with no log line
  when the session is archived (2026-12-02: started 22:49, gone when the session closed at 23:00).
