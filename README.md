# Couchmix Playtest

A **universal, zero-config AI playtester** for any Couchmix game.

Point it at **any** Couchmix game directory, repository, or `.tar.gz` release archive. No game-specific `.toml` profiles, no engine bridges, no hardcoded controls, and no manual setup routes are required. It runs every game — native (Godot, C/SDL, Rust, Zig, Unity, Defold, etc.) or web (HTML/JS/WebGL2) — exclusively through Couchmix’s own console stack:

- **Manifest & validation** — Couchmix `console/runner/manifest.py` (`couchmix.json`)
- **Sandbox & Wayland proxy** — Couchmix `console/runner/jail.py` (`bwrap` + `seccomp` + `wp_security_context_manager_v1` + `couchmix-wlproxy`)
- **Web runtime** — Couchmix’s pinned `couchmix-web` Electron runtime (`console/library/web_runtime.py`)
- **Display & capture** — Headless `labwc` using `console/setup/labwc/rc.xml`, captured with `grim`
- **Controller input** — Couchmix’s `couchmix-input` service (`dev_input` for 1–4 virtual gamepads over a private Unix socket)
- **Pause while thinking** — Freezes the jailed game (`couchmix-wlproxy` + `SIGSTOP`/`SIGCONT`, matching `couchmix-supervisor`) while the vision model chooses each move

## Quick start

Run `./playtest doctor` to check the console checkout, sandbox, GPU, capture tools and local agent logins. Use `--json` for automation. A missing runtime prerequisite gives a nonzero exit code. The report lists optional features separately. Login status cannot confirm model availability or quota.

During critique, `./playtest campaign story <camp> extract` can read dialogue and labels from packaged Godot games, including compiled GDScript v101. Install `zstd` for compressed scripts. Check `script.md` for gaps such as encrypted files, binary scenes and text drawn into images. Confirm player-facing text on screen.

### 1. Playtest campaign (recommended)

Ask Claude, Codex or Gemini to “playtest My Game” with the `couchmix-playtest` skill. The agent plays the game through Couchmix, which pauses while the agent thinks.

**Full** is the default. The agent explores the whole game, including optional paths and what unlocks after the first ending. **Targeted** covers the part you name, such as three levels, every boss or crafting. Both use the same persistence, live evidence, checks for missed content and independent review. The report leads with anything unfinished.

```bash
camp=runs/campaigns/first-pass
./playtest campaign init my-game --out "$camp"
./playtest live start my-game --campaign "$camp" --name cold-start
./playtest campaign next "$camp"     # where it stands, what to do next
./playtest campaign report "$camp"   # summary.md and index.html
```

Use three perspectives in one campaign.

- **Blind newcomer.** Before trying an unfamiliar prompt, record a prediction with `campaign impression <camp> expect`. Make the move with `live act`, then use `campaign impression <camp> observe` to compare the result. Try what the game taught you before probing other buttons.
- **Experienced player.** Compare decisions, downtime and rewards across consecutive units. Mark promising highlights with `campaign moment <camp> add` and `--guess delight`, and slow stretches with `--guess tedium`. A person's vote of **fun** puts a clip in **What to Protect**.
- **Mischievous player.** Branch from saved progress for short experiments. Try ignoring a mechanic, bypassing an obstacle and replaying the same challenge with a different build. Record the results with `campaign stress <camp> add`. New Full campaigns require evidence or an explanation for each missing dimension. Claiming a dominant tactic takes at least three completed tries with the same approach.

An independent reviewer checks the evidence and sets severity. See [how campaigns work](docs/persistent-campaigns.md) for examples and the [command reference](skills/couchmix-playtest/references/live-tools.md) for options.

When available, Playtester records each game's audio in isolation and keeps film and moment clips in sync with play. Reports separate [signal measurements and listening notes](docs/persistent-campaigns.md#audio). If nobody can listen, the report says so.

### Run unattended

Use `campaign autopilot` with a playable build and a fresh output directory. It accepts the same scope and player selectors as `campaign init`. Omit selectors for the whole game.

```bash
./playtest campaign autopilot <game> --out runs/first --levels 1,4,5 --dry-run
./playtest campaign autopilot <game> --out runs/first --levels 1,4,5
./playtest campaign autopilot <game> --out runs/first --resume --max-wall-minutes 240
```

The default uses signed-in Claude for play, critique and independent review in separate processes. An optional `agy` viewer checks exported clips after a timing test. Use `--skip-watch` to omit that step. These stages send prompts and game evidence to the configured providers and can use paid quota.

