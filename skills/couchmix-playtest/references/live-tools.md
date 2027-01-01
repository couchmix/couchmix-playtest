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

Full is the default. Any selector implies Targeted. If you specify `--scope targeted` explicitly, supply at least one selector. Use a separate `--target` for each broad request. Use `--focus` for a specific check.

```bash
./playtest campaign init <game> [--out <dir>] [--goal "..."] [--build] [--game <slug>] [--scope full|targeted] [--players 2]
# --level also accepts --levels 1,4,5. Room, mission, focus and target repeat.
./playtest campaign init <game> --levels 1 4 5 --room 7 --mission "The Crossing" --focus "Try the ferry"
./playtest campaign init <game> --count 3 [--unit level]
./playtest campaign init <game> --target "Every boss" --target "Crafting"
./playtest campaign expand <camp>                    # extend an existing run to Full
./playtest campaign resume <camp> [--save-from <name> | --fresh] [--players p1,guest] [--resolution 540p|1080p]
./playtest campaign checkpoint <camp> <name> --note "Where to continue"
./playtest campaign route <camp> add main|side|mode|choice|system|ending "name" ["another"] [--after G09] [--within G02]
./playtest campaign route <camp> defer G09 --note "retry plan"
./playtest campaign route <camp> audit --at session:frame --reason "how checked" [--absent "choice=only one car"]
./playtest campaign next <camp>                     # where things stand, what to do next
./playtest campaign gate <camp>                     # what still stops it from being done
./playtest campaign end-early <camp> --reason "..."
./playtest campaign report <camp>                   # summary.md and index.html
./playtest campaign coverage <camp>

./playtest campaign note <camp> [--phase deep-explore|critique|confirm|done] [--control "rb=swap weapon"] \
  [--explored "..."] [--lead "..."] [--close-lead L01 tested --lead-note "..."] [--note "..."]

./playtest campaign goal <camp> list
./playtest campaign route <camp> add main "Beat the tower boss"  # add --within for a request
./playtest campaign goal <camp> close G02 reached --at session:frame [--at session:frame] --reason "..." [--challenge "..."]
./playtest campaign goal <camp> close G05 not-applicable --reason "..." [--at session:frame]
./playtest campaign goal <camp> close G03 blocked --challenge "1-4" --reason "..."  # repeated losses, still due
./playtest campaign goal <camp> close G03 blocked --finding F01 --reason "..."  # game defect, needs review
./playtest campaign goal <camp> reopen G02

./playtest campaign attempt <camp> add "<challenge>" --outcome win|loss|score|abandoned \
  --session <name> --from <frame> --to <frame> --approach "..." [--variant character=Scout] \
  [--cause "..."] [--hits N] [--score N] [--from-start]
./playtest campaign attempt <camp> list             # win rates and what is or isn't assessed
./playtest campaign attempt <camp> remove A03 --reason "..."

./playtest campaign stress <camp> add lazy --attempt A01 --what "..." --result "..."
./playtest campaign stress <camp> add shortcut --session <name> --from 2 --to 7 --what "..." --result "..."
./playtest campaign stress <camp> add progression --attempt A02 --attempt A03 \
  --setup "Starter" --setup "Upgraded" --what "..." --result "..."
./playtest campaign stress <camp> absent <axis> --reason "..."
./playtest campaign stress <camp> list
./playtest campaign stress <camp> remove S01 --reason "..."

./playtest campaign look <camp> menus|hud|world|motion|overlays|endings|words --note "..." \
  --at session:frame [--image evidence/x.png] [--absent]

./playtest campaign story <camp> extract|status|read [--note "..."] [--path src/levels]
./playtest campaign story <camp> read --repeat      # recover a pending batch after a handoff
./playtest campaign story <camp> saw T0012 --session <name> --frame <n>
./playtest campaign story <camp> stop --reason "..." [--note "..." | --exclude-pending]

./playtest campaign finding <camp> add --title ... --category ... --severity ... --summary ... \
  [--impact ...] [--fix ...] [--session <name> --frames 5 6] [--evidence <file>...] [--repro <inputs>...] \
  [--source path:line] [--lines T0012] [--claim difficulty|structure|dominant] [--challenge "..."] [--approach "..."]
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

In Targeted, use `--within` to attach a discovery to a requested goal. You may omit it for a single request. A broad `--target` needs at least one reached discovery. Close children before the request. Use `--after` for a route prerequisite. Keep access moves separate with `--stage access`. See the [route examples](full-game.md).

Both scopes require a visual `campaign look`, an [audio check](#audio-clips) when captured, resolved leads, a route audit with live evidence, and independent review. For Targeted, explain in `--reason` how you checked the requested content for omissions and what relevant visuals, motion and text you inspected. When extracting text, use `story <camp> read --path PATH` for the relevant sections. Acknowledge a filtered batch with `read --note "..."` to stay on that path or add `--path NEXT` to switch files. When `path_done` is true you can select another file. Use `story <camp> stop --reason "..."` if only unrelated text remains. For a pending batch, add `--note` to record what you read or `--exclude-pending` to leave those unrelated lines unread. Full requires all seven visual surfaces, all extracted text, and an audit explanation with `--absent` for each missing route kind.

Finding categories are `graphics`, `ui`, `dialogue`, `mission`, `balance`, `feel` and `crash`. Severities are `blocker`, `major`, `minor` and `polish`. For balance, see [stress checks and the three-try rule](adversarial.md). A finding's `--approach` applies only to `--claim dominant`.

`--session` takes the name under `<camp>/sessions/`. In attempts, moments and strips, `--from` is the frame before the first move and `--to` is the frame that shows the result. A bonus room played inside a level is its own attempt under its own name, and may lie inside the level's.

Screens are numbered with at least three digits (`007.jpg`, `1000.jpg`), so sort them by number.

## Unattended campaigns

`campaign autopilot` runs only from the CLI. Start it from outside the game with a playable target and `--out <new-camp>`. Add any scope selectors above. Use `--dry-run` to check the plan before running providers. It makes no model calls.

- The player starts blind. The driver checks play and impressions after each slice, stops that campaign's live sessions and hands off the notebook. A cold watcher receives only numbered film clips and a rubric. The driver discloses a failed calibration and skips the film pass. Watch leads can trigger one follow-up before critique.
- Critique opens only when the ordinary campaign rules permit. A separate reviewer checks evidence through a pinned MCP server. Unfinished goals, missing evidence or an unclear verdict can trigger one repair and another review. Human votes stay outside this workflow.
- Run difficulty measurements separately after unattended play so a slice timeout cannot interrupt a batch of replays.
- Use `--player-runner` and `--reviewer-runner` with `claude`, `agy` or `cmd`. The watcher accepts `agy`, `cmd` or `none`. Set model names with `--player-model`, `--reviewer-model` or `--watcher-model`. Each process starts fresh. The default runners require a local login and send evidence to the configured providers.
- For a trusted wrapper, set the matching `--player-cmd`, `--reviewer-cmd` or `--watcher-cmd` to a quoted command using absolute paths. The driver splits arguments without a shell and sends the prompt on stdin. An actor gets a temporary `PLAYTEST_MCP_CONFIG` path. The viewer works in its private directory and writes `observations.json`. Wrappers run with your account's access. They must enforce their own tool restrictions.
- Keep `--state-dir` private, outside games and campaign directories. By default it is `<camp>.autopilot`. It stores `autopilot.json`, tool telemetry and stage logs. Resume an interrupted stage with the original target and output plus `--resume`. Omit selectors or repeat the original request. The driver remembers runner choices and budgets. Supply trusted wrapper commands again. Increase limits to extend the remaining budget. A partial report returns exit status 1. After the final review, use `campaign next` to continue any remaining work manually.

## First impressions

Choose a meaningful uncertainty, such as whether a price button opens details or spends currency immediately. Predict from the last exact screen of a running session **before the next input**. Try the interaction using the cues the game gave you. Resolve the returned ID once, citing a later live frame with its own picture. Complete this sequence before trying a wider `live probe`. Skip routine prompts.

```bash
./playtest campaign impression <camp> expect --at run:12 --subject "Arrow beside the price" \
  --expect "A opens a list of upgrades"
