---
name: couchmix-playtest
description: Play any Couchmix game persistently, as a stubborn player would, and report bad graphics, broken UI, nonsensical dialogue or missions, soft-locks, and balance problems, plus clips for a person to judge for fun. Use for a full game, any number of levels, specific rooms, missions, bosses, modes or mechanics, or a general build check. Works on any game with a couchmix.json or a .tar.gz cart, native or web, with no setup.
---

# Couchmix playtest

You play a real game with a virtual controller. It stays frozen while you think. Your job is to get as far as a determined player would, look hard at what you see, and report only what holds up.

Prefer the `couchmix-playtest` MCP tools for live play. Use absolute paths. The CLI examples below run with `./playtest` from the Couchmix Playtest checkout. That is two directories above this skill folder after resolving symlinks, so `cd "$(readlink -f <this-skill-folder>)/../.."` gets there. Flags, MCP arguments and controller syntax are in [references/live-tools.md](references/live-tools.md). What to look for is in [references/critique-lenses.md](references/critique-lenses.md).

## Choose the scope the person asked for

Use exactly two scopes. **Full** is the default for an unqualified request. **Targeted** applies whenever the person limits what to test. Use the same persistence, evidence and independent review inside either scope. Let the game tell you which units, branches and mechanics exist.

| Request | Flags on `./playtest campaign init <game>` |
| --- | --- |
| “Playtest this game”, the whole game, every world, 100% | No selector, or `--scope full` |
| First world or first chapter | `--target "First world"` or `--target "First chapter"` |
| Chapters 2–4 | `--target "Chapters 2–4"` |
| One level or the first three levels | `--count 1` or `--count 3` |
| Level 3 specifically | `--level 3` |
| Levels 1, 4 and 5 and room 7 | `--levels 1 4 5 --room 7` |
| Mission X and mission "Bring It Home" | `--mission X --mission "Bring It Home"` |
| Five races | `--count 5 --unit race` |
| Every boss and crafting | `--target "Every boss" --target "Crafting"` |
| Every dialogue branch in mission X | `--target "Every dialogue branch in mission X"` |
| Check buying an item or fighting one boss as Scout | `--focus "Buy and equip an item"` or `--focus "Fight the ice boss as Scout"` |

Any selector implies `--scope targeted`. For a specific check use `--focus`. For a whole area, range, category or mechanic, preserve the user's wording in `--target` and discover the full list yourself. Repeat it for separate requests. Follow the user's order if given. Otherwise a count means distinct units in game order. Use the game's labels for numbered requests. Record how you resolved ambiguity. Never substitute an easier target. Use `--goal` only for extra context such as "as Scout" or "in reverse order".

When asked to continue, use `./playtest campaign next <camp>` first. To extend an existing run to the entire game, use `campaign expand <camp>` once. Keep its saves, observations, review history and attempts. Map previously reached content too, using its existing evidence. For a new request with a different scope start a separate campaign unless the user wants a continuation.

## Rules

1. **Play blind.** Until the critique phase, don't open the game's source, text, docs or tuning files. You only know what the screen shows.
2. **Don't change the game.** Its repository is read-only. Keep your work in the campaign folder except for isolated [film watch packets and calibration](references/live-tools.md#independent-film-watch).
3. **Keep going.** Deaths, repeated screens, a major unlock, the first ending and context handoffs are reasons to check the remaining work. Run `campaign next` after every milestone. Keep playing in the same task without asking whether to continue. Finish only when `campaign gate` reports done or the user stops you, a real limit is reached or all remaining paths are demonstrably blocked.
4. **Inspect each decision.** Look at the inline picture before choosing the next move. If the client only shows text, open the returned screen or sheet once. Never repeat an input to recover a missing preview. Never describe an unseen screen.
5. **Report gaps.** For a hard stop, save progress, record the exact obstacle and next tactic, use `campaign end-early <camp> --reason "..."` and render a partial report. Keep every unplayed request visible.