Plan for up to six blind play sessions of 20 minutes each within a 120-minute total budget. Adjust `--max-slices`, `--slice-minutes` and `--max-wall-minutes` together to leave time for critique and review. Completion follows the existing campaign gate. Check `summary.md` and `index.html` for unfinished work. Keep the private sibling directory (here `runs/first.autopilot`) to resume. It holds logs and checkpoints and may contain game images.

### Play in fewer turns

Connect your agent to `./playtest mcp` over stdio. The `live_act` tool returns the next picture with its JSON. Familiar moves can use a fast vision model or lower effort. Use high effort and the original evidence for recovery and critique.

For a dedicated player, initialize the campaign first and pin the server to it.

```bash
./playtest mcp --campaign "$PWD/runs/trial" --role blind-player --telemetry-log "$PWD/runs/trial-calls.jsonl"
```

Start with `campaign_next` for the briefing and completion gate, then `campaign_resume` to play. Record meaningful predictions with `campaign_impression`, tries with `campaign_attempt`, progress with `campaign_goal` and visual or listening notes with `campaign_look`. The remaining campaign actions are available through `campaign_command` subject to the same permissions.

Use `blind-player` for first impressions, `player` for critique and `reviewer` for independent inspection and verdicts. Neither player role can submit reviews. Human voting and importing answers always require the CLI or voting UI. These permissions apply to this MCP server only. For a blind run, also withhold shell access, source files and other unrestricted tools from the agent.

Optional telemetry records call times, role, tool name and full errors. Use `--telemetry-log` or `PLAYTEST_TELEMETRY_LOG` with a private path outside all campaigns. Error messages can include submitted text and paths.

```bash
./playtest live act <session> ls-right:72 ls-up:45 --stage play --stop-on-change --stop-on-stall
```

Commands in a batch run continuously at 1×. The game freezes for the next decision. Use `--each` for an exact screenshot after every command. Otherwise intermediate screens are labeled 12 fps film samples. The two optional stops help with transitions and blocked movement on quiet routes. They can miss events, so keep moves short near danger.

### Choose how much to test

Tell the agent what to test in your own words. For the CLI, omit selectors for Full or supply selectors to choose Targeted. You can spell these out as `--scope full` or `--scope targeted`. Targeted needs at least one selector.

| What to ask | Command |
| --- | --- |
| Playtest My Game | `./playtest campaign init my-game` |
| Test the first three levels | `./playtest campaign init my-game --count 3` |
| Test level 3 | `./playtest campaign init my-game --level 3` |
| Test levels 1, 4 and 5, room 7 and mission X | `./playtest campaign init my-game --levels 1,4,5 --room 7 --mission X` |
| Test the first world | `./playtest campaign init my-game --target "First world"` |
| Test chapters 2–4 in a game with chapters | `./playtest campaign init <game> --target "Chapters 2–4"` |
| Test every boss and the crafting system | `./playtest campaign init <game> --target "Every boss" --target "Crafting"` |
| Check one specific interaction | `./playtest campaign init my-game --focus "Swap weapons while running"` |

Use `--count 1` for a single level. A count means distinct units in game order. Use `--unit race` or another singular noun to change the unit.

For a list the agent needs to discover, use `--target` once per request, such as `--target "Every dialogue branch in mission X"`. The agent adds each discovery to the [route](skills/couchmix-playtest/references/full-game.md) and tests it before closing the request. For example, if “Every boss” is G02, use `./playtest campaign route <camp> add main "Forest boss" --within G02`.

The agent tags prerequisite play with `--stage access` and reports it separately. Both scopes require a final check against the game and a second agent's review. If a defect prevents a request, the reviewer must [confirm the blocker and its effect on that request](skills/couchmix-playtest/references/full-game.md#persist-through-obstacles). The campaign can then finish with a visible coverage gap. Losses alone leave the request unfinished.

```bash
./playtest campaign expand <camp>                     # extend a shorter campaign to the whole game
./playtest campaign next <camp>                       # see the next target and saved progress
./playtest campaign resume <camp>                     # attach, start fresh once, or load a save
./playtest campaign checkpoint <camp> <session-name> --note "World 2 unlocked"
```

The agent drives play throughout. Initialization records the request. Resume returns a live session to control. Neither command starts an unattended model. Progress survives agent handoffs in the campaign directory. Checkpoints use the game's own save support.

### Test local multiplayer

Ask for “room 7 with a guest” or “the first three levels with two players.” One agent drives all controllers in a session. Use a count up to the game's limit or, for games with profiles, list the players in controller order. The roster stays fixed until you stop the session.