./playtest live act <camp>/sessions/run a:6:20 --stage menu
./playtest campaign impression <camp> observe I01 --at run:13 --clarity surprising \
  --saw "The purchase was immediate" --note "No confirmation appeared"
./playtest campaign impression <camp> list
```

Choose `clear`, `surprising` or `unclear`. If the result depends on restarting, use a session started after the prediction. New Full campaigns need an original prediction before critique. Returning to an earlier phase never restores blind play.

For a high-value clarity check, branch from a named save on the build under test. Give a **fresh-context subagent** only the campaign and branch paths, current screen and a neutral task. Keep notes, earlier predictions, source and expected answers out of its context. Let it alone drive that branch for 2–3 minutes. Have it add `--fresh-eyes observer-2` to `campaign impression <camp> expect`, act, then use `campaign impression <camp> observe` normally. The observer's check stays separate from the original player's prediction.

## Named saves and reproduction

```bash
./playtest campaign snapshot <camp> dock --session session-01 --note "Before boarding the boat"
./playtest campaign snapshot <camp>                     # list names, notes, screens and parents
./playtest campaign branch <camp> dock [--count 2] [--resolution 540p|1080p]
./playtest campaign reproduce <camp> F01 [--target /path/to/updated.tar.gz]
./playtest campaign reproduce <camp> --session session-02 --from 6 --to 12 [--box 40 15 110 40]
```

- Save inside the game first. A snapshot **stops** the chosen session to flush the game's files. It stores the last screen and private copies of `/save` and any `/shared` data. Use a new name starting with a letter or digit, up to 80 characters using letters, digits, hyphens, underscores and dots. Existing names stay intact. Verify the restored progress in the game.
- Branches boot in parallel when requested. Each entry in `branches` gives its own `session` and `screen`. The inline preview is for the first branch. Inspect the others before choosing moves. Use `live act` and `live stop` on each path. Pin a stopped session with `campaign checkpoint` to make it the preferred continuation.
- For balance trials, record the variants on the same challenge with `campaign attempt <camp> add ... --variant character=NAME`. Declare `--from-start` only for a complete live try with evidence of the start. A partial try from a snapshot stays assisted.
- Reproduction accepts a finding with recorded frames or a session range. Pick the nearest meaningful save **before recording** the issue. The player must rebuild the state from the session's initial save. For frames 6–12, inputs 1–6 set up the check and 7–12 are tested. A whole session recorded from cold boot still needs its original prefix. Use `--snapshot NAME` to deliberately override the initial save. Never substitute the final save of a session for its starting state.
- Supply `--target` for a repository or updated cart with the same game slug, or `--dir` for a different unpacked build. Inspect `sheet` and `diagnostics`. A screen match, watch event, and runtime error are separate observations. Check the full-size pictures when the affected area is small. For a divergent starting screen or interrupted replay, correct the route before evaluating a fix. Legacy sessions may lack per-move errors or watch settings.
- MCP equivalents are `campaign_snapshot` with `campaign` alone to list, or with `name`, `session` and `note` to capture, `campaign_branch` with `campaign`, `name` and optional `count`, `players` and `resolution`, and `campaign_reproduce` with `campaign` plus `finding` or `session`, `from` and `to`. Optional reproduction arguments are `snapshot`, `target`, `build_dir` and `box`.

## Inspection at 1080p

New sessions default to 960×540. For materials, shadows, seams and small split-screen text, use `--resolution 1080p` on `live start`, `campaign resume` or `campaign branch`. MCP `live_start` and `campaign_branch` take `"resolution":"1080p"`. Resume can reattach to a matching session. Replays inherit the recorded resolution by default.

```bash
./playtest campaign branch <camp> dock --resolution 1080p
./playtest live status <session>
./playtest live watch <session> meter=1450,45,1580,75
./playtest live act <session> ls-right:24:18 --stage play --burst 6
./playtest live crop <session>/screens/001.jpg 960 0 1920 540 --scale 1 --out <camp>/evidence/top-right.png
```

Measure `left,top,right,bottom` on the exact saved screen. At 1080p, frozen screenshots and burst frames are 1920×1080. Watches and reproduction boxes use those coordinates. Film and intermediate film samples stay 960×540. Use the actual source image dimensions for `live crop`.

## Replay timing

Engine monotonic clocks pause between turns. Compare each action’s `virtual_ms` with its nominal duration in milliseconds (`1000 × ticks added / 60`). Check `runtime.virtual_clock` for stop timeouts. Wall timers, display cadence and random events can still cause replay drift. For a comparison, use `--no-virtual-clock` on any launch command or `no_virtual_clock` on the corresponding MCP tool. Stop a running session before switching modes.

## Execution timing margin

Choose a win in a stopped live session, ideally recorded just after restoring a nearby named save. Use the original build. Find the rectangle around the victory banner or another **distinct, stable result** in the final picture. Read its left, top, right and bottom edges in the session's native resolution. For a 1080p session, double coordinates measured on a 540p film sample. Avoid a static border, score counter, camera view or animated timer.

```bash
./playtest campaign difficulty <camp> run --attempt A01 --success-box 340 60 612 126
./playtest campaign difficulty <camp> run --session run --from 6 --to 12 \
  --success-box 340 60 612 126 --window 8 10 --mode release \
  --loss-box hp=40,15,110,40:darker --baseline 6 --ladder 2 4 6 --trials 6
