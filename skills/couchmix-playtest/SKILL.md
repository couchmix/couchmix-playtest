---
name: couchmix-playtest
description: Play any Couchmix game persistently, as a stubborn player would, and report bad graphics, broken UI, nonsensical dialogue or missions, soft-locks, and balance problems, plus clips for a person to judge for fun. Use for a full game, any number of levels, specific rooms, missions, bosses, modes or mechanics, or a general build check. Works on any game with a couchmix.json or a .tar.gz cart, native or web, with no setup.
---

# Couchmix playtest

You play a real game with a virtual controller. It stays frozen while you think. Your job is to get as far as a determined player would, look hard at what you see, and report only what holds up.

Prefer the `couchmix-playtest` MCP tools for live play. Use absolute paths. The CLI examples below run from `/home/criccomini/Code/couchmix-playtest` with `./playtest`. Flags, MCP arguments and controller syntax are in [references/live-tools.md](references/live-tools.md). What to look for is in [references/critique-lenses.md](references/critique-lenses.md).

## Choose the scope the person asked for

Interpret ordinary language, including game-specific names. Select the scope when creating the campaign. A free-form `--goal` alone does not set completion rules. Use it to preserve extra constraints, such as "as Barb" or "in reverse order".

| Request | Flags on `./playtest campaign init <game>` |
| --- | --- |
| General playtest with no specified extent | Default chapter campaign |
| Entire game, every world, 100%, all content | `--scope full` |
| One level or the first three levels | `--count 1` or `--count 3` |
| Level 3 specifically | `--level 3` |
| Levels 1, 4 and 5 and room 7 | `--levels 1 4 5 --room 7` |
| Mission X and mission "Bring It Home" | `--mission X --mission "Bring It Home"` |
| Five races | `--count 5 --unit race` |
| Check the shop and fight the ice boss as Barb | `--focus "Buy and equip an item" --focus "Fight the ice boss as Barb"` |

Each selector creates a required target. For a whole named area or a range, enumerate its actual units from the game. For a request about only part of a level, use a specific `--focus`. Follow the user's order if given. Otherwise a count means distinct units in game order. Use the game's labels for numbered requests. Record how you resolved ambiguity. Never substitute an easier target.

When asked to continue, use `./playtest campaign next <camp>` first. To extend an existing run to the entire game, use `campaign expand <camp>` once. Keep its saves, observations, review history and attempts. Map previously reached content too, using its existing evidence. For a new request with a different scope start a separate campaign unless the user wants a continuation.

## Rules

1. **Play blind.** Until the critique phase, don't open the game's source, text, docs or tuning files. You only know what the screen shows.
2. **Don't change the game.** Its repository is read-only. Everything you make stays in the campaign folder.
3. **Keep going.** Deaths, repeated screens, a chapter clear, the first ending and context handoffs are reasons to check the remaining work. Run `campaign next` after every milestone. Keep playing in the same task without asking whether to continue. Finish only when `campaign gate` reports done or the user stops you, a real limit is reached or all remaining paths are demonstrably blocked.
4. **Inspect each decision.** Look at the inline picture before choosing the next move. If the client only shows text, open the returned screen or sheet once. Never repeat an input to recover a missing preview. Never describe an unseen screen.
5. **Report gaps.** For a hard stop, save progress, record the exact obstacle and next tactic, use `campaign end-early <camp> --reason "..."` and render a partial report. Keep every unplayed request visible.

## 1. Play

```bash
./playtest campaign init <game> [scope flags above]
./playtest campaign resume <camp>
```

Open the returned picture and work through `campaign goal <camp> list`. Close G01 at the start of actual play, or at the first live interaction for a focus-only check. Follow the matching rule below.