```bash
./playtest campaign init my-game --level 1 --players p1,guest --out runs/duo
./playtest campaign resume runs/duo
./playtest live act runs/duo/sessions/session-01 p2=a:6:20
./playtest live probe runs/duo/sessions/session-01 --pad 2 --controls a x
./playtest live act runs/duo/sessions/session-01 p1=ls-left,p2=ls-right+a:30 --stage play
```

Choose multiplayer in the game and follow its prompts to join. An unqualified command drives pad 1. Omitted pads are neutral. `all=a:6:20` presses A on every pad and then releases them together. The [multiplayer guide](skills/couchmix-playtest/references/multiplayer.md) covers changing rosters, controller evidence, saves and HUD checks.

New Full campaigns on multiplayer games require a completed two-player unit and a check at the game's local maximum, up to four players. The report flags any advertised counts above four as untested. Cite each pad acting alone during gameplay with `--stage play`. A multiplayer defect that prevents the check needs a linked, independently upheld finding. The report retains the gap.

### Try another route or recheck a finding

Save in the game first. Capturing a named save stops that session so buffered writes can finish. Each branch boots with its own copy of the saved progress. Check where the game actually resumes.

```bash
./playtest campaign snapshot <camp> gate --session session-01 --note "At the fork before choosing a side"
./playtest campaign snapshot <camp>                   # list named saves
./playtest campaign branch <camp> gate --count 2     # two independent live sessions
./playtest campaign branch <camp> gate --resolution 1080p
./playtest campaign reproduce <camp> F01             # replay a finding from its initial save
./playtest campaign reproduce <camp> F01 --target /path/to/updated.tar.gz
```

