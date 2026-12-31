# First Couchmix playtests with a controller

**Use the controller proxy for routine playtests.** It exercises player assignment, button prompts, sticks, triggers and simultaneous actions. A single solo run surfaced a reproducible controller error in Pastelle. A separate experiment showed that the same puzzle can be solved or missed by varying stick strength alone. Neither result depends on an opinion about fun.

Start with the [four-game study](../runs/controller/study/index.html) or [all controller recordings](../runs/controller/index.html). The P1 panel under each image displays the input received during the preceding hold. A subsequent release appears separately in the timing. The source for each decision, image, controller report and raw reviewer response is kept with the run.

The study completed one first look, one guided run and one scripted route per game. The twelve completed recordings include **96 agent decisions, 167 screens and 219 verified controller intervals**. The other four attempts stopped early. The index also counts the 45 controller intervals recorded before those interruptions. Only completed trials contribute game outcomes.

## What to watch first

| Game | Watch | What to check with a player |
| --- | --- | --- |
| Nonsense | [Walking past RB Haymaker](../runs/controller/study/discover/nonsense/report.html#frame-5) in both first looks. [RB does equip it](../runs/controller/stand/option-01/report.html#frame-7). | Did they see the stand and decide to pass, or overlook it? |
| Neon Underground | [Three returns to race setup](../runs/controller/study/discover/neon-underground/report.html#frame-2) before reaching the countdown. | Which button label sounds like the next step? |
| Hullrot | [Firing to the right](../runs/controller/hullrot-aim/option-02/report.html#frame-5) with the right stick and no trigger. | Did they intend to shoot or just aim? |
| Pastelle | [The same timed approach at four stick strengths](../runs/controller/pastelle-tilt/index.html). Only full tilt cleared the room on that path. | Can they tell when to adjust position before walking through the arch? |

## Pastelle

### A controller error worth fixing

In a clean launch the game received a connected Xbox-style pad. Godot 4.8 returned its vendor ID as the string `"1118"`. [The controller handler](../../pastelle/game/menu.gd#L107) passed that value to a function expecting an integer. The [stock log](../runs/diagnostics/pastelle-layout/original/pastelle/game.log) records the resulting script error. The standard prompts remained usable, so scoring only task completion would have missed it.

I ran the same 557 ticks on two temporary copies using the same assets and fresh saves. The [one-line change](../runs/diagnostics/pastelle-layout/pastelle-layout.patch) converts the value to an integer, as [Neon Underground does](../../neon-underground/game/menu.gd#L430). The error disappeared from the [second log](../runs/diagnostics/pastelle-layout/cast/pastelle/game.log). The two [recordings](../runs/diagnostics/pastelle-layout/index.html) have identical opening and final screenshots. The game checkout is unchanged. Other controller families still need a layout check.

### The door can open before Elle crosses

The [first-look agent](../runs/diagnostics/controller-pilot/discover/pastelle/report.html#frame-7) found the plum dye. The hint said “Walk up to it and it’ll open.” Elle stood left of the arch. The agent continued holding D-pad up through frame 12 while she stayed at the wall. This was one long hold.

- In the [next-move test](../runs/controller/pastelle-hint/index.html), another second of up left the door shut. Both up-right stick angles opened it. The shallower sideways input left Elle at the left doorpost. The other took her past the center. The approaches looked alike but their images differed slightly.
- Starting from [the open doorway](../runs/controller/pastelle-through/index.html), the three preceding images matched exactly. Straight up and up with a small rightward tilt both led to the next room. Waiting for the same duration left Elle in the first room.
- In a separate [approach test](../runs/controller/pastelle-tilt/index.html), the same 40 ticks of rightward movement at 25%, 50%, 75% and 100% stick deflection were followed by exactly the same commands. Only full tilt reached the next room by the final sample. After the 75% approach, [a diagonal correction](../runs/controller/pastelle-recovery-check/index.html) succeeded where another straight hold left Elle short.

In the [second first look](../runs/controller/study/discover/pastelle/report.html#frame-12), Elle finished left of the dye with a white dress. That attempt never reached the door instruction. It provides no second observation of the original stall. The local game code changed between the two first looks.

The [guided retry](../runs/controller/study/pastelle-guided/pastelle/report.html#frame-7) did reach the dye on another build. After the dress turned purple, the left stick stayed up for 180 more ticks, three seconds of game time. Elle was still beside the dye at [frame 12](../runs/controller/study/pastelle-guided/pastelle/report.html#frame-12). The final move took her farther left. The dialogue still offered “LB Next,” so she had a different instruction from the first-look pilot. The automatic report identified the quiet hold and kept collecting dye separate from crossing the threshold.

**Player question.** After the dress changes, can a newcomer point to where Elle should go? Watch for an attempt to walk straight into the wall. Compare the existing wording with an explicit reference to the plum arch. Ask which part of discovering the rule made them want another puzzle. A fixed approach measures sensitivity to positioning. It cannot estimate a human failure rate.

## Nonsense

### A prominent ability prompt can look like a menu command

The [early first look](../runs/diagnostics/controller-pilot/discover/nonsense/report.html#frame-1) showed Merle and “Y Death Roll.” The agent issued six Y commands, including a continued hold. That makes five separate presses. A advanced to the map. Its descriptions of the screen were sometimes wrong, so this is a question about what newcomers notice.

A [fresh first look](../runs/controller/study/discover/nonsense/report.html#frame-1) on the same web build pressed A immediately. The Y loop did **not** recur. The more consistent observation was on the dock. With [seed 83](../runs/diagnostics/controller-pilot/discover/nonsense/report.html#frame-10) and [seed 84](../runs/controller/study/discover/nonsense/report.html#frame-5), the first input after “RB Haymaker” was D-pad right. Neither run used RB. The second reached the crates with three coins and an empty equipment slot. Both runs had a goal that encouraged progress, so walking past an optional toy may have been reasonable.

The [equal-time test](../runs/controller/choice/index.html) started on the same character selection with slightly different animation frames. Y and a neutral wait left Merle selected. A reached Scrapwater Bayou. At the [first stand](../runs/controller/stand/index.html), the preceding images matched exactly. RB equipped the glove. X and waiting left the equipment slot empty. An input reaching the game and an item appearing in inventory are two separate observations.

With controller instructions, the [guided agent](../runs/controller/study/guided/nonsense/report.html#frame-15) kept moving right and pressed RB at the fourth stand. The Splatapult appeared in its hands and next to the hearts. A [75-tick follow-up](../runs/controller/splatapult/index.html) tested the next action at the crates. X and RT each cleared the barricade and revealed three coins. RB and waiting left it intact. The scene had slight animation differences across repeats. These were scripted follow-ups, so the test establishes what happens with the weapon, without evidence that the agent would choose to use it again.

The [paired review](../runs/controller/glove-pair/comparison.html) compared the RB and X recordings twice. The same model saw the same sampled frames with the same requested seed and the opposite presentation order. It favored the first recording for usability and fun both times. It called the second one harder and more frustrating both times. After translating back to the original recording labels, every judgment disagreed. **All four predictions are unknown.** The glove icon remains visible evidence. This is why a preference needs a separate check.

**Player question.** Before mentioning the glove, ask someone to play the first dock. If they walk past the stand, ask what they thought it was for. Distinguish noticing it and deliberately moving on from missing the prompt. If they equip the glove, see whether they choose to use it again and ask what they wanted to happen.

**Test correction.** An [early scripted run](../runs/diagnostics/controller-pilot/route/nonsense/report.html#frame-0) began during the boot overlay. The opening input was unreliable. The runner now waits for that visible overlay and advances game time alongside menu transitions. A [repeat with two short A taps](../runs/controller/choice-confirm/nonsense/report.html#frame-2) advanced to the map. The [two new route runs](../runs/controller/ready-routes/index.html) both equipped the glove and reached the crates. Treat the earlier boot miss as a test defect. Some earlier timing probes are retained under [diagnostics](../runs/diagnostics/web-clock/index.html).

## Neon Underground

The [first look](../runs/diagnostics/controller-pilot/discover/neon-underground/report.html#frame-6) showed “Hold A to accelerate” during the countdown. A was already down and stayed down. After the prompt disappeared, the agent changed to D-pad up. The ship coasted as the displayed position changed from third to eleventh to twelfth over frames 8–10.

I replayed the first eight commands and changed only [the next 75 ticks](../runs/controller/neon-coast/index.html). With D-pad up or neutral, the ship coasted toward the overhead walkway. With A held, the shop signs on the inside of the bend passed farther behind and the ship drew closer to the walkway. The preceding images were different, so treat this as a demonstration of the throttle control. A moving camera by itself cannot prove the player is still pressing the accelerator.

The [second first look](../runs/controller/study/discover/neon-underground/report.html#frame-2) spent seven of its twelve decisions moving between the district map and Quick Race. On the map, A says “View tracks” and B says “Race setup.” Three times B took the agent back to a screen where A said “Choose course.” Start finally reached the track view. The final screen showed **3** on the countdown. This run can inform a question about menu wording, but it cannot tell us how racing felt. Ask a newcomer which of “View tracks” and “Race setup” takes them closer to the starting line.

After seeing this sequence, I added a report flag for alternating controls and recurring screens. I also required evidence of a later gameplay action for fun or difficulty commentary. The [raw review](../runs/controller/study/discover/neon-underground/review.json) is preserved. In the list of moments to inspect, a visible prompt followed by a different input also takes priority over simple repeated taps. These changes affect reporting only. Another study would be needed to evaluate the flag on independent examples.

The new [guided run](../runs/controller/study/guided/neon-underground/report.html#frame-14) kept A down for all twelve decisions. At frame 14, A and D-pad right brought the ship close to the right wall. At frame 15, A and left moved it back toward the center. It was still in twelfth place. The commands, the visible correction and the race position answer different questions.

In the [steering test](../runs/controller/steering/index.html), throttle stayed down while a single 24-tick command changed from centered to half-right to full-right. All three runs left the grid. The [idle control](../runs/controller/idle/neon-underground/report.html) helps separate moving scenery from the countdown. Traffic and the approach images varied. Race position alone cannot tell us which steering input was best.

**Player question.** Do people keep A held while they steer into the first turn? If they lift, ask whether they meant to slow down. Offer a second attempt and ask which part of the corner they wanted to try again.

## Hullrot

In the [first look](../runs/diagnostics/controller-pilot/discover/hullrot/report.html#frame-12), the agent chose A to launch and held D-pad up through the approach to the vine barrier. It never tried a firing control. The [guided player](../runs/diagnostics/controller-pilot/guided/hullrot/report.html#frame-7) fired toward the top of the screen with enemies behind it. Reaching the action and aiming at a threat are distinct skills.

In the [second first look](../runs/controller/study/discover/hullrot/report.html#frame-9), the agent held D-pad down through the opening, briefly adding A. At frame 9 the wave warning was visible. By [frame 12](../runs/controller/study/discover/hullrot/report.html#frame-12) three enemies were approaching while the character was still against the same crate. The first run ended with red indicators for offscreen threats at the bottom of the screen. Neither agent tried RT or the right stick. The builds differed, and “survive” could mean avoiding enemies. A player who actively chose to run away has a different problem from one who wanted to shoot and could not find the control.

In a [partial guided run](../runs/controller/study/retry-guided/hullrot/report.html#frame-5), the agent moved toward an enemy with the left stick. On the next move it kept moving and aimed up with the right stick. Both trigger readings were zero. [Frame 6](../runs/controller/study/retry-guided/hullrot/report.html#frame-6) shows a bright shot above the weapon and green debris behind the player. The charge indicator changed from 0% to 3%. That attempt stopped after seven decisions. These frames demonstrate a control and are excluded from the completed trial counts.

One [partial run](../runs/controller/study/hullrot-guided/hullrot/report.html#frame-7) illustrates how the agent can misread a scene. The input log says the player was facing three enemies. All three were below the player. The [next shot](../runs/controller/study/hullrot-guided/hullrot/report.html#frame-8) went up into the vine wall. A poor aim decision by a vision model is weak evidence of a problem with the game's controls.

The [completed guided run](../runs/controller/study/fixed-guided/hullrot/report.html#frame-8) showed a similar pattern. The shot hit the vines above the player while three enemies approached from below. For the last five commands the agent continued aiming up. By [the final frame](../runs/controller/study/fixed-guided/hullrot/report.html#frame-16), enemies were alongside it and its health had fallen from 100 to 73. The [reviewer](../runs/controller/study/fixed-guided/hullrot/review.json) correctly detected a projectile but described it as traveling toward enemies. That extra claim is contradicted by the screen. Seeing a shot tells us the weapon fired. It takes a second check to establish whether it was aimed at a threat.

[The crew screen](../runs/controller/reference/hullrot/report.html#frame-1) showed Player 1, A to set out and Menu to launch. In the [movement and aim test](../runs/controller/hullrot-aim/index.html), compare **frame 5**. Moving up alone showed no player shot at that sample. Moving up while tilting the right stick right showed a muzzle flash and a round traveling right with RT at zero. The same stick motion with RT pressed also produced visible fire. The [default setting](../../hullrot/game/scene/prefs.gd#L14) enables firing on aim. A [separate trigger-only example](../runs/controller/reference/hullrot/report.html#frame-5) shows assisted fire while moving.

The automatic explosion check returned unknown on all three variants. The player’s shot is visible in [one of those frames](../runs/controller/hullrot-aim/option-02/report.html#frame-5). Keep this result open for visual review. Enemy placement differed before the tested move. Later commands included firing in every variant, so the final outcome cannot isolate the effect of frame 5. The guided instructions now describe both ways to shoot.

I replayed the opening to the vines and kept up held for [75 more ticks in four conditions](../runs/controller/hullrot-turn/index.html). In the final screenshots, up alone and 25% RT showed no shot. With 50% RT, the character turned toward incoming enemies and fired. A downward tilt of the right stick also produced a downward shot with RT released. This agrees with the [trigger threshold and fire-on-aim setting](../../hullrot/game/scene/seats.gd#L471). The camera, layout and enemies varied, so these images say little about relative combat success.

The first full retry used a [changing development build](../runs/diagnostics/hullrot-live-edits/index.html). I repeated the test on one frozen local copy and verified its [file hashes](../runs/controller/hullrot-turn/runtime.sha256) before and after the four runs.

**Player question.** Is the first shot intentional? Ask the player to describe what the right stick and trigger do. After one encounter, see whether they voluntarily try the other way of aiming or a different weapon.

## A device issue the tester caught

The [first half-trigger trial](../runs/diagnostics/first-half-trigger/option-03/report.html) stopped when a 50% RT request arrived as zero for all 75 ticks. A minimal project and Couchmix’s web pad reader both reproduced the loss on the first squeeze. In a separate test, a first 1% stick movement also read as zero. [SDL’s initial axis handling](https://github.com/libsdl-org/SDL/blob/main/src/joystick/SDL_joystick.c#L3523-L3545) treats some early values as a resting point or jitter. Filtering can happen before the game sees the input.

The runner now tests every stick axis and trigger at 2% and verifies that all six return to neutral before loading the main scene or web game. This startup check uses the same private proxy and no buttons. It takes zero gameplay ticks. The trace records both checks separately. The original failed trial stays available for diagnosis and contributes no result for that squeeze. The two completed variants in that [aborted comparison](../runs/diagnostics/first-half-trigger/index.html) also had different program fingerprints, so their gameplay is excluded from the comparison.

## How much to trust

One [guided Pastelle launch](../runs/controller/study/guided/pastelle/report.html) timed out after 180 seconds, before the main scene and before any controller action by the agent. Its empty trace counts as an interruption and supplies no evidence about usability. Three guided Hullrot attempts stopped after [one decision](../runs/controller/study/guided/hullrot/report.html), [seven decisions](../runs/controller/study/retry-guided/hullrot/report.html) and [ten decisions](../runs/controller/study/hullrot-guided/hullrot/report.html). The earlier runner logged a generic interruption in the first two cases. The third received SIGTERM. All three recordings remain viewable and are excluded from the study outcomes. The separate [scripted route](../runs/controller/study/remaining-route/hullrot/report.html) completed with the same program fingerprint as those three attempts.

The [first four-game batch](../runs/diagnostics/controller-pilot/index.html) was exploratory. I used additional recordings to adjust prompt checks, corrected the controller instructions and fixed the web loading behavior. The later study used the updated input protocol and a new requested seed. The game profiles, input code, player instructions and visual references stayed fixed. The reporting changes are described in the Neon Underground section. Nonsense and Neon Underground each retained one program fingerprint across the three conditions. Pastelle and Hullrot each had three. For the final guided Hullrot run, I froze a local copy and checked [5,693 runtime file hashes](../runs/controller/study/fixed-guided/runtime.sha256) before and after play. Differences across builds and policies prevent an estimate of the benefit of instructions alone.

The tester used the local Inkling vision model to play and then review in a separate context. These are solo openings on local development builds, using the real Couchmix input service on a private socket, a process-local evdev device and a disposable profile. Godot or the console web pad reader received the device. No paired console, display or save was controlled. A visual match can miss a moving object. A reviewer can invent a result. An unknown outcome can simply mean the sample missed the event.

The [study protocol](method.md) explains how to separate controller delivery, visible effects, agent behavior and human experience. The [original keyboard pilot](field-notes.md) remains separate. The local tests leave launcher navigation, wireless hardware, motor feedback, sound, TV latency and multiplayer dynamics for a real couch session. Enjoyment and frustration require player feedback.
