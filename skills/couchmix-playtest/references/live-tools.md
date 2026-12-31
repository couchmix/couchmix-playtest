# Live Playtest & Campaign Tool Reference

All commands run from `/home/criccomini/Code/couchmix-playtest` via `./playtest` (or via MCP server `./playtest mcp`). Every `live` and `campaign` command prints clean JSON to stdout.

## Controller Command Syntax

Format: `<controls>:<hold_ticks>[:<release_ticks>]` at **60 ticks = 1 second**.

- **Face buttons**: `a`, `b`, `x`, `y`, `start`, `back`, `lb`, `rb`, `ls`, `rs`
- **D-pad**: `up`, `down`, `left`, `right`
- **Analog sticks**: `ls-left`, `ls-right`, `ls-up`, `ls-down`, `rs-left`, `rs-right`, `rs-up`, `rs-down`
- **Analog triggers**: `lt`, `rt`
- **Partial deflection**: append `@1`..`@100` to any stick or trigger (e.g. `ls-right@50:36`, `rt@30:20`).
- **Simultaneous combos**: join with `+` (e.g. `ls-right+a:24:10`, `ls-up+rs-right+rt:36`).
- **Wait / observe**: `wait:60` (1 second neutral pad).
- **Menu taps**: `a:5:45` (tap 83ms, wait 750ms for transition).
- **Sustained movement**: `ls-right:48` or `ls-up:60` (rest 0 keeps momentum into next command).

## Campaign Commands

```bash
# 1. Initialize campaign for any Couchmix game slug, directory, or .tar.gz cart
./playtest campaign init <target> [--out <dir>] [--goal "..."] [--build] [--game <slug>]

# 2. Update persistent notebook (working memory)
./playtest campaign note <camp> \
  --phase <cold-start|deep-explore|critique|confirm|done> \
  --control "rb=equip weapon" \
  --explored "Main Menu -> Crew -> Landfall" \
  --lead "Check whether standing still beats wave 1" \
  --close-lead L01 tested --lead-note "Wave 1 enemies reach player in 6s" \
  --note "Pause menu dims world cleanly"

# 3. Inspect quantitative coverage across all sessions
./playtest campaign coverage <camp>

# 4. Add / update / list structured findings
./playtest campaign finding <camp> add \
  --title "Weapon stand prompt 'RB Haymaker' easy to miss" \
  --category ui --severity major --status confirmed \
  --summary "..." --impact "..." --fix "..." --verify "..." \
  --session cold-start --frames 5 6 \
  --evidence evidence/crop-stand.png \
  --repro "a:5:45" "rb:6:24" \
  --source "src/ui/prompts.ts:88"

./playtest campaign finding <camp> update F01 --status dropped --summary "..."
./playtest campaign finding <camp> list [--category graphics] [--severity major]

# 5. Render summary.md + interactive offline index.html
./playtest campaign report <camp>
```

Categories: `graphics`, `ui`, `dialogue`, `mission`, `balance`, `feel`, `fun`, `crash`.
Severities: `blocker`, `major`, `minor`, `polish`, `preserve`.
Statuses: `hypothesis`, `confirmed`, `dropped`.

## Live Session Commands

```bash
# Start a fresh live session inside a campaign (game stays frozen between calls!)
./playtest live start <target> --campaign <camp> --name cold-start

# Branch from frame N of an earlier session (replays exact inputs 1..N, then hands over live control)
./playtest live start <target> --campaign <camp> --name branch-alt \
  --replay-from <camp>/sessions/cold-start --until 8

# Carry forward save data from an earlier stopped session
./playtest live start <target> --campaign <camp> --name continue-save \
  --save-from <camp>/sessions/cold-start

# Send one or more commands (add --burst 5 to capture a motion strip PNG!)
./playtest live act <session> "ls-right:48" --note "Move toward purple door" --stage play --burst 5
./playtest live act <session> "a:5:45" "a:5:45" --note "Advance dialogue"

# Probe untried controls (auto-stops on first screen transition unless --all is passed)
./playtest live probe <session>
./playtest live probe <session> --controls a b x y rb lb rt lt --all

# Check status or stop cleanly (captures wlproxy FPS, exports save-snapshot, renders report.html)
./playtest live status <session>
./playtest live stop <session>

# Visual inspection helpers (work on running or stopped sessions)
./playtest live sheet <session> --novel --out <camp>/evidence/novel.png
./playtest live sheet <session> --frames 0 4 8 12 --columns 2 --out <camp>/evidence/compare.png
./playtest live crop <session>/screens/005.jpg 100 350 560 520 --scale 2 --out <camp>/evidence/hud-crop.png

# Controlled 1-variable confirmation experiment (from any stopped session)
./playtest sweep <session> --move 7 --commands "rb:6:24" "x:6:24" "wait:30" --out <camp>/sessions/sweep-stand
```

## Optional MCP Server

Any MCP-capable client can launch `./playtest mcp` (stdio JSON-RPC 2.0) to call `campaign_*` and `live_*` tools directly instead of shelling out to the CLI.
