# The Outer Worlds 2: Inventory Companion

Windows companion app: local server + pywebview window showing the inventory from the newest save,
styled with tiles, icons and fonts extracted from the game install. Python, no build step.

## Rules

- **No spoilers.** Vatra is playing the game for the first time. Game files and saves contain
  character, quest, place, item and chapter names. Never write those in chat, commits or files
  unless Vatra mentioned them first or they are items he already has. Internal names from game
  files stay out of chat.
- Repo content (code, README, commits) is in English. Chat with Vatra is in Croatian.
- Read-only: never write to the game install or the save folder.
- Nothing from the game goes into the repo (icons, textures, fonts, text dumps). Everything
  extracted lives in `cache/` (git-ignored).
- Writing outside `~/github` needs Vatra's explicit yes each time (Windows Startup, desktop
  shortcuts, game folder).
- Only Vatra can confirm that what the app shows matches the game.
- Format claims come from bytes checked on real saves and game files, not from memory. When a field
  is guessed, say so in the code.

## Where things are

- Save format and parsing: `save.py` docstring. Game files: `game.py`, `iostore.py`.
- Vatra's notes about the game, the app's decisions and what is still unverified: `~/github/gaming`,
  file `igre/the-outer-worlds-2.md`, section "Inventar app".
- Run: `start.bat` (watcher), `pythonw app.py --open` (window now), `python app.py --window
  --selftest` (opens the window against a running server, counts tiles, closes).