./playtest campaign difficulty <camp> list
./playtest campaign difficulty <camp> remove D01 --reason "The signal also appears on a draw"
./playtest campaign report <camp>
```

The first frame is the boundary before play. In the second example, inputs 1–6 set up the attempt, 7–12 play it and only releases in inputs 9–10 shift. Each shift is relative to the recorded tick. The default `--mode both` shifts presses and releases. Use `press` or `release` to isolate one. Adding a jump while running keeps the direction held. A simultaneous button swap or change in stick pressure moves as one transition only in `both` mode.

The first selected press can move earlier into neutral time left by the preceding command in the same uninterrupted attempt. At the start of the attempt or immediately after a pause, it can only move later. The window ends on the original tick, so a release there can only move earlier. Controls shared with the next input stay held. Tight windows can therefore limit the shifts or leave an entire trial unchanged. The tool checks the prefix through the start of the window against `--max-prefix-seconds 30`. Prefer recording a shorter route to using `--allow-long-prefix`.

Check the estimated duration on stderr. Defaults run **41 fresh games** with audio capture and live watches off. The first replay does nothing throughout the attempt. If it still matches the success box, choose a more specific box. The rest mix ten exact replays with ten trials each at ±2, ±4 and ±6 ticks. One tick is 1/60 second. Use at least five baselines. Keep `--workers 1` to limit contention. The default `--seed 42` reproduces the perturbations. The game itself can still vary.

Success requires the box to match the final reference within 3% mean absolute RGB error, sampled during the last second of the attempt and `--grace-seconds 3` of neutral input. The pre-attempt picture never counts. A match says only that the signal appeared. Inspect the 95% Wilson intervals, unchanged inputs and contention counts. Slow display intervals, pause timeouts or missing timing data can confound the results. A 30 FPS cap or a static screen can also trigger a contention flag. Below 80% exact wins, the study is flagged non-deterministic. Shorten the route or choose a clearer signal before interpreting the effect of timing.

Use repeatable `--loss-box name=L,T,R,B[@threshold][:darker]` for a visible health or life change. Without one, the tool compares the failed runs with the winners, using only trials where inputs changed. A hotspot is an observed difference at film resolution, which may be later than the mistake. If no comparison is supported, there may be no image. Inspect `difficulty/D01/trials.json` and any `hotspots.png` in the same folder. Use `--keep-runs` to retain the raw replays and film. Removing a study hides it and retains the record and reason. MCP `campaign_command` takes the same arguments starting at `difficulty`.

## Audio clips

Each session tries to capture game audio privately. To disable capture, add `--no-audio` to `live start`, `campaign resume`, `campaign branch`, `campaign reproduce`, `run`, `replay` or `sweep`. Stop a recording session before switching modes. MCP `live_start`, `campaign_branch` and `campaign_reproduce` accept `"no_audio":true`.

Export a WAV during play or after stopping. Give frame numbers around the event. The clip spans the game ticks between them and excludes time frozen between inputs.

```bash
./playtest live audio <session> --from 12 --to 18 --out <camp>/evidence/clip.wav
```

MCP `live_audio` accepts `{"session":"/path/to/camp/sessions/run","from":12,"to":18,"out_path":"/path/to/camp/evidence/clip.wav"}`. Open the file at the returned `audio` path to listen.

After `live stop`, check `runtime.audio.captured` in the session's `trace.json`. If true, record [what the listener heard](critique-lenses.md#4-audio). Cite a WAV or an MP4 with sound inside the campaign. Alternatively, cite a live frame from the captured session with `--at run:18`. Replace this example with the listener's actual observation.

```bash
./playtest campaign look <camp> audio --clip evidence/clip.wav --note "At 2s the chime masks the last spoken word"
```

If audio was captured but nobody listened, give only the deferral flag and an honest reason. Omit `--at` and `--clip`.

```bash
./playtest campaign look <camp> audio --unassessed-listener --note "No audio-capable listener was available"
```

Never use `--absent` for audio. If no finished session captured sound, skip the audio entry.

## Voting on moments

Use the CLI to give a person a private reel of a single campaign's moments. Open the printed URL on the same machine. Optionally include `--by "Name"` to set a single viewer. Each vote saves immediately and updates both reports. The same person can revise an answer. A `fun` vote puts that clip in **What to Protect**.

```bash
./playtest campaign reel <camp>
./playtest campaign reel <camp> --export-mp4 <camp>/highlights.mp4
```

The link grants access to the clips and voting until you stop the command with Ctrl+C. Keep it private. Only when asked to serve another device on a trusted local network, add `--lan --host <local-ipv4>` with the host machine's LAN address. The connection uses plain HTTP.

The MP4 option exports the questions and clips without starting a server. It also works through `campaign_command`. For offline voting, open `index.html`, save `answers.json`, run `campaign moment <camp> import answers.json` and render `campaign report <camp>` again. The updated page reveals the agent's guesses on answered clips.

## Independent film watch

After blind play, choose a different model or a fresh agent with **native video and audio**. Calibrate a new viewer or sampling setting first.

```bash
./playtest campaign watch canary <external-test-dir>
./playtest campaign watch <camp> prepare [--session S ...] [--chunk-seconds 90] [--overlap 5] [--out-dir <external-dir>]
```

Give the viewer only the canary's `packet.md` and MP4. Keep the command's `truth` private. Check that the viewer independently locates both the two-frame HUD change and the 0.4-second audio gap. If it misses either, retry at a higher sampling rate or with another viewer. Disclose any unassessed footage or sound.

Use a fresh context for the real pass. `prepare` exports overlapping clips from finished sessions, skipping replayed prefixes. Use the default temporary directory or a new or empty directory **outside the campaign**. Give the viewer only `packet.md` and the numbered MP4s. Keep the session names, timeline, notes, source and findings private. Ask it to watch with sound at **2 fps or higher**, revisit suspect spans at **12 fps** and full resolution, and describe only what it sees and hears. Controller inputs are invisible.

Have the viewer return one `observations.json` array following the packet. Use clip filenames and seconds from each clip's start. An empty array means a completed pass with nothing to flag. Submit the whole file once using the returned pass ID and the actual viewer's identity.

```bash
./playtest campaign watch <camp> submit W01 --watcher "<name>" --relation other-model --file observations.json  # or fresh-agent
./playtest campaign watch <camp> list
./playtest campaign watch <camp> resolve WO01 --status filed --finding F09
./playtest campaign watch <camp> resolve WO02 --status clipped --moment M07
./playtest campaign watch <camp> resolve WO03 --status duplicate --of F03    # or an existing moment ID
./playtest campaign watch <camp> resolve WO04 --status dismissed --reason "..."
```

Each observation starts open. Use the session film time and inspect 1–2 seconds on either side. Frame IDs identify overlapping moves. During a long hold, the screenshot may come much later. Check the original footage and any strips or WAVs in `<camp>/watch/W01/evidence/`. A `near_pause` tag flags possible recording seams. Compare `nearby` findings and moments before calling anything a duplicate. Verify a problem in play and file it with evidence, or clip a highlight, before linking the ID. Explain dismissals so the skeptical reviewer can check them. The pass and its open observations are advisory and never block the audit or gate.

## Prefer inline MCP images for live play

Use the `couchmix-playtest` stdio server (`/home/criccomini/Code/couchmix-playtest/playtest mcp`). Pass absolute paths. For `campaign_init`, singular `target` identifies the game. Omit selectors for Full. Targeted accepts arrays of strings in `levels`, `rooms`, `missions`, `focus` and `targets`, plus an integer `count` with optional singular `unit`. Explicit `scope` values are `full` and `targeted`.

Example `campaign_init` arguments for two broad requests

```json
{"target":"/path/to/game","directory":"/path/to/camp","targets":["Every boss","Crafting"]}
```

Prefer `campaign_next` and `campaign_resume` with `{"campaign":"/path/to/camp"}`. The first includes the gate and the second includes the opening picture. Use `campaign_impression`, `campaign_goal` and `campaign_attempt` with the same campaign and an `action`. Use `campaign_look` with `surface`, `note` and evidence. The first cited picture appears inline.

For remaining actions, pass the words after `campaign` to `campaign_command`. Put the absolute campaign path before the action, as in `{"args":["stress","/path/to/camp","list"]}` or `{"args":["route","/path/to/camp","add","main","Forest boss","--within","G02"]}`.

With a pinned server, use only its existing campaign and recorded build. Use session names in campaign calls and absolute session paths in live calls. Omit `out_path` for generated previews or choose a new file under `<camp>/evidence/`. The blind player hands off before critique or story inspection. Players can request a review packet. A reviewer may inspect the campaign and evidence, list pending reviews with `review <camp> list` and submit verdicts. Reviewer previews are temporary, so omit `out_path`. Human votes stay outside MCP.

`live_start`, `live_act`, `live_probe`, `live_strip`, `live_sheet` and `live_crop` return text JSON first and a JPEG image alongside it. Resume also includes a picture when it has a screen. Routine previews fit 640×360. Sheets, strips and crops fit 2048×2048. Inspect that picture in the same turn. For a missing preview, a text-only client or fine detail, open the path in the JSON. Never resend an input just to see its result.

Example `live_act` arguments for a known safe corridor

```json
{"session":"/path/to/camp/sessions/cold-start","commands":["ls-right:72","ls-up:45"],"stage":"play","stop_on_change":true,"stop_on_stall":true}
```

- Commands stream at 1×. Each executed command gets a frame ID, tick count and verified controller state. The final `screen` is a frozen capture at session resolution. The 12 fps film preserves motion. For exact screenshots after every command, set `each` to true. The inline reply then shows the sheet. A probe also returns its sheet. With `burst` alone, the motion strip appears inline.
- For an intermediate `steps` entry, `sample.tick` is when the camera sampled the screen. The step's `ticks` is when the input ended. If `sample.step` differs from `frame_id`, that image is from before the command. Use a frozen capture to check an outcome. `live_strip`, attempts and moments use the input boundaries. An attempt must end on a frame with its own picture. A replay preserves the original pauses. A branch ending on a sample has a `branch_reference` because drift cannot be measured against an exact picture.
- `stop_on_change` and `stop_on_stall` apply only to this call, including menus. A substantial jump that settles can trigger `screen-change`. About a second of nearly stationary video during continuous directional input can trigger `stall`. Both default off. Small prompts, slow fades and animated walls can evade detection. These hints are best for quiet stretches. Use short observed moves in combat.
- When any watch trips, inspect `watch_event`, the shortened `input`, and the unsent `dropped_commands`. Reassess before sending more. Map preview coordinates to the original image before setting boxes or crops.

## Live Session Commands

Use `--players` on campaign init, resume, branch or live start. Pass a number or an ordered profile list for games with profiles. MCP takes the same `players` field. A replay inherits its original players. For joint moves and coverage checks see [multiplayer](multiplayer.md).

```bash
./playtest live start <target> --campaign <camp> --name duo --players 2
./playtest live probe <session> --pad 2 --controls a start
./playtest live act <session> all=a:6:20
./playtest live act <session> p1=ls-left+x,p2=ls-right+a:30 --stage play
```

```bash
# Start a fresh live session inside a campaign (game stays frozen between calls!)
./playtest live start <target> --campaign <camp> --name cold-start

