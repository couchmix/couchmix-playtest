# Persistent campaigns (format 2)

A campaign should play a game the way a stubborn player would, then report only what it can back up.
Format 1 let an agent declare itself done after 46 seconds of play, call a one-press annoyance
"major", and certify its own opinion of fun. Format 2 changes what the tool accepts.

Everything here is game-independent. No per-game configuration. The agent supplies names (levels,
characters, HUD boxes) as it discovers them on screen.

## 1. Goals decide when a campaign ends

Choose between **Full** and **Targeted**. The [skill](../skills/couchmix-playtest/SKILL.md) turns the request into campaign selectors. `--goal` records extra context such as “as Barb”. Use a selector to set the extent of the test.

### Full

“Playtest Nonsense” and “test the whole game” both start a Full campaign. `campaign init <game>` defaults to `--scope full`. In a new Full campaign, `goals.json` starts with five general goals and an inventory check.

| Goal | What to verify |
| --- | --- |
| G01 | Reach real play. |
| G02 | Finish a playable unit, such as a puzzle, level, scene or scored run. |
| G03 | Experience a setback and recover. Record the loss. |
| G04 | Actually play different starting choices when available. Cite at least two moments. |
| G05 | Restart from a save and verify progress on screen. |
| G06 | Check the complete route for omissions and submit it for review. |

The game defines the units. Follow its menus, maps, counters, unlocks and text to add individual main units, side paths, modes, choices, systems and endings. Include postgame content. Record a win or score for each main unit. For an endless game, finish a run and check its result. Explain what varied across runs and the limits of what was tested.

### Targeted

A selector implies `--scope targeted`. A count such as `--count 3` means three distinct levels in order. A number such as `--level 3` names one specific level. Combine selectors for mixed requests. Use `--focus` for one check and repeat `--target` for broader requests such as “the first world”, “chapters 2–4”, “every boss”, “crafting” or “every dialogue branch in mission X”.

The agent discovers what belongs inside each request as it plays. Attach concrete goals to the request with `campaign route <camp> add main "Forest boss" --within G02`. Use the ID from `campaign goal <camp> list`. Any requested goal can have children. Each `--target` needs at least one. Resolve the children first, then close the request with live evidence and a specific observation in `--reason`.

Tag unrelated prerequisite play with `--stage access`. Reaching a locked area can require a long detour. Keep that time separate from the work done inside the request. Report what the agent actually exercised there.

### Evidence and completion

- Cite live frames with `--at session:frame`. Boot screens, replayed actions and reused samples cannot establish new results. Include a distinct relevant moment for each goal of the same kind. Supporting context can be shared.
- Counts require distinct names. Levels, missions and main route goals need a recorded unassisted win or score ending at the cited frame. Reopen the goal before removing its attempt.
- Use `not-applicable` with a reason for genuinely absent features. A requested target cannot be skipped. A `blocked` claim needs three recorded losses at one challenge with different approaches and inputs. The campaign remains unfinished. Defer with a retry plan, work on other reachable goals and return.
- Both scopes require a [route audit](../skills/couchmix-playtest/references/full-game.md), resolution of open leads and independent review of the claims and inventory. Cite the live screens checked and explain how you looked for omissions with `--reason`. Full requires a main unit, an ending or equivalent result, and a reason for each missing route kind. Targeted checks only the requested content. Explain the relevant visual, text and motion checks. Leave out `--absent` and unrelated endings, scripts and clips.
- New discoveries or refuted claims can reopen the inventory. `campaign gate` lists the remaining work. If a hard limit prevents finishing, `campaign end-early` records the reason and outstanding items at the top of the report.

### Continuing a campaign

`campaign next` shows the next target, recent attempts, notes and save choice. `campaign resume` attaches to a running session first. If needed it starts a new session from a populated snapshot of the same game. A pinned checkpoint prefers its own descendants over unrelated restarts. With no usable save after play, choose an earlier save, a replay or a fresh run explicitly. A snapshot might only contain settings. Verify progress on screen.

Use `campaign expand` to extend a shorter run to Full while retaining its evidence, saves and review history. Check the updated goals and account for the rest of the game.

## 2. Attempts are the only basis for difficulty claims

`attempts.json`. Time and moves come from the recording. Overlapping and tiny attempts are refused.
A try that began from a replay is `assisted`, and left out, unless the agent says the replay ended
at the start of the challenge and no recorded attempt contradicts that. Difficulty is assessed at
three fair finished tries, per challenge and per variant. Balance claims about structure (a dominant
tactic, a useless pickup) don't need tries, only evidence.

The report explains that the game was frozen while the agent made decisions.

## 3. Film and watches

A thread films at 12 fps while the game runs, indexed by game tick. Stopping a session encodes
`film.mp4`, where second N is tick 60N. `live strip` and moment clips are cut from it.

A `live act` streams inputs at 1× with one final freeze, then commits the trace once. A row records each executed command, its controller readbacks and the cumulative input ticks. The last screenshot is captured while frozen. Intermediate rows link an existing JPEG from the film and include `sample` with the capture tick and originating step. If the camera missed a short command, its row references a prior image and cannot establish a new result. Attempts, clips and strips still use command boundaries. `--each` freezes after every input and produces a contact sheet. Replays preserve those pauses and older traces keep their original behavior.

The MCP server adds a small inline JPEG to visual tool replies. Use it for routine decisions. The full screenshots, original diagnostic PNGs and film remain available on disk. A faster vision model can drive familiar stretches where the agent harness supports it. Use high effort for recovery, visual and narrative critique, and the independent review.

`live watch` compares a box on screen with how it looked when the action began. After two changed
pictures in a row the action stops. The film thread only raises a flag. The main thread ends the
wait, freezes the game with the controller as it was, and records the shortened input, so a replay
sends the same thing. Unsent commands are listed in `dropped_commands`. Persistent HUD boxes are disabled on menu moves. Optional `--stop-on-change` and `--stop-on-stall` monitor a single batch, even in menus. They look for an abrupt change that settles or a nearly static picture during sustained movement. Both are off by default.

## 4. Looking and reading

Record a `campaign look` with evidence and a concrete observation. Full covers all seven surfaces. Targeted covers the surfaces relevant to the request. Judge motion from a film strip made with `live strip` and cite it with `--image`.

After live play, enter critique. `campaign story <camp> extract` finds player-facing text in the source or cart. Full requires reading every extracted batch, with a note on each. Targeted examines text relevant to the request, such as the prompts and dialogue for a particular mission. If you extract text in Targeted, filter with `read --path PATH` and explain any unrelated text left unread with `stop --reason "..."`. Cross-check the text against what appeared during play. Text in pictures, audio, compiled packs and comments can escape extraction.

## 5. A second agent sets severity

Findings start as hypotheses and only a review confirms them. The packet leaves out the author's
severity and suggested fix, and includes goal claims. The reviewer's severity is the reported one.
`unclear` and edited items go back in the queue, refuted goals reopen, and the history is kept.
Self-reviews are stored but don't count. The tool can't prove that a reviewer is independent, so
the report names them.

## 6. Fun is a question for a person

`campaign moment <camp> add` cuts a clip with a question. Full requires at least one clip. For Targeted, choose clips only when they help assess the request. The report page plays the clips and saves the person's answers to a file. Save clips before the audit so the reviewer can inspect the evidence.

## Compatibility

Older campaigns remain readable. Resume them with `campaign next` and follow their recorded goals. Format 1 campaigns keep their old rules and still render. All campaign writes take a file lock so a player and a reviewer can work at the same time.