Use a 1080p branch for fine detail or split-screen readability. Exact screenshots, bursts and watch coordinates use 1920×1080 pixels. Continuous film stays at 960×540. [Save and replay details](docs/persistent-campaigns.md#named-saves-and-reproduction) cover assistance, ranges and diagnostic evidence. A replay leaves the original claim and campaign coverage unchanged.

### 2. Local automated quick probe (Inkling-2-Mini via Lemonade)

```sh
# Discover Couchmix games in the folder that holds this checkout, directly from couchmix.json
./playtest list

# Playtest ANY Couchmix game directory, archive, or slug with zero configuration
./playtest run /path/to/my-game --steps 12
./playtest run ../couchmix/console/carts/time-trial-web --steps 12
./playtest run /path/to/my-game-web.tar.gz --steps 12

# Playtest all discovered games under --games-root
./playtest run all --steps 12 --out runs/universal-study
```

Open the printed `summary.md`, `report.html`, or `index.html` directly. All viewers work offline.

## Modes and commands

| Command / Mode | What it does |
| --- | --- |
| `playtest campaign ...` | Goals, tries, findings, second-agent review, script reading and clips for one long playtest. Writes `summary.md` and `index.html`. |
| `playtest live audio SESSION --from A --to B --out CLIP.wav` | Export a [listening clip](skills/couchmix-playtest/references/live-tools.md#audio-clips) between two recorded frames, excluding time frozen between inputs. |
| `playtest live start\|act\|probe\|watch\|strip\|status\|stop\|sheet\|crop` | Persistent interactive Couchmix game daemon frozen between turns: supports `--burst N` motion strips, systematic control probing, `--replay-from ... --until N` state branching, `--save-from` save carry-over, novel contact sheets, and zoomed crops. |
| `playtest mcp` | Stdio JSON-RPC 2.0 MCP server with validated `campaign_*` and `live_*` tools, optional campaign pinning and role restrictions. |
| `playtest list` | Scans `--games-root` (default: the folder that holds this checkout) for `couchmix.json` manifests and reports each game’s slug, package kind (`native`/`web`), players, and entry point. |
| `playtest run TARGET ... --mode discover` | Default. Cold-start AI playtest from the opening screen using only the `couchmix.json` title/description, standard Couchmix P1 gamepad layout, and screenshots. |
| `playtest run TARGET ... --mode idle` | Launches the game and keeps P1 neutral for `--steps` seconds to reveal splash screens, attract loops, or passive behavior. |
| `playtest run TARGET ... --mode manual` | Interactive stdin play (`a:5:45`, `ls-right+x:50`, `wait:30`, `done`). |
| `playtest run TARGET ... --mode guided --controls "..."` | Same universal runner with optional CLI control hints (still no config file required). |
| `playtest replay TRIAL [TARGET]` | Replays all recorded pads and their original roster against the same game or a different build/checkout. |
| `playtest sweep TRIAL [TARGET] --move N --holds ...` | Varies a single hold duration (or `--commands` / `--next`) to isolate sensitive timing or interaction questions. |
| `playtest review TRIAL ...` | Runs a fresh-context visual review of sampled screens without seeing actor captions. |
| `playtest compare A B --out DIR` | Counterbalanced AB/BA blind comparison of two recordings of the same game. Warns when player counts or profiles differ. |
| `playtest report DIR` | Rebuilds offline HTML reports and study index. |
| `playtest audit DIR` / `calibrate DIR` | Evaluates automated checks against blind labels (`labels.csv`) or human playtest records (`observations.csv` / `votes.csv`). |
| `playtest campaign calibrate CAMP [CAMP ...]` | Compares predicted highlights and drags with human votes across campaigns, without modifying evidence. |

Useful flags for `run`:
- `--game SLUG` — pick one game from a multi-game `couchmix.json`
- `--dir SUBDIR` — pick a specific built output directory (e.g. `dist`)
- `--build` — run the game’s `couchmix-dev.json` or `package.json` build command before launching
- `--brief "..."` — override the default goal synthesized from `couchmix.json`
- `--repeat N` — run N fresh trials with incremented seeds
- `--resume` — resume an interrupted batch with the same `--out`

## How it works

1. **Zero-config discovery.** Reads `couchmix.json` to get the game’s slug, title, description, `multi_profile` flag, player count, and native `exec` or web `entry`. Synthesizes a universal playtest brief and three engine-agnostic checks (`start`, `control`, `progress`).
2. **Real Couchmix launch.** Boots a private headless `labwc` compositor at 60 Hz (960×540 by default, optionally 1920×1080 for live inspection), starts a private `couchmix-input` service with the selected controllers connected, validates the game tree via Couchmix’s `manifest.load_tree()`, and launches the game in Couchmix’s `bwrap` + `seccomp` + `couchmix-wlproxy` jail with disposable saves and persistent GPU shader caches.
3. **Freeze-capture-act loop.** Waits for `couchmix-wlproxy` to report the game’s first mapped frame (`M`) and non-blank visuals. Before each AI decision, freezes the game process tree and Wayland proxy, captures the exact framebuffer via `grim`, sends the screenshot and recent controller commands to the local vision model (`Inkling-2-Mini` via Lemonade, or any loopback OpenAI-compatible `--endpoint`), unfreezes the game, sends the chosen P1 gamepad chord through `couchmix-input`, verifies evdev delivery, and repeats.
4. **Independent review & reports.** A fresh-context reviewer evaluates screenshots and per-pad readbacks across four separate experience dimensions (`usability`, `difficulty`, `frustration`, `fun`) and universal checks (`start`, `control`, `progress`), citing specific frame numbers and proposing concrete questions for human couch playtests.

### Controller vocabulary

Use `a b x y`, `lb rb`, `back start`, `ls rs` for stick clicks, `up down left right` for the D-pad, `ls-left/right/up/down` and `rs-left/right/up/down` for analog sticks, and `lt rt` for triggers. Analog controls accept percentages 1–100 (e.g. `ls-right@50`, `rt@70`). Syntax is `controls:hold[:release]` in 60 Hz ticks (`wait:30` for neutral). The Home/system button is reserved for Couchmix.

## Setup

Requires Linux with Python 3.11+, a C compiler (`cc`), `labwc`, `grim`, `wlr-randr`, `wlrctl`, `bwrap`, `zstd`, `python3-seccomp`, and a local Couchmix checkout (`COUCHMIX_ROOT`, default `../couchmix`).

The Linux preload uses glibc and `libatomic.so.1` to pause engine monotonic clocks between turns. The controller follows one absolute schedule per batch. If a delay would swallow a tap, the controller holds it for a tick and records the extension as `late_ms` in the readback. The trace records measured `virtual_ms` per command alongside nominal ticks, plus total frozen time and stop timeouts under `runtime.virtual_clock`. When a stop times out, the engine clock keeps that pause to avoid jumping backward. Real-time clocks and display refresh can still affect replay. To compare with unadjusted kernel time, launch with `--no-virtual-clock` or set `PLAYTEST_VIRTUAL_CLOCK=0`.

For film and moment clips, put `ffmpeg` and `ffprobe` on the path. For optional audio capture, install `pulseaudio` and `pulseaudio-utils` (provides `parec`). Play continues silently if capture is unavailable or you pass `--no-audio`.

```sh
git clone https://github.com/couchmix/couchmix-playtest.git
cd couchmix-playtest
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
./setup-controller
./playtest list
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check
```

To use the skill in Claude Code, link it from the checkout.

```sh
mkdir -p ~/.claude/skills
ln -s "$PWD/skills/couchmix-playtest" ~/.claude/skills/couchmix-playtest
```

Historical protocol 1–4 recordings remain readable by `report`, `review`, `audit`, `calibrate`, and `compare`.

## License

[MIT](LICENSE)
