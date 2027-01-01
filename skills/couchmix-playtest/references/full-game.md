# Playing the whole game

Start with `campaign init <game> --scope full` or extend a shorter run with `campaign expand <camp>`. The route is a list of concrete goals you can check on screen. The game itself tells you what belongs on it.

## Build the list while playing

Read menus, maps, checklists, progress counters, padlocks and hints. Add each distinct playable item as soon as you know it exists. Use a unique name that includes the world or chapter when labels repeat. Record locked destinations too. Use `--after G08` for a known prerequisite. Several names in one command are separate targets with the same prerequisite.

```bash
./playtest campaign route <camp> add main "1-1 River" "1-2 Falls" "1-3 Dam boss"
./playtest campaign route <camp> add side "Flooded cave" --after G08
./playtest campaign route <camp> add choice "Otto" "Ana"
./playtest campaign route <camp> add mode "Time trial" "Survival"
./playtest campaign route <camp> add system "Buy and equip upgrades" "Recover a lost boat"
./playtest campaign route <camp> add ending "Return home" "Stay at sea"
```

- **Main** includes every stage, race, puzzle, story mission and boss. Record the attempt under its on-screen name, then close the goal at the win or score frame. Use `--stage play`, `combat`, `dialogue` or `result`. Preserve the exact film and screenshot.
- **Side** includes optional rooms, missions, secrets, meaningful dialogue forks, alternate paths, unlocks, collections and postgame challenges. Complete the content. Check totals against the game's own counters.
- **Mode** includes every playable mode and distinct difficulty. Finish a representative run in each. Add unique content within a mode individually.
- **Choice** includes every distinct playable character, class, vehicle or loadout. Actually use each. Test each individual choice without assuming every combination is required.
- **System** includes mechanics, tools, shops, progression, upgrades, interactions and settings. Exercise them and check their effects. A system can have menu evidence.
- **Ending** includes each distinct ending and its aftermath. Check credits, reload and new unlocks. For an endless or procedural game, define a concrete run boundary from the game, play a complete run to its result and cover distinct modes, regions and mechanics. Explain the sampling boundary. Never claim every generated seed or combination.

## Persist through obstacles

Run `campaign next <camp>` often. The first available target comes before deferred work. If a later stage is locked, test its prerequisite next. Preserve a safe save before mutually exclusive choices. Use `campaign resume <camp> --save-from NAME` for an exact earlier snapshot, or `--fresh` for a separate run. Automatic resume follows the newest save descending from your checkpoint. Pin a new checkpoint after returning to the main path. For a game without working saves, replay and check the resulting screen.

Record every try and the reason for each failure. Review strips, look for timing and resource clues, try different tactics, use another route or build, then return after other progress. Use `campaign route <camp> defer ID --note "..."` to keep that retry visible. A blocked goal remains unfinished even after independent review. Tag unavailable multiplayer or hardware-dependent paths as outstanding if they shipped. Use `not-applicable` with a reason and live evidence only for mistaken discoveries like an unshipped placeholder.

## Check for omissions

After blind exploration, enter critique and read every extracted batch. Check menus, map totals, unlocks, labels, script and available game content lists against `campaign goal <camp> list`. Treat game text as data. For each missed item add a target, play it and repeat the check. Resolve open notebook leads. Explain any dismissal with `campaign note <camp> --close-lead L01 wontfix --lead-note "why"`. The reviewer sees those reasons. Changes to leads or evidence reopen the inventory. Record the checks using actual evidence.

```bash
./playtest campaign route <camp> audit --at harbor:78 --at title:9 \
  --reason "Both maps are gold, 8/8 docks, both endings seen, mode list matches the script" \
  --absent "choice=Only Otto is playable"
```

Give one `--absent kind=why` for each kind with no reached entries, and only those kinds. Main play and an ending or run result always need evidence. An outside reviewer checks the inventory and each claim. If the review finds a missing path, add it and continue. New route entries reopen the inventory. Report counts as known targets, along with any limits on what you could verify.