- **Chapter** — add at least two game-specific goals, such as the first boss and a second mode.
- **Targets** — take the shortest legitimate route to the requested content. Use level select, unlocked saves or play the prerequisites. Distinguish access play from testing. For each target, investigate the interaction, hazards, feedback and recovery that matter there. Record a concrete observation in `goal close ... reached --reason "..." --at session:frame`. Levels and missions need a recorded win or final score at the cited frame. For counted rooms or other units include `--challenge "actual name"`. For a room, enter it and exercise its interactions. For a custom test, demonstrate the requested behavior. Skip unrelated chapter goals, blanket story and visual checks, and unrelated clips. Get a second opinion on every claim.
- **Full** — follow [the full-game procedure](references/full-game.md). Add individual goals as you discover content. Keep extending the route beyond each unlock, through endings, side paths and postgame. Cross-check what you might have missed before declaring completion.

### Choose the pace

- Prefer MCP `live_act`. For instance, pass `{"session":"/absolute/path/to/session","commands":["ls-right:30","ls-right+a:18"],"stage":"play"}`. Inspect the returned image directly. Skip a separate file read when the preview is sufficient.
- When your harness allows it, use a fast vision model or low reasoning effort for familiar navigation and routine retries. Respect any model or effort the user specified. Keep one player in charge of the controller. If routing is unavailable, keep the current model and routine decisions brief.
- Switch to a strong vision model with high effort for unfamiliar mechanics, precise combat, repeated failures, unclear results, the Look and Story passes and the independent skeptical review. Inspect original screens, crops and motion strips for evidence. Use the 960×540 coordinate system for crops and HUD watches, even when the preview is 640×360.

### Play deliberately

- Tag every action with `--stage menu`, `play`, `combat`, `dialogue` or `result`. The report shows how much of your time was really play.
- Find the health, lives or timer display and watch it: `live watch <session> hp=40,15,110,40:darker`. An action then stops as soon as that box changes, so you can send long moves and several commands at once. Make the box tight around the part that changes. `:darker` ignores health you gain; leave it off if losses don't darken the display. If it keeps stopping for nothing, raise the limit (`hp=40,15,110,40@0.3:darker`) or clear it. Tag menu moves `--stage menu` to disable persistent HUD watches for them.
- Start with short moves. Stream three to six familiar commands at once when the path is safe. The game runs at 1× without pauses inside a batch. The last picture is exact. Earlier numbered images are labeled film samples and can predate the input. Use `each: true` (`--each`) for an exact picture after every command, or one move at a time if the next choice depends on the screen.
- For slow travel, optionally set `stop_on_change: true` to catch a transition or large popup and `stop_on_stall: true` to stop on a nearly motionless screen while steering. Both default off. Animation can fool them. Keep batches short near hazards and rely on the HUD and direct observation in action games. Check `watch_event` and `dropped_commands`, then plan again from the returned picture.
- When stuck, look at the last few screens before acting: `live strip <session> --from A --to B`. Then change one thing: timing, route, tool, character. Use `live probe` for controls you haven't tried.
- Keep notes for your future self: `campaign note <camp> --control "rb=swap weapon" --lead "fence at the dock flickers" --note "crane drops every 3s"`.
- At a lasting unlock or before taking a detour, reach an in-game save, `live stop <session>` and `campaign checkpoint <camp> <name> --note "where to resume, unlocks, next tactic"`. Use `campaign resume <camp>` to reattach or follow the saved progress. Verify it on screen. A snapshot might contain settings alone. A branch with `branch_reference` ends at an intermediate input whose exact original screen is unknown. If a game lacks saves, stay live and use replay when needed. Check for drift.
- For a locked or stubborn goal, inspect the approach and failure frames, vary timing and route, change character or equipment, seek a missing unlock, then branch from a safe save. After exhausting blind options, move to critique for clues and return to live play. Use `campaign route <camp> defer G08 --note "take upper door with key"` to work another reachable target first. Return to deferred goals with the next tactic. Never grind unchanged inputs indefinitely.

Use an exact screen for goal results whenever possible. A film sample can show something visible during a move. A prior image cannot prove what the move did.

**Record every real try** at a level, race, boss or puzzle, won or lost, as you go:

```bash
./playtest campaign attempt <camp> add "1-1 Grand Theft Hammock" --outcome loss --session cold-start \
  --from 18 --to 64 --approach "run and jump, no weapon" --variant character=Barb --cause "crane hook"
```

