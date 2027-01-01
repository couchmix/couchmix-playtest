# Local multiplayer

Use one live session with several controllers. A player slot in the setup tells you which pad to drive. Verify in the game that each player actually joined and controls the expected actor.

## Choose the scope and players

- **Full** adds a multiplayer goal when the game advertises two or more players. Check `campaign goal <camp> list` for the ID. A new Full campaign normally uses G07. Keep the main save safe before testing other rosters.
- **Targeted** keeps the requested boundaries. For “test room 7 with a guest,” start with `--room 7 --players p1,guest`. Test that roster in the room and cite its actual interactions. For “test all multiplayer,” use `--target "All local multiplayer"`, discover modes and player counts, and attach each to the request with `campaign route <camp> add ... --within G02`. A targeted run gets the general multiplayer goal only if expanded to Full.
- The local maximum is the smaller of four and the game's advertised player count. If the game advertises more than four, Full reports the untested counts as a coverage gap. The default is one player. Games with profiles also accept a comma-separated list of `p1`, `p2`, `p3`, `p4` and `guest`. Each real profile can appear once. Guests can repeat. On games without profiles, use counts.

For example, start a Targeted run or add a separate 2P session to an existing Full run.

```bash
./playtest campaign init <game> --room 7 --players p1,guest --out <camp>
./playtest campaign resume <camp>
```

```bash
./playtest live start <game> --campaign <camp> --name duo --players 2
./playtest live status <camp>/sessions/duo
```

For MCP, pass `players` as an integer or roster string to `campaign_init`, `live_start` or `campaign_branch`. Use absolute paths. A `live_start` session belongs under `<camp>/sessions/`. To resume via `campaign_command`, pass e.g. `{"args":["resume","/path/to/camp","--players","2","--fresh"]}`.

## Join and control each player

