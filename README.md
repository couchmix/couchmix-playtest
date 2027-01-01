# Couchmix Playtest

A **universal, zero-config AI playtester** for any Couchmix game.

Point it at **any** Couchmix game directory, repository, or `.tar.gz` release archive. No game-specific `.toml` profiles, no engine bridges, no hardcoded controls, and no manual setup routes are required. It runs every game — native (Godot, C/SDL, Rust, Zig, Unity, Defold, etc.) or web (HTML/JS/WebGL2) — exclusively through Couchmix’s own console stack:

- **Manifest & validation** — Couchmix `console/runner/manifest.py` (`couchmix.json`)
- **Sandbox & Wayland proxy** — Couchmix `console/runner/jail.py` (`bwrap` + `seccomp` + `wp_security_context_manager_v1` + `couchmix-wlproxy`)
- **Web runtime** — Couchmix’s pinned `couchmix-web` Electron runtime (`console/library/web_runtime.py`)
- **Display & capture** — Headless `labwc` using `console/setup/labwc/rc.xml`, captured with `grim`
- **Controller input** — Couchmix’s `couchmix-input` service (`dev_input` P1 virtual gamepad over a private Unix socket)
- **Pause while thinking** — Freezes the jailed game (`couchmix-wlproxy` + `SIGSTOP`/`SIGCONT`, matching `couchmix-supervisor`) while the vision model chooses each move

## Quick start

### 1. Playtest campaign (recommended)

Ask Claude, Codex or Gemini to playtest a game with the `couchmix-playtest` skill. The agent plays through the real Couchmix runtime with the game frozen while it thinks. With no scope specified, a chapter campaign can only be called done when:

- its goals are closed: real play, a finished level, a finished first chapter, a failure, several characters, a save, and at least two goals specific to the game
- every surface was looked at on purpose, including motion from film strips
- the game's text was read in order
- a second agent checked the findings and goal claims, and set each severity
- there are clips for you to judge, because the agent can't tell you what's fun

Otherwise the report opens with what's missing. How it works: [docs/persistent-campaigns.md](docs/persistent-campaigns.md).

```bash
./playtest campaign init hullrot --out runs/campaigns/hullrot-pass
./playtest live start hullrot --campaign runs/campaigns/hullrot-pass --name cold-start
./playtest campaign next runs/campaigns/hullrot-pass      # where it stands, what to do next
./playtest campaign report runs/campaigns/hullrot-pass    # summary.md and index.html
```

All commands: [skills/couchmix-playtest/references/live-tools.md](skills/couchmix-playtest/references/live-tools.md). Clips need `ffmpeg` on the path.

### Play in fewer turns

Connect your agent to `./playtest mcp` over stdio. The `live_act` tool returns the next picture with its JSON. Familiar moves can use a fast vision model or lower effort. Use high effort and the original evidence for recovery and critique.

```bash
./playtest live act <session> ls-right:72 ls-up:45 --stage play --stop-on-change --stop-on-stall
```

Commands in a batch run continuously at 1×. The game freezes for the next decision. Use `--each` for an exact screenshot after every command. Otherwise intermediate screens are labeled 12 fps film samples. The two optional stops help with transitions and blocked movement on quiet routes. They can miss events, so keep moves short near danger.

### Choose how much to test

Tell the agent “test the whole game”, “test three levels”, or “test levels 1, 4 and 5, room 7 and mission X”. The installed skill translates the request into a campaign. The same choices are available directly.

```bash
./playtest campaign init nonsense --scope full
./playtest campaign init nonsense --count 1
./playtest campaign init nonsense --count 3
./playtest campaign init nonsense --level 3
./playtest campaign init nonsense --levels 1,4,5 --room 7 --mission X
./playtest campaign init nonsense --focus "Try the crusher as Barb" --focus "Swap weapons while running"
```

A count defaults to distinct levels in game order. Use `--unit race` or another singular noun for other content. Explicit targets replace the chapter checklist. Each needs live evidence, an observation and independent review. Levels and missions need a completed attempt. Use `--focus` for a specific interaction. Prerequisite play may be necessary when the game locks later content.

A full campaign tracks every known main stage, side path, mode, playable choice, system and ending. The agent checks the list against the game after blind play. New discoveries reopen the check. Blocked content keeps both full and targeted runs incomplete. See [playing the whole game](skills/couchmix-playtest/references/full-game.md).

```bash
./playtest campaign expand <camp>                     # extend a shorter campaign to the whole game
./playtest campaign next <camp>                       # see the next target and saved progress
./playtest campaign resume <camp>                     # attach, start fresh once, or load a save
./playtest campaign checkpoint <camp> <session-name> --note "World 2 unlocked"
```

The agent drives play throughout. Initialization records the request. Resume returns a live session to control. Neither command starts an unattended model. Progress survives agent handoffs in the campaign directory. Checkpoints use the game's own save support.

### 2. Local automated quick probe (Inkling-2-Mini via Lemonade)

```sh
cd ~/Code/couchmix-playtest

# Discover all Couchmix games under ~/Code directly from couchmix.json
./playtest list

# Playtest ANY Couchmix game directory, archive, or slug with zero configuration
./playtest run ~/Code/nonsense --steps 12
./playtest run ~/Code/pastelle --steps 12
./playtest run ~/Code/couchmix/console/carts/time-trial-web --steps 12
./playtest run ~/Code/nonsense/build/nonsense-web.tar.gz --steps 12

# Playtest all discovered games under --games-root
./playtest run all --steps 12 --out runs/universal-study
```

