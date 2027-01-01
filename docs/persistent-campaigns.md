# Persistent campaigns (format 2)

A campaign should play a game the way a stubborn player would, then report only what it can back up.
Format 1 let an agent declare itself done after 46 seconds of play, call a one-press annoyance
"major", and certify its own opinion of fun. Format 2 changes what the tool accepts.

Everything here is game-independent. No per-game configuration. The agent supplies names (levels,
characters, HUD boxes) as it discovers them on screen.

## 1. Goals decide when a campaign ends

Choose between **Full** and **Targeted**. The [skill](../skills/couchmix-playtest/SKILL.md) turns the request into campaign selectors. `--goal` records extra context such as “as Scout”. Use a selector to set the extent of the test.

### Full

“Playtest My Game” and “test the whole game” both start a Full campaign. `campaign init <game>` defaults to `--scope full`. The table shows the starting goals for a new campaign. Check the actual IDs with `campaign goal <camp> list`, especially after expanding a shorter campaign.

| Goal | What to verify |
| --- | --- |
| G01 | Reach real play. |
| G02 | Finish a playable unit, such as a puzzle, level, scene or scored run. |
| G03 | Experience a setback and recover. Record the loss. |
| G04 | Actually play different starting choices when available. Cite at least two moments. |
| G05 | Restart from a save and verify progress on screen. |
| G06 | Check the complete route for omissions and submit it for review. |
| G07 on multiplayer games | Finish a two-player unit and check controls up to the local maximum of four players. The report flags higher advertised counts as untested. |
| G07 on solo games, G08 on multiplayer games | [Stress-test mechanics, boundaries and progression](#mischievous-player) and summarize the results. |

The game defines the units. Follow its menus, maps, counters, unlocks and text to add individual main units, side paths, modes, choices, systems and endings. Include postgame content. Record a win or score for each main unit. For an endless game, finish a run and check its result. Explain what varied across runs and the limits of what was tested.

### Targeted

A selector implies `--scope targeted`. A count such as `--count 3` means three distinct levels in order. A number such as `--level 3` names one specific level. Combine selectors for mixed requests. Use `--focus` for one check and repeat `--target` for broader requests such as “the first world”, “chapters 2–4”, “every boss”, “crafting” or “every dialogue branch in mission X”.

The agent discovers what belongs inside each request as it plays. Attach concrete goals to the request with `campaign route <camp> add main "Forest boss" --within G02`. Use the ID from `campaign goal <camp> list`. Any requested goal can have children. Each `--target` needs at least one. Resolve the children first, then close the request with live evidence and a specific observation in `--reason`.

Tag unrelated prerequisite play with `--stage access`. Reaching a locked area can require a long detour. Keep that time separate from the work done inside the request. Report what the agent actually exercised there.

### Blind newcomer

Use three perspectives during one campaign. Start blind during `cold-start` and pause at each unfamiliar icon, counter, choice or change of objective during exploration. Record what you think will happen **before** the next input. Try what the game taught you first. Save `live probe` for later, then flag useful controls the game never introduced during `critique`.

For example, suppose the current screen of a running session shows a highlighted option. Set `camp` to the campaign directory and use the actual session name, frame numbers and returned impression ID.

```bash
./playtest campaign impression "$camp" expect --at cold-start:4 \
  --subject "Highlighted route" --expect "A opens a preview before I choose"
./playtest live act "$camp/sessions/cold-start" a:6:30 --stage menu
./playtest campaign impression "$camp" observe I01 --at cold-start:5 \
  --saw "The next stage started immediately" --clarity surprising
```

New Full campaigns need an original prediction before critique. Resolve every prediction with a later live move before the route audit. Entering critique permanently ends the original blind pass. For an ambiguous screen or a clarity fix, give a fresh agent a snapshot branch and two or three minutes to repeat the check without source access or campaign notes. Have that agent use `campaign impression "$camp" expect --fresh-eyes <observer>` with the usual prediction flags. These observations remain separate from the original player's predictions.

### Experienced player

During `deep-explore`, compare consecutive encounters and regions. Did the layout change the winning approach? Count actual decisions and time spent waiting, traveling or repeating solved work. Check whether optional detours reward the effort. Mark both highlights and drags as [moments for a person to judge](#6-fun-is-a-question-for-a-person).

In multiplayer, try simultaneous actions at separate prompts. Check who owns a setting, upgrade or reward and whether one player can commit the whole party accidentally. Follow each player through crowded scenes, separation, defeat and recovery. Identify where cooperation matters and where extra players make the challenge trivial or the screen hard to read.

### Mischievous player

Take short, 30–60 second branches from [named saves](#named-saves-and-reproduction) during exploration. Continue to a real outcome when testing a tactic. New Full campaigns require all three checks. In Targeted, use the checks that help answer the request.

| Check | Experiment | Evidence in `stress.json` |
| --- | --- | --- |
| `lazy` | Stand still, hold one input or ignore a taught mechanic. | A recorded attempt ending in a win, loss or score. |
| `shortcut` | Go around an obstacle, solve steps out of order or carry a resource across a transition. | A recorded attempt or a span with at least two live gameplay moves and an exact final frame. |
| `progression` | Replay one encounter from a mid-game save, changing one upgrade, build or character. | Two attempts or two live spans with distinct setup labels. Compare the outcomes. |

Use exact screenshots for both the frame immediately before the experiment (`--from`) and the result (`--to`). Keep prerequisite access outside the span. Use `live act --each` when you need exact intermediate frames. In this solo example, A01 and A02 already cover the two builds. The new attempt returns A03. Substitute the actual session names, IDs and results.

```bash
./playtest campaign attempt "$camp" add "Trial 1" --session baseline --from 3 --to 15 \
  --approach "Hold forward" --outcome loss --cause "Missed the turn"
./playtest campaign stress "$camp" add lazy --attempt A03 \
  --what "Held forward without steering" --result "Missed the first turn"
./playtest campaign stress "$camp" add shortcut --session detour --from 4 --to 8 \
  --what "Bypassed the first checkpoint" --result "Finish required the skipped checkpoint"
./playtest campaign stress "$camp" add progression --attempt A01 --attempt A02 \
  --setup Starter --setup Upgraded --what "Repeated the course after upgrading" \
  --result "The faster build saved four seconds but needed earlier turns"
./playtest campaign stress "$camp" list
./playtest campaign goal "$camp" list
./playtest campaign goal "$camp" close G07 reached \
  --reason "Steering and checkpoints mattered. The upgrade changed timing. No defects found."
```

For a comparison without recorded attempts, supply two non-overlapping `--session S --from A --to B` spans in setup order. If a check genuinely has no counterpart, give a reason the reviewer can verify, for example `campaign stress "$camp" absent progression --reason "All courses use the same fixed equipment and character"`. File any defects separately and include their IDs in the stress goal's closing reason. The goal takes its evidence from the ledger.

Watch how often you reopen a map and whether its directions match the game. Hold the stick across an entrance, reverse immediately and try a diagonal approach. Check for invisible barriers, solids you can cross and views that disagree with the next space. Follow objects attached to moving or rotating platforms, trace projectiles back to their origin and watch for a camera that keeps the player visible while hiding a prompt.

### Evidence and completion

- Cite live frames with `--at session:frame`. Boot screens, replayed actions and reused samples cannot establish new results. Include a distinct relevant moment for each goal of the same kind. Supporting context can be shared.
- Counts require distinct names. Levels, missions and main route goals need a recorded unassisted win or score ending at the cited frame. Reopen the goal before removing its attempt.
- Use `not-applicable` with a reason for genuinely absent features. A requested target cannot be skipped. An ordinary `blocked` claim needs three recorded solo losses at one challenge with different approaches and inputs. The campaign remains unfinished. Defer with a retry plan, work on other reachable goals and return.
- If a defect prevents a specific route or requested target, [link the finding](../skills/couchmix-playtest/references/full-game.md#persist-through-obstacles) using `blocked --finding F01 --reason "..."`. The reviewer must uphold both the defect at blocker severity and its effect on that target before the inventory check. The report keeps the gap visible and excludes it from the reached count. Changed evidence or a downgraded review can reopen a finished campaign.
- The HTML report links each reached goal to an outcome thumbnail when a screenshot is available. Both reports show what the current independent reviewer checked. Cite the outcome of a single win per main goal. If a menu shows the result, cite both the menu and the gameplay frame with separate `--at` arguments.
- Both scopes require a [route audit](../skills/couchmix-playtest/references/full-game.md), resolution of open leads and independent review of the claims and inventory. Cite the live screens checked and explain how you looked for omissions with `--reason`. Full requires a main unit, an ending or equivalent result, and a reason for each missing route kind. Targeted checks only the requested content. Explain the relevant visual, text and motion checks. Leave out `--absent` and unrelated endings, scripts and clips.
- New discoveries or refuted claims can reopen the inventory. `campaign gate` lists the remaining work. If a hard limit prevents finishing, `campaign end-early` records the reason and outstanding items at the top of the report.

### Continuing a campaign

`campaign next` shows the next target, recent attempts, notes and save choice. `campaign resume` attaches to a running session first. If needed it starts a new session from a populated snapshot of the same game. A pinned checkpoint prefers its own descendants over unrelated restarts. With no usable save after play, choose an earlier save, a replay or a fresh run explicitly. A snapshot might only contain settings. Verify progress on screen.

A campaign's `--players` selects a default roster. `campaign resume` follows the same players in the same order, or a pinned checkpoint's roster. Change players deliberately with `--fresh --players 2` or `--save-from NAME --players p1,guest`. A named save contains all household profiles and shared data. Branches inherit the roster unless overridden. Replays preserve it exactly. Guests have no personal save.

The dedicated Full multiplayer goal needs an unassisted two-player win or score and isolated input evidence for each pad in that attempt. For games supporting more players, repeat the independent controls check in one session at the local maximum. Tag each isolated move with `--stage play`. Describe joining, HUD layout and frame rate. If a verified defect prevents this check, close that goal with `blocked --finding F01 --reason "..."`. The exception applies only while the linked finding has independent confirmation. [See the evidence checklist](../skills/couchmix-playtest/references/multiplayer.md).

Use `campaign expand` to extend a shorter run to Full while retaining its evidence, saves and review history. Expansion adds the stress goal. If critique already began without a blind prediction, the report records that gap. Check the updated goals and account for the rest of the game.

### Named saves and reproduction

Use `campaign checkpoint` to choose a preferred continuation. Use `campaign snapshot` to keep several independent places to return to. Pick these points yourself when the game has saved meaningful progress. A profile may contain settings alone. Check the loaded game before drawing conclusions.

1. Run `campaign snapshot <camp> dock --session session-01 --note "Boat unlocked before the fork"`. This stops a running session and leaves it stopped. A completed older session can also supply a save. The runtime waits for shutdown before publishing the finished save tree. A forced exit, an empty tree or unsafe links prevent a new snapshot. Older completed runs have no shutdown marker, so verify their progress on screen.
2. Reuse the immutable name with `campaign branch <camp> dock --count 2`. Each returned session has a private copy of the player's `/save` and, when present, `/shared`. The game chooses the screen and progress it restores. The reference image records the last view before quitting. New snapshots remember their source session, frame and parent. Use `campaign snapshot <camp>` to list all of them.
3. Drive each branch by its returned session path. Stop each with `live stop` when done. Ordinary resume favors a running main route and asks you to choose if several branches are active with no clear main route. Pin a stopped branch with `campaign checkpoint` to continue along it. An experiment does not replace the main save automatically.
4. For short replays, begin a session from the closest useful save, then play through the issue. `live start --replay-from SESSION --until N` inherits the **starting** save of SESSION, even across replay generations. Override with `--save-from DIR` when deliberately trying another save. Standalone replay and sweep inherit the original starting save too.
5. Recheck a recorded finding with `campaign reproduce <camp> F01` or a range with `campaign reproduce <camp> --session session-02 --from 6 --to 12`. In the latter case, moves 1–6 establish the state. Moves 7–12 form the test. Each replay starts at the recorded session's boot and stops at the outcome. Only inputs in this session are needed, including any replay prefix it recorded. A missing save fails explicitly. Supply `--snapshot NAME` to substitute a named starting save. It must make sense for the same input sequence.

Use `--target /path/to/game` or `--target /path/to/cart.tar.gz` for another build of the same game, or `--dir PATH` for an unpacked build under the original manifest. Reproduction inherits the original session's resolution. Compare a small HUD element with `--box LEFT TOP RIGHT BOTTOM` in that session's pixels. Check the two recorded program hashes to see which builds ran.

Each reproduction has a separate recording, side-by-side screenshots and a diagnostic JSON file under `reproductions/`. The campaign report links the evidence. Reproductions earn no coverage, add no balance attempts and never change a finding's status. Inspect the images, the watch names and timing, and the exact runtime errors first seen during the checked moves. Session-wide errors are listed separately. A similar image can hide a small defect. Review the evidence even when signals match. Earlier drift, a dropped input, an approximate outcome image or missing event history can make a result inconclusive. A difference in the outcome alone cannot prove that a fix works.

## 2. Evidence for balance claims

Record each try with `campaign attempt <camp> add`. Time and moves in `attempts.json` come from the recording. Each try needs at least two live moves and two seconds of its own play. Attempts at the same challenge cannot overlap.
A try loaded from a named snapshot, including later sessions on its line, defaults to `assisted`.
The same applies to a try begun directly from an input replay. Use `--from-start` only when the
entire challenge was played live, with a start screen the reviewer can verify and no conflicting
recorded attempt. For example, loading a character selection save can permit a complete race.
Reloading halfway through the race only tests that section. Assisted tries remain visible and
are excluded from difficulty, fair wins and losses. Ordinary main-route save continuation keeps
its previous treatment.

Use `campaign finding <camp> add --category balance` with the claim that fits the evidence.

| Claim | What supports it |
| --- | --- |
| `--claim difficulty` | Three completed unassisted solo tries at the named `--challenge`. Comparing variants requires three per variant. The report explains how pausing between inputs affects reaction time. |
| `--claim dominant` | At least three completed tries at the same `--challenge` with the same `--approach` and player count, including a win or score. Assisted branches count. Cite one of the tries with `--session` and `--frames`. Report all outcomes so a reviewer can judge whether the tactic wins reliably. |
| `--claim structure` | Direct evidence of a design issue such as an item the player can never afford. There is no minimum attempt count. |

## 3. Film and watches

A thread films at 12 fps while the game runs, indexed by game tick. Stopping a session encodes
`film.mp4`, where second N is tick 60N. `live strip` and moment clips are cut from it.

For fine visual checks or four-player split screens, start an inspection branch with `campaign branch <camp> dock --resolution 1080p`. Check the resolution in `live status`. Exact screenshots and `--burst` frames use 1920×1080 pixels there. Use the session size for watches and the source image size for `live crop`. Film and intermediate film samples stay at 960×540, the default play resolution.

A `live act` streams inputs at 1× with one final freeze, then commits the trace once. A row records each executed command, its controller readbacks and the cumulative input ticks. The last screenshot is captured while frozen. Intermediate rows link an existing JPEG from the film and include `sample` with the capture tick and originating step. If the camera missed a short command, its row references a prior image and cannot establish a new result. Attempts, clips and strips still use command boundaries. `--each` freezes after every input and produces a contact sheet. Replays preserve those pauses and older traces keep their original behavior.

The MCP server adds a small inline JPEG to visual tool replies. Use it for routine decisions. The full screenshots, original diagnostic PNGs and film remain available on disk. A faster vision model can drive familiar stretches where the agent harness supports it. Use high effort for recovery, visual and narrative critique, and the independent review.

`live watch` compares a box on screen with how it looked when the action began. After two changed
pictures in a row the action stops. The film thread only raises a flag. The main thread ends the
wait, freezes the game with the controller as it was, and records the shortened input, so a replay
sends the same thing. Unsent commands are listed in `dropped_commands`. Persistent HUD boxes are disabled on menu moves. Optional `--stop-on-change` and `--stop-on-stall` monitor a single batch, even in menus. They look for an abrupt change that settles or a nearly static picture during sustained movement. Both are off by default.

## 4. Looking and reading

Record a `campaign look` with evidence and a concrete observation. Full covers all seven visual surfaces. Targeted covers the surfaces relevant to the request. Judge motion from a film strip made with `live strip` and cite it with `--image`.

For `world`, compare regions with `live sheet <session> --novel`, then inspect native screenshots for material response to light, ground contact, shadow density, gaps in the scenery and consistency of art direction. For `motion`, follow anticipation, contact and recovery. Check for sliding, clipping and hits that disagree with the visible action. Include turns, transitions and the first frames after releasing the stick to see whether the camera settles.

After live play, enter critique. `campaign story <camp> extract` finds player-facing text in the source or cart. Full requires reading every extracted batch, with a note on each. Targeted examines text relevant to the request, such as the prompts and dialogue for a particular mission. If you extract text in Targeted, filter with `read --path PATH` and explain any unrelated text left unread with `stop --reason "..."`. Cross-check the text against what appeared during play. Text in pictures, audio, compiled packs and comments can escape extraction.

### Audio

Each session uses a private PulseAudio sink when available. `live stop` finalizes `audio.wav` at 48 kHz stereo, aligned to game ticks. Film and moment clips keep the soundtrack. Time frozen between inputs drops out, while in-game pauses remain audible. Missing capture tools or `--no-audio` leave audio unassessed.

Check `runtime.audio` in `trace.json` and the campaign's `coverage.json`. Tag gameplay with `--stage play` or `--stage combat` and menus with `--stage menu` to make stage comparisons useful.

| Measurement | How to use it |
| --- | --- |
| `rms_dbfs`, `peak_dbfs` | Compare average and peak signal levels across stages. Digital silence gives null levels. |
| `clip_count`, `discontinuity_count` | Listen for distortion near full scale and clicks at abrupt jumps. |
| `silent_play_fraction` | Check quiet stretches below −60 dBFS during play or combat. Without tagged play or combat this is unknown. |
| `pause_audio_leak` | Check a transition where levels barely changed. Music may continue intentionally. |

These measurements guide listening. In either scope, once any finished session has captured audio, [export a clip](../skills/couchmix-playtest/references/live-tools.md#audio-clips). Listen or delegate to an agent with audio input. Record a `campaign look <camp> audio` with `--note` and either `--clip evidence/clip.wav` or a captured live frame such as `--at run:18`. Speech transcription is optional. With no local speech model, `transcript` is `null`. Check speech by ear.

If nobody listened, use `campaign look <camp> audio --unassessed-listener --note "No listener with audio input was available"` without a clip or frame. Reports and review packets keep this deferral separate from measured levels and listening notes. Never use `--absent` for sound. If nothing was captured, no audio entry is required.

## 5. A second agent sets severity

Run `campaign review <camp> packet` and give the packet to an independent reviewer. Ask them to check both ends of each stress probe, its linked attempts and any explanations for absent features. They should also check that important discoveries have findings.

Findings start as hypotheses. The packet includes goal claims and leaves out the author's severity and suggested fix. The report uses the reviewer's severity. An `unclear` verdict or a subsequent edit sends the item back for review. Refuted goals reopen. The report names the reviewer and retains the history, including self-reviews that do not count toward completion.

## 6. Fun is a question for a person

`campaign moment <camp> add` cuts a clip with a question. Use `--guess delight` for promising highlights, `--guess tedium` for drags or `--guess unsure` when the experience could go either way. Full requires at least one clip. For Targeted, choose clips only when they help assess the request. Save clips before the audit so the reviewer can inspect the evidence.

The report page plays the clips and saves the person's answers to a file. Run `campaign moment <camp> import answers.json` and regenerate the report with `campaign report <camp>`. A human vote of `fun` puts a clip in **What to Protect (Human-Confirmed)**. The report keeps the agent's guess separate.

Run `./playtest campaign calibrate <camp> [<other-camp> ...]` to compare predictions with human responses. The summary counts judged clips separately from votes. Each person contributes their latest answer on each clip. Clips awaiting a vote stay out of the matrix. The source counts distinguish reel, import and CLI responses. Older votes without a recorded source appear as `unknown`.

Each matrix row shows how people voted on one prediction, with a Wilson 95% interval for each verdict's share of those votes. A small number of clips or many responses from the same person can make the estimates unreliable. Calibration reads existing ledgers and leaves campaigns and completion rules unchanged.

## Compatibility

Older campaigns remain readable. Resume them with `campaign next` and follow their recorded goals. Format 1 campaigns keep their old rules and still render. All campaign writes take a file lock so a player and a reviewer can work at the same time.
