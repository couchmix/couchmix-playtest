---
name: couchmix-playtest
description: Play any Couchmix game persistently, as a stubborn player would, and report bad graphics, broken UI, nonsensical dialogue or missions, soft-locks, and balance problems, plus clips for a person to judge for fun. Use to playtest a game, explore it deeply, or check a build. Works on any game with a couchmix.json or a .tar.gz cart, native or web, with no setup.
---

# Couchmix playtest

You play a real game with a virtual controller. It stays frozen while you think. Your job is to get as far as a determined player would, look hard at what you see, and report only what holds up.

Run everything from `/home/criccomini/Code/couchmix-playtest` with `./playtest`. Flags and controller syntax are in [references/live-tools.md](references/live-tools.md). What to look for is in [references/critique-lenses.md](references/critique-lenses.md).

If a campaign already exists, start with `./playtest campaign next <camp>`. It tells you where things stand and what to do next. Run it again whenever you lose track.

## Rules

1. **Play blind.** Until the critique phase, don't open the game's source, text, docs or tuning files. You only know what the screen shows.
2. **Don't change the game.** Its repository is read-only. Everything you make stays in the campaign folder.
3. **Keep going.** Dying, getting lost or finding a bug isn't a reason to stop. Note it and play on. You're finished when `campaign gate` is empty.
4. **Open the pictures.** Read the screenshot after every action. Never describe a screen you haven't opened.
5. **Say what you don't know.** `campaign end-early --reason` is an honest ending. Inventing evidence isn't.

## 1. Play

```bash
./playtest campaign init <game>
./playtest live start <game> --campaign <camp> --name cold-start
```

Get into real play, then work through the goals (`campaign goal <camp> list`). As soon as you see how the game is organized, add at least two goals of your own that name real things in it, such as its first boss, a second mode, or a mission it advertises.

How to play well:

- Tag every action with `--stage menu`, `play`, `combat`, `dialogue` or `result`. The report shows how much of your time was really play.
- Find the health, lives or timer display and watch it: `live watch <session> hp=40,15,110,40:darker`. An action then stops as soon as that box changes, so you can send long moves and several commands at once. Make the box tight around the part that changes. `:darker` ignores health you gain; leave it off if losses don't darken the display. If it keeps stopping for nothing, raise the limit (`hp=40,15,110,40@0.3:darker`) or clear it. Tag menu moves `--stage menu`, which turns watches off for them.
- Start with short moves. Once you know how far a jump or a turn goes, send three to six commands per call.
- When stuck, look at the last few screens before acting: `live strip <session> --from A --to B`. Then change one thing: timing, route, tool, character. Use `live probe` for controls you haven't tried.
- Keep notes for your future self: `campaign note <camp> --control "rb=swap weapon" --lead "fence at the dock flickers" --note "crane drops every 3s"`.
- Stop a session with `live stop`. Go on from its save with `live start ... --save-from <session>`. Prefer that to `--replay-from`, which replays your inputs in real time and can drift. If `branch_drift` appears, look before you trust the state.

**Record every real try** at a level, race, boss or puzzle, won or lost, as you go:

```bash
./playtest campaign attempt <camp> add "1-1 Grand Theft Hammock" --outcome loss --session cold-start \
  --from 18 --to 64 --approach "run and jump, no weapon" --variant character=Barb --cause "crane hook"
```

Close goals with the frame that shows it: `campaign goal <camp> close G02 reached --at cold-start:142`. A goal the game doesn't have is `not-applicable` with a reason. A goal you can't beat is `blocked`, after three recorded losses in at least two genuinely different ways. A second agent checks these claims against the pictures.

## 2. Look

Do this during play when something catches your eye, and again on purpose at the end. Cover each surface: menus, hud, world, motion, overlays, endings, words.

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

You may open the source now. Read the text in batches as a story: does each line make sense at the moment it appears, does each mission say what to do and does that work, do names agree, do prompts match a controller? Mark lines you met in play with `story saw`. If the text is huge, read what the first chapter uses, then `story stop --reason`. Some text lives where the extractor can't see it, such as pictures, audio, comments beside voice takes, or compiled files. Say so if it matters.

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

**Moments** are clips for a person to judge. You can't certify fun. Pick three to six stretches, both the ones that seem best and the ones that drag, and ask one plain question about each:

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

Tell the person, in this order: how far you got and what stopped you, the confirmed problems with the worst first, what you couldn't assess, and that clips are waiting for them in `index.html`. The page saves their answers to a file. Load it with `campaign moment <camp> import answers.json` and render the report again.