Open the printed `summary.md`, `report.html`, or `index.html` directly. All viewers work offline.

## Modes and commands

| Command / Mode | What it does |
| --- | --- |
| `playtest campaign ...` | Goals, tries, findings, second-agent review, script reading and clips for one long playtest. Writes `summary.md` and `index.html`. |
| `playtest live start\|act\|probe\|watch\|strip\|status\|stop\|sheet\|crop` | Persistent interactive Couchmix game daemon frozen between turns: supports `--burst N` motion strips, systematic control probing, `--replay-from ... --until N` state branching, `--save-from` save carry-over, novel contact sheets, and zoomed crops. |
| `playtest mcp` | Zero-dependency stdio JSON-RPC 2.0 MCP server exposing `campaign_*` and `live_*` tools to any MCP client. |
| `playtest list` | Scans `--games-root` (default `~/Code`) for `couchmix.json` manifests and reports each game’s slug, package kind (`native`/`web`), players, and entry point. |
| `playtest run TARGET ... --mode discover` | Default. Cold-start AI playtest from the opening screen using only the `couchmix.json` title/description, standard Couchmix P1 gamepad layout, and screenshots. |
| `playtest run TARGET ... --mode idle` | Launches the game and keeps P1 neutral for `--steps` seconds to reveal splash screens, attract loops, or passive behavior. |
| `playtest run TARGET ... --mode manual` | Interactive stdin play (`a:5:45`, `ls-right+x:50`, `wait:30`, `done`). |
| `playtest run TARGET ... --mode guided --controls "..."` | Same universal runner with optional CLI control hints (still no config file required). |
| `playtest replay TRIAL [TARGET]` | Replays recorded P1 inputs against the same game or a different build/checkout. |
| `playtest sweep TRIAL [TARGET] --move N --holds ...` | Varies a single hold duration (or `--commands` / `--next`) to isolate sensitive timing or interaction questions. |
| `playtest review TRIAL ...` | Runs a fresh-context visual review of sampled screens without seeing actor captions. |
| `playtest compare A B --out DIR` | Counterbalanced AB/BA blind comparison between two recordings of the same game. |
| `playtest report DIR` | Rebuilds offline HTML reports and study index. |
| `playtest audit DIR` / `calibrate DIR` | Evaluates automated checks against blind labels (`labels.csv`) or human playtest records (`observations.csv` / `votes.csv`). |

Useful flags for `run`:
- `--game SLUG` — pick one game from a multi-game `couchmix.json`
- `--dir SUBDIR` — pick a specific built output directory (e.g. `dist`)
- `--build` — run the game’s `couchmix-dev.json` or `package.json` build command before launching
- `--brief "..."` — override the default goal synthesized from `couchmix.json`
- `--repeat N` — run N fresh trials with incremented seeds
- `--resume` — resume an interrupted batch with the same `--out`

## How it works

1. **Zero-config discovery.** Reads `couchmix.json` to get the game’s slug, title, description, `multi_profile` flag, player count, and native `exec` or web `entry`. Synthesizes a universal playtest brief and three engine-agnostic checks (`start`, `control`, `progress`).
2. **Real Couchmix launch.** Boots a private headless `labwc` compositor at 960×540@60Hz, starts a private `couchmix-input` service with P1 connected, validates the game tree via Couchmix’s `manifest.load_tree()`, and launches the game in Couchmix’s `bwrap` + `seccomp` + `couchmix-wlproxy` jail with disposable saves and persistent GPU shader caches.
3. **Freeze-capture-act loop.** Waits for `couchmix-wlproxy` to report the game’s first mapped frame (`M`) and non-blank visuals. Before each AI decision, freezes the game process tree and Wayland proxy, captures the exact framebuffer via `grim`, sends the screenshot and recent controller commands to the local vision model (`Inkling-2-Mini` via Lemonade, or any loopback OpenAI-compatible `--endpoint`), unfreezes the game, sends the chosen P1 gamepad chord through `couchmix-input`, verifies evdev delivery, and repeats.
4. **Independent review & reports.** A fresh-context reviewer evaluates screenshots and P1 readbacks across four separate experience dimensions (`usability`, `difficulty`, `frustration`, `fun`) and universal checks (`start`, `control`, `progress`), citing specific frame numbers and proposing concrete questions for human couch playtests.

### Controller vocabulary

Use `a b x y`, `lb rb`, `back start`, `ls rs` for stick clicks, `up down left right` for the D-pad, `ls-left/right/up/down` and `rs-left/right/up/down` for analog sticks, and `lt rt` for triggers. Analog controls accept percentages 1–100 (e.g. `ls-right@50`, `rt@70`). Syntax is `controls:hold[:release]` in 60 Hz ticks (`wait:30` for neutral). The Home/system button is reserved for Couchmix.

## Setup

Requires Linux with Python 3.11+, a C compiler (`cc`), `labwc`, `grim`, `wlr-randr`, `wlrctl`, `bwrap`, `zstd`, `python3-seccomp`, and a local Couchmix checkout (`COUCHMIX_ROOT`, default `../couchmix`).

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
./setup-controller
./playtest list
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check
```

Historical protocol 1–4 recordings remain readable by `report`, `review`, `audit`, `calibrate`, and `compare`.