Read the prompts first. Before a shared choice, record a [first impression](live-tools.md#first-impressions) of who it will affect. Try the displayed join button on each additional pad, check character selection and ready indicators, then advance. After trying the taught controls, probe one pad at a time. Default probes track untried controls separately for each pad. Check the returned sheet before continuing.

```bash
./playtest live act <session> p2=a:6:20 --stage menu
./playtest live probe <session> --pad 2 --controls start a --stage menu
./playtest live act <session> ls-left:30 p2=ls-right:30 --stage play --each
```

MCP `live_probe` accepts `pad: 2`. In `live_act`, use `each: true` to capture a fresh picture after each command. Compare the screen before and after each move. Record which actor, camera and HUD responded.

| Input | Effect |
| --- | --- |
| `a:6:20` | Pad 1 taps A for 6 ticks, then all pads rest for 20. |
| `p2=a:6:20` | Pad 2 taps A. Pad 1 stays neutral. |
| `p1=ls-left,p2=ls-right:60` | Both players move apart for one second. |
| `all=rt:60` | Every active pad holds its right trigger. |
| `wait:30` | All pads rest for half a second. |

Pad numbers always refer to controller order. With `--players guest,p2`, `p1=a:6` taps A as the guest. Omitted pads are neutral. A release in `p1=ls-right,p2=a:6:20` releases **all** pads for 20 ticks. To keep P1 moving through P2's tap, stream these three commands together without a release.

```bash
./playtest live act <session> p1=ls-right:20 p1=ls-right,p2=a:6 p1=ls-right:34 --stage play
```

## Look for failures

- Verify join, ready, pause, menu ownership and return to play on each pad. Switch the join order. Can one player commit the whole party before the others are ready, or lock someone out? Have two players use separate prompts at the same time and check both outcomes.
- Change a setting, buy an upgrade and collect a reward with different pads. Before each action predict whether it applies to one player or the party. Check the actual cost and beneficiary against the labels and each player's HUD.
- Follow each actor in the busiest fight. Can players identify themselves after crossing paths, overlapping effects or reappearing? Move apart to test a shared camera. For four-way split, inspect each viewport at normal size, then [branch at 1080p](live-tools.md#inspection-at-1080p) and crop a full quadrant. Check text, overlapping HUDs, clipped prompts and player markers.
- Separate teammates. Leave one down while another moves away, return for a rescue, then try a failed revive or respawn. Let one finish ahead. Check controls, camera, lives, scoring and recovery for everyone. A moving teammate can hide a stuck character from `--stop-on-stall`. Measure a tight HUD watch on that player's screen, e.g. `live watch <session> p2hp=530,12,620,28:darker`.
- Repeat an encounter with fewer players. What requires genuine cooperation? Do extra players remove a decision, overwhelm the challenge or make it harder to read? Record the observed difference and any coordination limits of driving all pads yourself.
- Check frame pacing in the busiest scene. For an FPS comparison, branch a solo and a maximum-player run from the same named save. Play the same scene for comparable spans and stop each session. Use `runtime.frame_summary` in `trace.json` or the active FPS in the packet. The summary spans the session. Avoid comparisons distorted by menus, loading or different scenes. Explain any missing measurement.
- On multi-profile games, save distinct progress, switch the order and reload. Check which progress follows each profile and which is shared. Try `guest,p2` and `guest,guest`. Verify guest progress doesn't overwrite personal saves. Return to solo, then restore two players and verify both saves again.

## Preserve progress and replay

Stop a running session before changing its roster. A campaign resume follows the campaign's default roster or the pinned checkpoint. Use `--save-from NAME` to select a specific stopped session, or `--fresh` to start over. Give `--players` explicitly when changing the count or order. A separate four-player test should leave a solo checkpoint untouched.

```bash
./playtest campaign snapshot <camp> dock --session solo --note "Saved before the ferry"
./playtest campaign branch <camp> dock --players 4 --resolution 1080p
./playtest campaign resume <camp> --save-from solo --players 2
./playtest live start <game> --campaign <camp> --name retry --replay-from <camp>/sessions/duo --until 12
```

These are separate starts. Stop each session when finished. Snapshot capture stops its source. Branches inherit the saved roster unless explicitly changed. A replay preserves the exact original roster, including guest positions. Verify the screen for drift before taking over. Use `campaign reproduce <camp> F01` for a finding with recorded frames. See [named saves and reproduction](live-tools.md#named-saves-and-reproduction).

## Prove Full multiplayer coverage

Use `--stage play` on each isolated control test during gameplay. The equivalent MCP argument is `"stage": "play"`. The gate also accepts `combat` and `gameplay`. Menu, lobby and untagged inputs cannot establish actor control.

1. **Two players.** Complete a whole unit and record an unassisted win or a completed run with its score. Cite its end frame. Within that same attempt, cite at least one live gameplay frame for each pad acting alone.
2. **Three or more local players.** Get everyone into play in one session at the local maximum. Cite a separate live gameplay frame for each pad acting alone. Inspect joining, HUD, viewports and FPS. No additional win is required.
3. Check the trace. `controller.pads_live` shows the latest read status for each pad. The held segment of the cited move must have `delivered` true for that pad. A successful release, menu tap, replay, stale picture or simultaneous chord cannot prove independent control. The reviewer still needs to see the correct actor respond.

An engine can open the same pad several times. `drained_clients` counts readers that received input and emptied their queues. One is enough for delivery. `unread_bytes` sums all queues, so a secondary reader can leave bytes pending even when the move was delivered. Record any `stalled_drops` when investigating a missed input. Older traces without reader counts required all queues to drain.

Example for a four-player game, using session names and frame numbers from that run.

```bash
./playtest campaign attempt <camp> add "Ferry crossing" --session duo --from 8 --to 43 \
  --outcome win --approach "One held the bridge while the other boarded"
./playtest campaign goal <camp> close G07 reached \
  --at duo:11 --at duo:13 --at duo:43 \
  --at four:9 --at four:10 --at four:11 --at four:12 \
  --reason "Both boarded. All four steered separate boats. HUDs fit their quadrants at 57 active FPS."
```

For an endless run use `--outcome score --score 120` with the actual final score. On a saved branch, declare `--from-start` only if you can show the full challenge from its beginning. Keep recording all attempts. Statistics separate player counts. One agent handling several pads can't measure human multiplayer difficulty. Reserve `--claim difficulty` for solo evidence. Use [the three-try rule](adversarial.md#lazy) at the same player count for a dominant tactic and `--claim structure` for other demonstrated design flaws. Ordinary setback and blocked goals count solo losses only.

## When multiplayer itself is broken

Retry from a clean start, verify the advertised player limit, vary join order, inspect individual reads and `stalled_drops`, and check the game log. Distinguish a game defect from a failed launch or controller setup. Missing input alone doesn't establish the cause.

```bash
./playtest campaign finding <camp> add --category ui --severity major \
  --title "P2 cannot join" --session duo --frames 5 7 9 \
  --summary "The prompt stays on screen after P2 presses the displayed join button in two fresh runs."
./playtest campaign goal <camp> close G07 blocked --finding F01 \
  --reason "P2 cannot enter the match after retrying both join orders."
./playtest campaign review <camp> packet
./playtest campaign gate <camp>
```

Link the actual finding ID from a 2P session or one at the local maximum. If the game crashed before the first playable picture, use `--category crash --session NAME` without frames only when the interrupted trace records the error. The requested roster describes the attempted launch. It cannot establish that players joined.

Give the packet to an independent reviewer. Both the finding and the blocked goal need approval. If the finding changes, link the current finding again and request another review. The coverage gap stays visible in the report. Never mark advertised multiplayer `not-applicable`.

Only the dedicated multiplayer goal accepts an interrupted launch without live frames or a finding confirmed below blocker severity. For each [route item or requested target](full-game.md#persist-through-obstacles) affected by the same defect, cite live frames and get independent approval of both the finding at `blocker` severity and its effect on that goal.
