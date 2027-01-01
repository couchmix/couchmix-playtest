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

## Campaign commands

```bash
./playtest campaign init <game> [--out <dir>] [--goal "..."] [--build] [--game <slug>] [--scope chapter|full|targets]
# Selectors imply targets. --level also accepts --levels 1,4,5. Room, mission and focus repeat.
./playtest campaign init <game> --levels 1 4 5 --room 7 --mission "The Crossing" --focus "Try the ferry"
./playtest campaign init <game> --count 3 [--unit level]
./playtest campaign expand <camp>                    # extend a chapter or targeted run to the full game
./playtest campaign resume <camp> [--save-from <name> | --fresh]
./playtest campaign checkpoint <camp> <name> --note "Where to continue"
./playtest campaign route <camp> add main|side|mode|choice|system|ending "name" ["another"] [--after G08]
./playtest campaign route <camp> defer G08 --note "retry plan"
./playtest campaign route <camp> audit --at session:frame --reason "how checked" [--absent "choice=only one car"]
./playtest campaign next <camp>                     # where things stand, what to do next
./playtest campaign gate <camp>                     # what still stops it from being done
./playtest campaign end-early <camp> --reason "..."
./playtest campaign report <camp>                   # summary.md and index.html
./playtest campaign coverage <camp>

./playtest campaign note <camp> [--phase deep-explore|critique|confirm|done] [--control "rb=swap weapon"] \
  [--explored "..."] [--lead "..."] [--close-lead L01 tested --lead-note "..."] [--note "..."]

./playtest campaign goal <camp> list
./playtest campaign goal <camp> add "Beat Smokestack"
./playtest campaign goal <camp> close G02 reached --at session:frame [--at session:frame] [--reason "..."] [--challenge "..."]
./playtest campaign goal <camp> close G05 not-applicable --reason "..."
./playtest campaign goal <camp> close G03 blocked --challenge "1-4" --reason "..."
./playtest campaign goal <camp> reopen G02

./playtest campaign attempt <camp> add "<challenge>" --outcome win|loss|score|abandoned \
  --session <name> --from <frame> --to <frame> --approach "..." [--variant character=Barb] \
  [--cause "..."] [--hits N] [--score N] [--from-start]
./playtest campaign attempt <camp> list             # win rates and what is or isn't assessed
./playtest campaign attempt <camp> remove A03 --reason "..."

./playtest campaign look <camp> menus|hud|world|motion|overlays|endings|words --note "..." \
  --at session:frame [--image evidence/x.png] [--absent]

./playtest campaign story <camp> extract|status|read [--note "..."] [--path src/levels]
./playtest campaign story <camp> read --repeat      # recover a pending batch after a handoff
./playtest campaign story <camp> saw T0012 --session <name> --frame <n>
./playtest campaign story <camp> stop --reason "..."

./playtest campaign finding <camp> add --title ... --category ... --severity ... --summary ... \
  [--impact ...] [--fix ...] [--session <name> --frames 5 6] [--evidence <file>...] [--repro <inputs>...] \
  [--source path:line] [--lines T0012] [--claim difficulty|structure --challenge "..."]
./playtest campaign finding <camp> update F01 [--status dropped] [--summary "..."] [any flag from add] \
  [--drop-evidence sessions/a/screens/004.jpg]   # after a reviewer calls part of it wrong
./playtest campaign finding <camp> list

./playtest campaign moment <camp> add "<title>" --guess delight|tedium|unsure --session <name> \
  --from <frame> --to <frame> --why "..." --question "..."      # up to 45 seconds
./playtest campaign moment <camp> import answers.json

./playtest campaign review <camp> packet
./playtest campaign review <camp> submit F01 --reviewer <name> --relation other-model|fresh-agent|self \
  --verdict upheld|overstated|refuted|unclear [--severity minor] --checked "..." --reason "..."
```

Categories: `graphics`, `ui`, `dialogue`, `mission`, `balance`, `feel`, `crash`.
Severities: `blocker`, `major`, `minor`, `polish`.

`--session` takes the name under `<camp>/sessions/`. In attempts, moments and strips, `--from` is the frame before the first move and `--to` is the frame that shows the result. A bonus room played inside a level is its own attempt under its own name, and may lie inside the level's.

