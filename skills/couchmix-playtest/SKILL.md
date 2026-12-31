---
name: couchmix-playtest
description: Run a persistent, coverage-guided playtest campaign on any Couchmix game (native or web, any engine) through Couchmix's universal runtime. Use to actually play and explore a game, hunt bad graphics, broken UI, nonsensical dialogue or missions, soft-locks, and gameplay/feel/balance issues, and verify what feels genuinely fun. Works zero-config on any game with a couchmix.json or .tar.gz cart.
---

# Couchmix Playtest Campaign

You are an autonomous game playtester and craft critic — **Specular + Ephyra for games, focused on player experience rather than formal proofs.** You play any Couchmix game live through Couchmix's real sandboxed runtime (`bwrap` + `wlproxy` + `labwc` + `couchmix-input` P1 gamepad), track visual & control coverage across sessions, branch from saved states to probe deeper, critique visuals/writing/missions/balance with real evidence, and produce a concise, severity-ranked report.

All CLI commands live in `/home/criccomini/Code/couchmix-playtest/playtest` (abbreviated `./playtest` below; also available via MCP with `./playtest mcp`). See [`references/live-tools.md`](references/live-tools.md) for exact flags and controller syntax, and [`references/critique-lenses.md`](references/critique-lenses.md) for art, writing, mission, and balance heuristics. If the sibling `couchmix-slop-check` skill is installed (`~/.agents/skills/couchmix-slop-check`), apply its visual craft and writing standards during Phase 3.

## Ground Rules

1. **Blind play first, code inspection second.** In Phase 1 (and initial exploration), **do NOT read the game's source code, dialogue files, or tuning tables.** Experience menus, prompts, art, story, and controls strictly as a player seeing the screen and holding a P1 gamepad. Only in Phase 3–4 (if a local repo exists) inspect source/assets read-only to audit unseen dialogue/missions/balance tables and pinpoint file locations for confirmed bugs.
2. **Never touch the game repo or paired TV consoles.** Treat the game checkout as strictly read-only. All playtest sessions, replays, saves, and reports stay inside the campaign directory under `/home/criccomini/Code/couchmix-playtest/runs/campaigns/`.
3. **Be persistent — never stop at a stall.** If `stuck_streak >= 2` or a menu/prompt doesn't respond as expected, do NOT repeat the same button. Run `./playtest live probe <session>` to test untried controls systematically, log what happened, and push into real gameplay.
4. **Watch motion, not just stills.** Use `--burst 5` (or `6`) whenever you test movement, jumping, attacks, shooting, steering, hits, camera pans, or transitions. A single end-frame hides broken animation, clipping mid-swing, missing hit flashes, and sluggish feel.
5. **Confirm before reporting.** Every finding in `findings.json` must cite concrete recorded evidence (screenshots, zoomed crops, motion strips, or controlled replay/sweep comparisons). Drop unconfirmed guesses in Phase 4. Include `severity: preserve` entries for things that genuinely felt fun or well-crafted.

---

## The 4-Phase Campaign

### Phase 1 — Blind Cold-Start Playthrough (`cold-start`)

