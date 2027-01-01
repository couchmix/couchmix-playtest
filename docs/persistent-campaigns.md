# Persistent campaigns (format 2)

A campaign should play a game the way a stubborn player would, then report only what it can back up.
Format 1 let an agent declare itself done after 46 seconds of play, call a one-press annoyance
"major", and certify its own opinion of fun. Format 2 changes what the tool accepts.

Everything here is game-independent. No per-game configuration. The agent supplies names (levels,
characters, HUD boxes) as it discovers them on screen.

## 1. Goals decide when a campaign ends

`goals.json`. `campaign init` seeds six goals that fit most games: reach real play, finish one unit,
finish the first chapter, fail and recover, play several starting choices, and continue from a save.
The agent adds at least two of its own.

- `reached` needs frames from live play. Boot and replayed frames are refused. The first three must
  come in order. Failing needs a recorded loss, saving needs a session started from a save, and
  breadth needs two places.
- `not-applicable` needs a reason, which the second agent checks.
- `blocked` needs three recorded losses at one challenge, with different approaches and different
  recorded inputs.

`campaign gate` lists what is missing. `campaign end-early` always works, sets the phase to
`stopped-early`, and puts the reason and the missing items at the top of the report. `campaign next`
lets an agent with no memory of the campaign carry on.

### Campaign scope

Existing campaigns default to `chapter`. The `full` and `targets` scopes use the same goal IDs, evidence, locks and review history. The agent chooses flags from [the user's request](../skills/couchmix-playtest/SKILL.md). `--goal` adds context without changing scope.

- Explicit selectors imply `targets`. Each requested destination needs a live observation and a second opinion. Counts require distinct names. A level or mission binds to the cited win or score attempt, which cannot be removed until the goal reopens. A targeted run skips unrelated breadth, story, looks and clip requirements.
- `full` adds a growing [route inventory](../skills/couchmix-playtest/references/full-game.md) and requires reading the entire extracted script. Each main unit has a recorded result. The inventory needs an ending, evidence of the final cross-check and reasons for absent kinds. A reviewer can challenge omissions. A new discovery or refuted route claim reopens the inventory.
- For both scopes a block remains unfinished. Defer a target with a retry plan to move other reachable content ahead of it. The briefing includes the next target, notes and the save choice. The report rechecks completion after later edits.
- `campaign resume` attaches to a running session first. If needed it starts a new session from a populated snapshot of the same game. A pinned checkpoint prefers its own descendants over unrelated restarts. With no usable save after play, choose an earlier save, a replay or a fresh run explicitly. A snapshot might only contain settings. Verify progress on screen.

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

Seven surfaces each need a recorded look, and motion has to be judged from a film strip.

`campaign story extract` finds player-facing text in the source or cart. It stays closed until the
critique phase, which itself needs live play first. Reading is tracked in batches, with a note on
each. Stopping early is allowed and reported. Text in pictures, audio, compiled packs and comments
is out of reach.

## 5. A second agent sets severity

Findings start as hypotheses and only a review confirms them. The packet leaves out the author's
severity and suggested fix, and includes goal claims. The reviewer's severity is the reported one.
`unclear` and edited items go back in the queue, refuted goals reopen, and the history is kept.
Self-reviews are stored but don't count. The tool can't prove that a reviewer is independent, so
the report names them.

## 6. Fun is a question for a person

The `fun` category and `preserve` severity are refused. `campaign moment add` cuts a clip with a
question. The report page plays the clips and saves the person's answers to a file.

## Compatibility

Format 1 campaigns keep their old rules and still render. All campaign writes take a file lock so a
player and a reviewer can work at the same time.