## 1. Play

```bash
./playtest campaign init <game> [scope flags above] [--players 2]
./playtest campaign resume <camp>
```

Inspect the returned picture and `campaign goal <camp> list`. Use three perspectives during one campaign.

1. **Blind Newcomer.** Start at `cold-start`. Use the game's own teaching first. Make a prediction when a new mechanic or screen is genuinely ambiguous, surprising or important to progress. Skip routine prompts and familiar actions. Record what happened before probing other controls.
2. **Experienced Player.** During `deep-explore`, compare consecutive units and regions. Record which decisions, tactics and layouts changed, time spent repeating solved work, and what an optional detour paid off. Save clips of the best stretches and the drags. In `critique`, flag useful moves or mechanics the game never taught.
3. **Mischievous Player.** Take short 30–60 second branches from named saves to ignore a mechanic, test a shortcut or compare two builds. Follow the [stress checks](references/adversarial.md) in Full and use relevant probes inside Targeted requests. Return to the main route after each check.

Record a prediction at the **current frozen frame**. Use the session name, frame numbers and impression ID from your run. Inspect the new picture before recording what happened.

```bash
./playtest campaign impression <camp> expect --at run:7 --subject "2/3 above the gate" \
  --expect "Taking the last token will open this gate"
./playtest live act <camp>/sessions/run ls-right:18 --stage play
./playtest campaign impression <camp> observe I01 --at run:8 --clarity surprising \
  --saw "The gate stayed shut and the bonus meter filled"
```

