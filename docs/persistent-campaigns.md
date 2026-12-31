# Persistent campaigns (format 2)

A campaign should play a game the way a stubborn player would, then report only what it can back up.
Format 1 let an agent declare itself done after 46 seconds of play, call a one-press annoyance
"major", and certify its own opinion of fun. Format 2 changes what the tool accepts.

Everything here is game-independent. No per-game configuration. The agent supplies names (levels,
characters, HUD boxes) as it discovers them on screen.

## 1. Goals decide when a campaign ends

`goals.json`. `campaign init` seeds general goals: reach real play, complete one full unit (level,
race, puzzle, mission), fail and recover, beat a major challenge, finish the first chapter (world,
cup, act), try each starting character or loadout, use each core ability, and continue from a save.
The agent adds specific goals once it sees the game's structure ("Beat Smokestack").

A goal closes in one of three ways:

- `reached`: needs a session and a frame recorded in live play (not in a replayed prefix).
- `not-applicable`: needs a reason and a frame that shows why.
- `blocked`: needs at least 3 recorded attempts using at least 2 different approaches, plus where
  it stops.

`campaign gate` lists what still prevents `--phase done`. `campaign end-early --reason` always
works, but the report then opens with "Stopped early" and lists the unmet goals.
`campaign next` prints a short briefing (open goals, last session, leads, suggested next step) so an
agent that lost its context can carry on.

## 2. Attempts are the only basis for balance claims

`attempts.json`. One row per try at a named challenge: session, first and last frame, outcome
(`win`, `loss`, `abandoned`), approach, variant (`character=Barb weapon=Haymaker`), cause of loss,
hits taken. Duration comes from recorded ticks, never from the agent.

- Frames replayed from a branch do not count as play time. A win that began partway through a
  challenge from a branch is `assisted` and is left out of win rates.
- Attempts in one session may not overlap.
- Difficulty is "assessed" at 5 unassisted finished attempts on a challenge. A comparison between
  variants needs 3 per variant on the same challenge. Below that the report says
  "Not assessed (2 of 5 attempts)".
- A `balance` finding can't be confirmed without naming an assessed challenge or comparison.
- The report always states that the game was frozen between decisions, so reaction-time difficulty
  is understated and an agent's failures may be its own.

## 3. Film and watches

Each live session is filmed at 12 fps by a separate thread while the game runs, indexed by tick and
step, then encoded to `film.mp4` when the session stops.

`live watch hp=20,60,110,85` marks a HUD box the agent chose. If those pixels change during an
action, the action stops, held buttons are released, the remaining queued commands are dropped, and
the recorded input is shortened to what was really held. This allows long moves without dying
blindly in the middle of one. Watch events inside an attempt are listed on that attempt.

## 4. Story pass

`campaign story extract` (refused until the critique phase, to keep play blind) reads the game's
repository or cart without changing it, finds player-facing text in common formats, and writes a
numbered script with `path:line`. `story read` serves it in chunks and records which chunks were
served. `story seen T0012 --session S --frame N` marks lines observed in play. The report shows how
much was read, how much was seen in context, and keeps text-only findings apart from observed ones.

## 5. A second reviewer sets severity

New findings are hypotheses. `campaign review packet` writes the claim, evidence, and repro inputs
for each unreviewed finding, leaving out the author's severity and reasoning. A different agent
submits a verdict (`upheld`, `overstated`, `refuted`, `unclear`), its own severity, and what it
checked. The reviewer's severity is the one reported. Refuted findings are dropped. Editing a
reviewed finding makes its review stale. The tool can check that reviewer and author names differ,
but can't prove independence, so the report names the reviewer.

## 6. Fun is a question for a person

The `fun` category and `preserve` severity are refused. Instead, `campaign moment add` marks a
stretch of film as `delight`, `tedium`, or `unsure`, with a question. The report plays the clips
and collects answers. `campaign moment answer` or `import` stores them. Until someone answers,
the report calls these guesses.

## Compatibility

Format 1 campaigns keep their old rules and still render. All campaign writes take a file lock so a
player and a reviewer can work at the same time.