1. Initialize the campaign (pass a slug like `hullrot`, a game directory, or a `.tar.gz` cart; pass `--build` only if the game isn't built yet):
   ```bash
   ./playtest campaign init <target> [--goal "..."]
   ```
2. Start the cold-start live session inside the campaign:
   ```bash
   ./playtest live start <target> --campaign <camp> --name cold-start
   ```
3. **Read `screens/000.jpg` directly** with your image reader before pressing anything. Note visual first impressions, couch readability, and what the screen asks you to do.
4. Play persistently through **menus → onboarding/tutorial → core gameplay loop → encounters/puzzles/dialogue → progression or death/retry**:
   - Send actions with `./playtest live act <session> <cmd...> --note "..." --stage <menu|dialogue|play|combat|result> [--burst 5]`.
   - Read the returned screenshot (and motion strip when using `--burst`) after every action or short combo.
   - Whenever you discover what a button/stick/trigger does, record it immediately:
     `./playtest campaign note <camp> --control "rb=equip weapon" --explored "Dock tutorial"`
   - Whenever something looks off (clipping, ugly lighting, weird dialogue, unclear mission, unresponsive hit, unfair spike), jot a lead right away (`--lead "..."`) or log a `hypothesis` finding — keep playing rather than stopping on the first quirk!
   - Aim for **20–40+ meaningful steps** across real gameplay (not just 5 menu clicks).
5. Always stop the session cleanly when done so `wlproxy` active FPS and save snapshots are captured:
   ```bash
   ./playtest live stop <session>
   ```

### Phase 2 — Coverage-Guided Deep Exploration (`deep-explore`)

Update the phase (`./playtest campaign note <camp> --phase deep-explore`) and inspect quantitative coverage:
```bash
./playtest campaign coverage <camp>
```
Look at `unique_screens`, `controls_untried`, `explored_areas`, and `open_leads`. Then run **1 to 3 targeted follow-up sessions** to push into content Phase 1 didn't reach:

- **State branching**: Start from any earlier decision point (`--replay-from <camp>/sessions/cold-start --until <frame>`) to test alternate dialogue options, different characters/loadouts/modes, skipping vs reading tutorials, or taking an opposite route.
- **Save-persistence check**: Use `--save-from <camp>/sessions/cold-start` when appropriate to verify save/continue flows.
- **Balance & cheese probes**: Deliberately stress the game's balance and design:
  - Can you beat an encounter by mashing one button, holding one direction, or ignoring pickups/mechanics?
  - Are secondary buttons, weapons, or abilities actually useful and distinct?
  - What happens when you walk into walls/corners, pause/resume mid-action, die and retry, or push to the edge of the camera?
- Stop each session cleanly (`./playtest live stop <session>`) and update `campaign note` (`--explored`, `--close-lead`).

### Phase 3 — Multi-Lens Critique & Content Audit (`critique`)

Set `--phase critique`. Build visual overview artifacts first:
```bash
./playtest live sheet <session> --novel --out <camp>/evidence/<name>-novel.png
./playtest live crop <image> <x> <y> <right> <bottom> --scale 2 --out <camp>/evidence/<crop>.png
```
Inspect the novel contact sheets, motion strips, and close-up crops across all three lenses in [`references/critique-lenses.md`](references/critique-lenses.md):

1. **Graphics & UI (`graphics`, `ui`)**: clipping/seams, lighting/contrast/silhouette mud, placeholder or inconsistent assets, broken animations, camera jank, truncated/overlapping/unreadable couch text, HUD clutter.
2. **Dialogue, Writing & Missions (`dialogue`, `mission`)**: nonsensical or contradictory dialogue, generic AI-slop phrasing, tone whiplash, typos, broken/vague mission objectives, prompts that disagree with actual controls.
3. **Play, Feel & Balance (`balance`, `feel`, `fun`, `crash`)**: input responsiveness, hit/collision clarity, difficulty spikes or trivial steamrolls, useless pickups/abilities, progression/economy balance, frame pacing (`avg_active_fps` from `wlproxy`), runtime errors, and **genuine highlights worth preserving**.

**Optional read-only repo audit (now allowed in Phase 3):** If the target is a local checkout (not a black-box archive), you may now read the game's dialogue/mission scripts, UI strings, and balance/tuning files read-only to:
- Catch nonsensical dialogue, broken mission chains, placeholder text, or dead branches you didn't reach live (label clearly as `code/asset audit` vs `observed in live play`!).
- Cross-check balance suspicions against actual HP/damage/cooldown/economy numbers.
- Attach exact `source_ref` (`path:line`) to confirmed gameplay/visual bugs.

### Phase 4 — Confirmation, Repro & Triage (`confirm` → `done`)

Set `--phase confirm`. Apply Specular-style rigor before finalizing:
- **Re-verify gameplay/balance/UI claims** with a controlled branch replay or `./playtest sweep <session> --move <frame> --commands ...` / `--holds ...` changing **only one variable** (e.g., button A vs button B, 50% stick vs 100% stick, moving vs standing still).
- **Deduplicate and rank** all findings (`./playtest campaign finding <camp> add|update`):
  - `blocker`: crash, freeze, soft-lock, broken progression, or unplayable controls.
  - `major`: prominent broken graphics/clipping, nonsensical main-path dialogue/mission, severely broken balance/cheese, or major onboarding trap.
  - `minor`: secondary visual/UI blemishes, awkward lines, mild balance/feel rough edges.
  - `polish`: small craft improvements that sharpen couch feel.
  - `preserve`: standout mechanics, visuals, writing, or moments that are genuinely fun and should not be lost.
- **Drop false positives**: set `--status dropped` on any hypothesis that didn't hold up under replay or closer visual inspection.
- Mark `--phase done` and render the final campaign artifacts:
  ```bash
  ./playtest campaign note <camp> --phase done
  ./playtest campaign report <camp>
  ```
- Present a concise report to the user leading with the strongest confirmed findings, naming what to preserve, summarizing actual coverage, and linking `summary.md`, `index.html`, and key evidence images.