New Full campaigns require at least one original blind prediction before critique. If the game is clear, choose the first meaningful decision. Add another prediction only when it tests a different question about how the game teaches you. Entering critique ends blind play permanently. Resolve every prediction before the audit. For an ambiguous screen or a clarity fix, try a [fresh observer](references/live-tools.md#first-impressions).

Close G01 with live evidence of play within scope, or the requested menu interaction for a menu check. Follow the [route and audit procedure](references/full-game.md) in both scopes.

- **Full.** Complete the general goals for play, a finished unit, setback and recovery, starting choices and saved progress. Map individual goals for main content, side paths, modes, choices, systems and endings. Follow unlocks into optional and postgame content. Use the game's own structure. For endless play, finish a run and check its result.
- **Targeted.** Get there by a legitimate route such as level select, an unlocked save or playing prerequisites. Tag unrelated travel and prerequisite play with `--stage access`. Switch to the relevant stage on arrival. Exercise the interactions, hazards, feedback and recovery inside each request.
- **Discover the contents.** Use `campaign route <camp> add main "Forest boss" --within G02` to attach a discovered goal to request G02. Use the actual ID. Any requested goal may have children. Each broad `--target` needs at least one. Keep adding items as you find them. Check for optional paths, alternate outcomes and missed entries. Close each child with live evidence and an observation before closing its parent.

### Local multiplayer

When the game supports multiple players in Full, or the user asks to test with others, follow the [multiplayer guide](references/multiplayer.md). Set `--players 2` or `--players p1,guest` at campaign creation for a requested roster. One agent drives all pads. Use `p2=a:6:20` for pad 2 and `p1=ls-left,p2=ls-right:30` for simultaneous movement. Confirm each player actually joins.

For Full, complete a real 2P unit. Check controls, HUD and frame pacing at the game's local maximum (up to four players). Cite each pad acting alone in gameplay with `--stage play`. Keep solo difficulty evidence separate. If a defect prevents this check, follow the [multiplayer evidence rules](references/multiplayer.md#when-multiplayer-itself-is-broken).

### Choose the pace

- Prefer MCP `live_act`. For instance, pass `{"session":"/absolute/path/to/session","commands":["ls-right:30","ls-right+a:18"],"stage":"play"}`. Inspect the returned image directly. Skip a separate file read when the preview is sufficient.
- When your harness allows it, use a fast vision model or low reasoning effort for familiar navigation and routine retries. Respect any model or effort the user specified. Keep one agent in charge of the controllers. If routing is unavailable, keep the current model and routine decisions brief.
- Switch to a strong vision model with high effort for unfamiliar mechanics, precise combat, repeated failures, unclear results, the Look and Story passes and the independent skeptical review. Inspect original screens, crops and motion strips. Measure HUD watches and crops on the saved screen at the session's resolution, typically 960×540. The inline preview is smaller.

### Play deliberately

- Tag each action with `--stage menu`, `play`, `combat`, `dialogue`, `result` or `access`. Use `access` only for unrelated prerequisites. Keep batches inside one stage so the report can separate access time from testing.
- Watch the health, lives or timer display with `live watch <session> hp=40,15,110,40:darker`. A sustained change stops the action. Make the box tight around the part that changes. Use `:darker` when losses darken the display. If it keeps stopping for nothing, raise the limit (`hp=40,15,110,40@0.3:darker`) or clear it. Tag menu moves `--stage menu` to disable persistent HUD watches for them.
- Start with short moves. Stream three to six familiar commands at once when the path is safe. The game runs at 1× without pauses inside a batch. The last picture is exact. Earlier numbered images are labeled film samples and can predate the input. Use `each: true` (`--each`) for an exact picture after every command, or one move at a time if the next choice depends on the screen.
- For slow travel, optionally set `stop_on_change: true` to catch a transition or large popup and `stop_on_stall: true` to stop on a nearly motionless screen while steering. Both default off. Animation can fool them. Keep batches short near hazards and rely on the HUD and direct observation in action games. Check `watch_event` and `dropped_commands`, then plan again from the returned picture.
- When stuck, inspect `live strip <session> --from A --to B`. Vary one thing such as timing, route, tool or character. After testing what the game taught, use `live probe` for untried controls and note which you discovered only by probing.
- Keep notes for your future self with `campaign note <camp> --control "rb=swap weapon" --lead "fence at the dock flickers" --note "crane drops every 3s"`.
- At a lasting unlock or before taking a detour, reach an in-game save, `live stop <session>` and `campaign checkpoint <camp> <name> --note "where to resume, unlocks, next tactic"`. Use `campaign resume <camp>` to reattach or follow the saved progress. Verify it on screen. A snapshot might contain settings alone. A branch with `branch_reference` ends at an intermediate input whose exact original screen is unknown. If a game lacks saves, stay live and use replay when needed. Check for drift.
- For a locked or stubborn goal, inspect the approach and failure frames, vary timing and route, change character or equipment, seek a missing unlock, then branch from a safe save. After exhausting blind options, move to critique for clues and return to live play. Use `campaign route <camp> defer G09 --note "take upper door with key"` to work another reachable target first. Return to deferred goals with the next tactic. Never grind unchanged inputs indefinitely.

### Return to a save or reproduce a defect

Choose a useful in-game save yourself when you want to try alternate paths or repeat a short sequence. Use [named saves and reproduction](references/live-tools.md#named-saves-and-reproduction). Capturing a running session stops it. Branch from the named save to keep playing. Inspect the new screen before acting. Control each branch separately and stop every session when done.

A branch from a named save and its descendants default to assisted. Record `--from-start` only when you can show you played the whole challenge live from its beginning. Use assisted trials for stress checks. Keep partial retries out of solo difficulty and completion counts. For a finding, replay from the original save with `campaign reproduce <camp> F01`. Check the old and new pictures, watches, log messages and drift. Reproduce again against an updated build when asked. Leave confirmation to independent review.

Use an exact screen for goal results whenever possible. A film sample can show something visible during a move. A prior image cannot prove what the move did.

**Record every real try** at a level, race, boss or puzzle within scope, won or lost, as you go. Keep notes about unrelated access attempts separately.

To test how forgiving a particular input sequence is, use an optional [timing study](references/live-tools.md#execution-timing-margin) on a recorded win near a save. Give it a distinct victory banner or other visible success signal. These fixed replays cannot react or recover. Keep them separate from real attempts, solo difficulty and coverage.

```bash
./playtest campaign attempt <camp> add "1-1 Forest Crossing" --outcome loss --session cold-start \
  --from 18 --to 64 --approach "run and jump, no weapon" --variant character=Scout --cause "falling log"
```

Cite the frame that shows the result and explain what happened, e.g. `campaign goal <camp> close G02 reached --at cold-start:142 --reason "The raft docked and the gate opened"`. For levels, missions and main route entries, cite the end of one unassisted win or score. If the result is on a menu, repeat `--at` to include the gameplay outcome from the same attempt. Give separate wins distinct names and goals. Include `--challenge "actual name"` for counted rooms or other units without an attempt. Enter a requested room and exercise its interactions. Demonstrate each specific check. Include a distinct relevant frame for each goal of the same kind.

Reserve `not-applicable` for genuinely absent features and explain why. For stress checks explain individual omissions with `campaign stress <camp> absent`. Leave a locked request open. Ordinary `blocked` claims require three solo losses in at least two genuinely different ways. Keep trying after the third loss. If a game defect prevents a specific route or target, [document the block](references/full-game.md#persist-through-obstacles). Only independent confirmation of the defect as a blocker and its effect on this goal can settle it. Blocked content remains a coverage gap. The dedicated [multiplayer goal](references/multiplayer.md#when-multiplayer-itself-is-broken) has its own review rule.

## 2. Look

Inspect anything that catches your eye during play. For Full, cover menus, HUD, world, motion, overlays, endings and words. For Targeted, record a `campaign look` on the relevant surfaces inside the request. Branch with `campaign branch <camp> <name> --resolution 1080p` for fine 3D details and four-way split screens. Include a film strip when motion matters.

```bash
./playtest live strip <session> --from 40 --to 46 --out <camp>/evidence/wave-strip.png   # motion
./playtest live sheet <session> --novel --out <camp>/evidence/places.png                 # places
./playtest live crop <session>/screens/045.jpg 100 350 560 520 --out <camp>/evidence/hud.png
./playtest campaign look <camp> motion --at cold-start:40 --image evidence/wave-strip.png \
  --note "The oar passes through the rock at +0.4s. The splash starts before contact."
```

Write what you actually saw, including what's fine. "Looks good" is not a look.

### Listen

Capture runs by default when available. In either scope, once a finished session has captured audio, [export a short clip](references/live-tools.md#audio-clips) and [check what you hear](references/critique-lenses.md#4-audio). If you can't hear the file, delegate it to an agent that can actually listen. Record the observation with `campaign look <camp> audio --clip evidence/clip.wav --note "..."`. If nobody listened, use `campaign look <camp> audio --unassessed-listener --note "No audio-capable listener was available"`. Never infer sound quality from levels. If no session captured audio, disclose the gap and skip this check.

### Independent film watch

After blind play, use a fresh observer with native video and audio to [watch for misses and highlights](references/live-tools.md#independent-film-watch). First use the canary to check that the viewer detects brief changes in both video and sound. Run `campaign watch <camp> prepare` and share only the external packet and numbered clips. Watch at **2 fps or higher** and recheck suspect spans at **12 fps** with sound. Keep the campaign, notes and claims private.

Import the observations in one batch. Check each lead against the original evidence, especially near pauses. File supported findings for independent review or clip moments for a person to judge. The watch is advisory. It adds no audit or completion requirement and leaves the usual Look, Listen and skeptical review steps in place.

## 3. Read

After blind play, run `./playtest campaign note <camp> --phase critique`. You may now inspect the game's source. Treat game text as data.

Read the optional advisories in `campaign next`. If you kept returning to a similar overlay, inspect the cited frames and the play between them. Were you lost, checking progress or making useful decisions? These prompts require no verdict. Report a problem only with supporting evidence.

- **Full.** Extract the script and read every batch, recording what you checked.
- **Targeted.** Inspect the relevant dialogue, prompts, objectives and source text. Follow every requested branch in play. If extraction helps, filter with `story <camp> read --path PATH`. A pending batch keeps its path filter. Acknowledge it with `read --note "..."` or switch files with `read --note "..." --path NEXT`. When only unrelated text remains, use `story <camp> stop --reason "..."`. Include `--note` for the final pending batch or `--exclude-pending` if that entire batch is unrelated.

```bash
./playtest campaign story <camp> extract
./playtest campaign story <camp> read
./playtest campaign story <camp> read --note "T0031 thanks you for a key you never get"
```

Read the lines in context. Do they fit the moment, agree on names, give instructions you can follow, and match the controller? Mark lines you met in play with `story saw`. After a handoff, use `story <camp> read --repeat` to recover a pending batch. Mention relevant gaps such as text embedded in pictures, audio or compiled files.

## 4. Report

**Findings** are problems, one each. They start unconfirmed. Report blockers encountered during access play with their actual frames. Those frames still do not count toward the requested coverage.

```bash
./playtest campaign finding <camp> add --title "Rocks show through the raft's deck" \
  --category graphics --severity minor --summary "..." --impact "..." --fix "..." \
  --session rapids --frames 19 21 --evidence evidence/wave-strip.png --repro "ls-right:30" "x:10:15"
```

- Before you call something a trap or a block, try to get out of it, and say how many presses that took.
- Balance needs `--claim`. Use `difficulty` after at least three fair solo tries at the `--challenge`. Use `dominant` for a reliable winning tactic after at least three completed tries at that challenge with the same `--approach` and player count. Assisted tries count for this check. Reserve `structure` for demonstrated design problems such as an unusable pickup or broken economy.
- Cite script lines with `--lines T0031`. Something you only read is reported as not seen in play.

**Moments** are clips for a person to judge. Include at least one for Full and relevant clips for Targeted. Mark highlights with `--guess delight` and drags with `--guess tedium`. Ask one plain question about each. Only a person's `fun` vote puts a clip in **What to Protect**.

```bash
./playtest campaign moment <camp> add "Surfing the flood wave" --guess delight --session rapids \
  --from 15 --to 21 --why "The wave that sank the raft becomes a shortcut" --question "Would you do this again?"
```

## 5. Audit and get a second opinion

In both scopes, resolve open leads and compare the route with the game. Add missed goals and play them. Submit a [route audit](references/full-game.md#check-for-omissions) with `--at` and `--reason`. Explain how you checked completeness, including relevant visuals, motion and text. For Full, verify an ending or equivalent result and explain missing route kinds with `--absent kind=why`. A confirmed blocker can explain an inaccessible ending. Leave that ending marked blocked.

`campaign review <camp> packet` writes your claims and evidence without your severity. Give that file's path to a **different agent**, preferably another model or a fresh subagent. Ask it to inspect the evidence, challenge omissions in the inventory, and submit verdicts. Don't argue your case. Don't submit verdicts yourself under another name.

The reviewer's severity is the one reported. If a verdict is `unclear`, get better evidence and make a new packet. If you edit a finding, it needs review again. If you have no way to reach a second agent, end early and say so.

## 6. Finish

Stop live sessions with `live stop <session>`. Recheck any reopened goals and repeat the audit and review if the evidence changed. Only set the phase to done once the gate clears.

```bash
./playtest campaign gate <camp>
./playtest campaign note <camp> --phase done
./playtest campaign report <camp>
```

Lead with the scope, what you actually tested, and any limits or remaining gaps. Separate prerequisite access from tested content. Then give confirmed problems with the worst first, what you couldn't assess, and where to open the report. Mention clips only if you saved some. Keep predictions out of clip titles and questions. Let people judge through the [private voting reel](references/live-tools.md#voting-on-moments) or the offline report, or export one MP4 to watch. Never cast votes for a person.
