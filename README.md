# Couchmix Playtest

Couchmix Playtest lets an AI agent play your native or web game with up to four virtual controllers. We draw inspiration from [Specular](https://github.com/specular-org/Specular) and [Ephyra](https://github.com/datadog-labs/ephyra).

```text
Set up https://github.com/couchmix/couchmix-playtest and use its skill to playtest the game in this folder. Show me the report.
```

## Features

- Full playthroughs or focused tests of specific levels, bosses and mechanics
- Solo and local multiplayer testing on Linux without a paired console
- Saved checkpoints for exploring alternate routes
- Recorded controller inputs for replaying bugs on new builds
- Checks for crashes, visual glitches, confusing menus and broken missions
- Independently reviewed findings ranked by severity
- Screenshots of issues and gameplay clips for players to rate
- Wins, losses and causes of failure by challenge
- Offline HTML and Markdown reports showing test coverage and gaps

## Quick start

### Playtest a game

The agent explores the whole game by default. To narrow the scope, add “Only test the first three levels” or “Check whether player two can rejoin after a loss.”

Give the agent a playable build with `couchmix.json` or a `.tar.gz` release. The agent should follow [Setup](#setup), then the [playtest skill](skills/couchmix-playtest/SKILL.md), and save the campaign outside the game folder.

### Try one move from the terminal

After [setup](#setup), tap **A** once in Couchmix's Time Trial Web demo and save a partial report.

```sh
game="${COUCHMIX_ROOT:-../couchmix}/console/carts/time-trial-web"
./playtest campaign init "$game" --count 1 --unit race --out runs/first
./playtest campaign resume runs/first
./playtest live act runs/first/sessions/session-01 a:5:45 --stage play
./playtest live stop runs/first/sessions/session-01
./playtest campaign report runs/first
```

Compare the two screenshots in `runs/first/sessions/session-01/screens/`. The car should have moved. Open `runs/first/index.html` or read `runs/first/summary.md` for the results.

### Run unattended

```sh
./playtest campaign autopilot ../my-game --count 3 --out runs/trial --dry-run
```

Remove `--dry-run` to start. The default uses a signed-in Claude CLI for play and review, plus `agy` for video unless you pass `--skip-watch`. These calls send game evidence to the providers and can use paid quota. See [how to resume or change providers](skills/couchmix-playtest/references/live-tools.md#unattended-campaigns).

### Run a short local test

```sh
./playtest run ../my-game --steps 12
```

This uses Inkling-2-Mini via Lemonade. Set `--endpoint` and `--model` for another local vision model, or use `--mode manual` to play from the terminal yourself.

## Modes and commands

| Task | Command |
| --- | --- |
| Find games near this checkout | `./playtest list` |
| Test the first three levels | `./playtest campaign init ../my-game --count 3` |
| Test just level 3 with two players | `./playtest campaign init ../my-game --level 3 --players 2` |
| Test a mechanic | `./playtest campaign init ../my-game --focus "Swap weapons while running"` |
| Check progress and next steps | `./playtest campaign next runs/first` |
| Replay a finding on a new build | `./playtest campaign reproduce runs/trial F01 --target ../updated.tar.gz` |
| Give an agent screenshots over MCP | `./playtest mcp` (stdio) |

`campaign init` records the request. The agent uses `campaign resume` to start playing.

[Command reference](skills/couchmix-playtest/references/live-tools.md) · [Multiplayer](skills/couchmix-playtest/references/multiplayer.md) · [Saves and replays](docs/persistent-campaigns.md#named-saves-and-reproduction)

## How it works

1. Couchmix launches the game in its sandbox with private saves and a virtual display. You don't need a paired console.
2. The agent learns the controls from the screen, tries different routes and records what happened.
3. A second agent checks the evidence and rates each finding. You can watch the clips and judge which moments were fun.

Read [how campaigns work](docs/persistent-campaigns.md) or [what automated play can tell you](docs/method.md).

## Setup

Use Linux with GPU access, Python 3.11+ with `venv`, a C compiler, `make`, `libatomic.so.1`, `labwc`, `grim`, `wlr-randr`, `bubblewrap` and `python3-seccomp`.

Clone any missing repositories side by side outside the game folder. If Couchmix lives elsewhere, export `COUCHMIX_ROOT` with its absolute path.

```sh
git clone https://github.com/couchmix/couchmix.git
git clone https://github.com/couchmix/couchmix-playtest.git
cd couchmix-playtest
make -C "${COUCHMIX_ROOT:-../couchmix}/console/runner" couchmix-wlproxy
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./setup-controller
./playtest doctor
```

`doctor` lists missing requirements and optional tools. Install FFmpeg for clips, `pulseaudio` and `pulseaudio-utils` for audio, and `zstd` for compressed Godot scripts.

## License

[MIT](LICENSE)
