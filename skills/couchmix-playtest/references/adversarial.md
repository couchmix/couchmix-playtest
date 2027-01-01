# Stress checks

In a new Full campaign or after `campaign expand`, find the stress goal with `campaign goal <camp> list`. In Targeted, try the checks that fit the request. An older campaign without this goal keeps its original requirements.

Save before a consequential choice or encounter. [Name the save](live-tools.md#named-saves-and-reproduction), branch, verify the starting state and try one change for 30–60 seconds. Follow a challenge through its result even if it takes longer. Without saves, repeat the route live. Save exact pictures at **both ends** of every test, including linked attempts. Record what resisted the shortcut as carefully as what broke. Substitute actual IDs, actions, outcomes and frame numbers below.

## Lazy

What can you ignore and still win? Hold a single input without moving, repeat one move, ignore a taught defense or skip an upgrade. Record a real win, loss or final score. For a loss explain the cause. For a score include the value.

```bash
./playtest campaign attempt <camp> add "Relay final" --session trial --from 6 --to 31 \
  --approach "hold accelerate only" --outcome win
./playtest campaign stress <camp> add lazy --attempt A01 \
  --what "Held accelerate from the start without steering" --result "Finished first with two collisions"
```

One win warrants a retry. To claim a tactic reliably beats an encounter, record **at least three completed attempts** with the same challenge name, approach and player count. Include failures, check for luck and compare with ordinary play. Cite a winning or scoring frame from a matching attempt. Keep snapshot trials marked assisted unless you can show a complete fresh start. Assisted tries count toward this check and stay out of solo difficulty statistics.

```bash
./playtest campaign finding <camp> add --category balance --severity major \
  --claim dominant --challenge "Relay final" --approach "hold accelerate only" \
  --title "Steering is optional in the final" --session trial --frames 7 31 \
  --summary "Won all three trials by holding accelerate. Contact with the rail corrected every turn."
```

An ordinary `--claim structure` such as an item the shop can never sell needs direct evidence, with no three-try rule.

## Shortcut

Carry a resource or state through a transition, solve steps out of order, or try going around a gate. Hold direction through a doorway, reverse immediately after entry, then try a diagonal entry. Check where you end up, whether you can return, and whether the next objective still works.

```bash
./playtest campaign stress <camp> add shortcut --session detour --from 8 --to 12 \
  --what "Crossed the finish before the last checkpoint" --result "No win. The missing marker lit up."
```

Use a recorded `--attempt A02` for a whole challenge or a live span for a boundary check. Start just before the test, make at least two live gameplay moves and finish on an exact live picture. Keep prerequisite access out of the span. Use `--each` for exact intermediate frames.

## Progression

Branch twice from the same mid-game save. Replay the same encounter with and without an upgrade, or change one build, loadout or character. Compare actual decisions, hits taken, time, resources and outcomes. Label each setup in evidence order.

```bash
./playtest campaign stress <camp> add progression --attempt A03 --attempt A04 \
  --setup "Standard tires" --setup "Rain tires" --what "Braked at the same wet bend" \
  --result "Standard tires slid past the turn. Rain tires held the line."
```

For two live spans replace the attempts with `--session stock --from 5 --to 11 --session tuned --from 7 --to 13`. Apply the same gameplay and exact endpoint checks to each span.

## Finish

Use `campaign stress <camp> absent progression --reason "Single fixed loadout and course. No upgrade or character choices in the menus or results."` only when that dimension genuinely doesn't exist. Explain where the reviewer can check. Apply the same rule to other axes, for example `lazy` in a sandbox with no challenge or score. Keep untested checks open.

Check all three axes with `campaign stress <camp> list`. Reopen the goal before editing a closed ledger. Correct a mistaken entry with `campaign stress <camp> remove S01 --reason "..."` and record its replacement. File findings separately. Close the stress goal using its actual ID and summarize outcomes and finding IDs. The ledger supplies the evidence.

```bash
./playtest campaign goal <camp> close G07 reached \
  --reason "Holding accelerate won three times (F01). Skipping a checkpoint failed. Rain tires helped on wet turns."
```

Ask the independent reviewer to check each start, result, setup and absence reason against the game, and to flag any unreported exploit.

## Optional console checks

Start with a known-good save. Compare the same action before and after each change. These checks add no campaign requirements.

```bash
./playtest campaign branch <camp> dock --performance-mode
./playtest live console <session> suspend --seconds 3
./playtest live pad <session> disconnect 2
./playtest live act <session> p2=a:18
./playtest live pad <session> reconnect 2
./playtest live act <session> p2=a:18
./playtest campaign branch <camp> dock --corrupt-save truncate
```

- **Display.** Performance mode asks the console for a 720p game surface on 1920×1080 output. Use output pixels for HUD watches. Replays and branches inherit a saved cap. Choose `--resolution 540p` or `--resolution 1080p` alone to clear it. A new `--cap-height` keeps the recorded resolution when it fits.
- **Home.** Suspend releases controls and mutes rumble. Engine clocks advance through the gap by default. Use `--pause-clock` with a working virtual clock to compare. Inspect the return frame, audio, errors and next move. A successful compositor request cannot prove the game received a focus notification.
- **Pad loss.** Choose an active pad in a live session. Its virtual device stays present and neutral until reconnect. Compare the recorded `requested_input`, actual `input`, and visible response. For a single Home cycle with automatic reconnect, use `disconnect 2 --with-suspend`. MCP exposes `live_pad` and `live_console` with `session` and `action`. Cite the resulting lifecycle frame for a defect. Use gameplay frames for progress.
- **Damaged saves.** Choose `truncate`, `garbage` or `empty`. Only the branch's private starting copy is changed. Check whether recovery warns, repairs or silently resets progress. These runs are assisted. Automatic resume skips them.
- **Rumble.** Inspect `runtime.rumble` and `runtime.rumble_events` in the trace. Check for dropped telemetry before drawing conclusions. A five-second continuous effect is a prompt to investigate. Counters measure game requests. Physical vibration requires a hardware check. Compare with `--no-rumble` on a fresh launch.