Screens are numbered with at least three digits (`007.jpg`, `1000.jpg`), so sort them by number.

## Prefer inline MCP images for live play

Use the `couchmix-playtest` stdio server (`/home/criccomini/Code/couchmix-playtest/playtest mcp`). Pass absolute paths so the working directory of the MCP client does not matter. Use `campaign_init` with `scope`, arrays `levels`, `rooms`, `missions`, `focus`, integer `count` and singular `unit`. For other campaign commands pass the CLI words to `campaign_command`, for example `{"args":["resume","/path/to/camp"]}`.

`live_start`, `live_act`, `live_probe`, `live_strip`, `live_sheet` and `live_crop` return text JSON first and a JPEG image alongside it. Resume also includes a picture when it has a screen. Routine previews fit 640×360. Sheets, strips and crops fit 2048×2048. Inspect that picture in the same turn. For a missing preview, a text-only client or fine detail, open the path in the JSON. Never resend an input just to see its result.

Example `live_act` arguments for a known safe corridor

```json
{"session":"/path/to/camp/sessions/cold-start","commands":["ls-right:72","ls-up:45"],"stage":"play","stop_on_change":true,"stop_on_stall":true}
```

- Commands stream at 1×. Each executed command gets a frame ID, tick count and verified controller state. The final `screen` is a full 960×540 frozen capture on disk. The 12 fps film preserves motion. For exact screenshots after every command, set `each` to true. The inline reply then shows the sheet. A probe also returns its sheet.
- For an intermediate `steps` entry, `sample.tick` is when the camera sampled the screen. The step's `ticks` is when the input ended. If `sample.step` differs from `frame_id`, that image is from before the command. Use a frozen capture to check an outcome. `live_strip`, attempts and moments use the input boundaries. A replay preserves the original pauses. A branch ending on a sample has a `branch_reference` because drift cannot be measured against an exact picture.
- `stop_on_change` and `stop_on_stall` apply only to this call, including menus. A substantial jump that settles can trigger `screen-change`. About a second of nearly stationary video during continuous directional input can trigger `stall`. Both default off. Small prompts, slow fades and animated walls can evade detection. These hints are best for quiet stretches. Use short observed moves in combat.
- When any watch trips, inspect `watch_event`, the shortened `input`, and the unsent `dropped_commands`. Reassess before sending more. Map preview coordinates to the original 960×540 image before setting boxes or crops.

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

# Stop this batch early if the scene changes or movement appears blocked
./playtest live act <session> "ls-right:72" "ls-up:45" --stage play --stop-on-change --stop-on-stall

# Freeze after each command and return one sheet with all the exact images
./playtest live act <session> "ls-right:40" "ls-right+a:20" "x:8:12" --stage play --each

# Probe untried controls (auto-stops on first screen transition unless --all is passed)
./playtest live probe <session>
./playtest live probe <session> --controls a b x y rb lb rt lt --all

# End an action early when a box on screen changes (960x540 coordinates), such as health.
# The reply then has watch_event and dropped_commands. Boxes stay set until --clear.
# :darker or :brighter only counts changes that way, so :darker ignores a heart you gain.
# After it stops a move, a box rests for 45 ticks while the display settles. A second loss within
# that time isn't reported. HUD boxes are ignored for commands sent with --stage menu.
./playtest live watch <session> hp=40,15,110,40:darker [timer=430,10,530,40@0.3]
./playtest live watch <session> --clear

# See motion: film from frame A to frame B on one PNG (running or stopped sessions)
./playtest live strip <session> --from 40 --to 46 [--count 12] [--out <camp>/evidence/x-strip.png]

# Check status or stop cleanly (captures wlproxy FPS, exports save-snapshot, renders report.html)
./playtest live status <session>
./playtest live stop <session>

# Visual inspection helpers (work on running or stopped sessions)
./playtest live sheet <session> --novel --out <camp>/evidence/novel.png
./playtest live sheet <session> --frames 0 4 8 12 --columns 2 --out <camp>/evidence/compare.png
./playtest live crop <session>/screens/005.jpg 100 350 560 520 --scale 2 --out <camp>/evidence/hud-crop.png

# Controlled 1-variable confirmation experiment (from any stopped session)
./playtest sweep <session> --move 7 --commands "rb:6:24" "x:6:24" "wait:30" --out <camp>/experiments/stand
```