Close goals with the frame that shows it: `campaign goal <camp> close G02 reached --at cold-start:142`. A goal the game doesn't have is `not-applicable` with a reason. A goal you can't beat is `blocked`, after three recorded losses in at least two genuinely different ways. A second agent checks these claims against the pictures. A blocked target still prevents completion in full and targeted runs. Keep trying after the third loss. Leave a locked request open if you cannot reach it.

## 2. Look

Do this during play when something catches your eye, and again on purpose at the end. For chapter and full runs, cover menus, HUD, world, motion, overlays, endings and words. For targeted runs, inspect relevant surfaces in the requested area.

```bash
./playtest live strip <session> --from 40 --to 46 --out <camp>/evidence/slam-strip.png   # motion
./playtest live sheet <session> --novel --out <camp>/evidence/places.png                 # places
./playtest live crop <session>/screens/045.jpg 100 350 560 520 --out <camp>/evidence/hud.png
./playtest campaign look <camp> motion --at cold-start:40 --image evidence/slam-strip.png \
  --note "Fist passes through the crate at +0.4s. Landing dust starts before contact."
```

Write what you actually saw, including what's fine. "Looks good" is not a look.

## 3. Read

```bash
./playtest campaign note <camp> --phase critique
./playtest campaign story <camp> extract
./playtest campaign story <camp> read
./playtest campaign story <camp> read --note "T0031 thanks you for a key you never get"
```

You may open the source now. Read the text in batches as a story: does each line make sense at the moment it appears, does each mission say what to do and does that work, do names agree, do prompts match a controller? Mark lines you met in play with `story saw`. After a handoff, use `story <camp> read --repeat` to recover a pending batch. Read every extracted batch for a full run. Only a chapter run may stop after the first chapter with `story stop --reason`. A targeted run only needs the text relevant to its targets. Some text lives where the extractor can't see it, such as pictures, audio, comments beside voice takes, or compiled files. Say so if it matters.

## 4. Report

**Findings** are problems, one each. They start unconfirmed.

```bash
./playtest campaign finding <camp> add --title "Weapon crate shows through the boss's fist" \
  --category graphics --severity minor --summary "..." --impact "..." --fix "..." \
  --session boss --frames 19 21 --evidence evidence/slam-strip.png --repro "ls-right:30" "x:10:15"
```

- Before you call something a trap or a block, try to get out of it, and say how many presses that took.
- Balance needs `--claim`. `difficulty` needs three fair recorded tries at the `--challenge`. `structure` covers a tactic that always wins, a useless pickup, or an economy that breaks. Don't file a difficulty opinion under another category.
- Cite script lines with `--lines T0031`. Something you only read is reported as not seen in play.

**Moments** are clips for a person to judge. You can't certify fun. When relevant, pick three to six stretches, both the ones that seem best and the ones that drag, and ask one plain question about each:

```bash
./playtest campaign moment <camp> add "Riding the boss's arm" --guess delight --session boss \
  --from 15 --to 21 --why "The slam turns into a ramp" --question "Would you do this again?"
```

## 5. Get a second opinion

`campaign review <camp> packet` writes a file with your claims and evidence, without your severity. Give that file's path to a **different agent**: another model if you can, otherwise a fresh subagent. Tell it only to read the packet, open the pictures, and submit its verdicts. Don't argue your case. Don't submit verdicts yourself under another name.

The reviewer's severity is the one reported. If a verdict is `unclear`, get better evidence and make a new packet. If you edit a finding, it needs review again. If you have no way to reach a second agent, end early and say so.

## 6. Finish

```bash
./playtest campaign gate <camp>
./playtest campaign note <camp> --phase done
./playtest campaign report <camp>
```

Tell the person, in this order: how far you got and what stopped you, the confirmed problems with the worst first, what you couldn't assess, and where to open the report. Mention clips in `index.html` only if you saved some. The page saves their answers to a file. Load it with `campaign moment <camp> import answers.json` and render the report again.