# Replay 1..N from the original starting save. Add --save-from DIR to override it.
./playtest live start <target> --campaign <camp> --name branch-alt \
  --replay-from <camp>/sessions/cold-start --until 8

# Carry forward save data from an earlier stopped session
./playtest live start <target> --campaign <camp> --name continue-save \
  --save-from <camp>/sessions/cold-start

# Keep access play separate. Switch stages as soon as the requested test begins.
./playtest live act <session> "ls-right:48" --note "Reach the mission entrance" --stage access
./playtest live act <session> "ls-right:48" --note "Move toward purple door" --stage play --burst 5
./playtest live act <session> "a:5:45" "a:5:45" --note "Advance dialogue" --stage dialogue

# Stop this batch early if the scene changes or movement appears blocked
./playtest live act <session> "ls-right:72" "ls-up:45" --stage play --stop-on-change --stop-on-stall

# Freeze after each command and return one sheet with all the exact images
./playtest live act <session> "ls-right:40" "ls-right+a:20" "x:8:12" --stage play --each

# After testing taught controls, probe the rest (stops on first transition unless --all is passed)
./playtest live probe <session>
./playtest live probe <session> --controls a b x y rb lb rt lt --all
./playtest live probe <session> --stage access --controls a start   # prerequisites only

# End an action early when a box changes. Measure in session pixels, e.g. 960×540 at 540p.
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
