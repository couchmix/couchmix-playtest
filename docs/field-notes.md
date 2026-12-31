# First Couchmix playtests using a keyboard

This pilot predates the gamepad driver. Read the [controller field notes](controller-field-notes.md) for the current Couchmix results. These keyboard trials remain separate from the P1 recordings.

These are short solo trials on local development builds. The agent was Inkling-2-Mini-Q8_0 on Halo. The games advanced between screenshots while the tester sent real keyboard commands. No couch groups took part and no human ratings were collected.

Open the [recording index](../runs/index.html) to inspect the original screens and controls. Of 52 completed trials, 10 used autonomous decisions, 18 followed scripted routes, 20 replayed commands with controlled variations and four were idle controls. Three interrupted recordings are preserved separately. The first-look recordings below used a budget of 12 decisions. The guided recordings used 8 or 12, as shown in their logs. Setup and free decisions are distinguished throughout. A change of player prompt or controller policy creates a new condition. Do not combine the pilot and revised runs into a player success rate.

If time is short, start with two moments. The [first stand in Nonsense](../runs/stand-test/index.html) separates picking up a weapon from attacking. The [left rail in Pastelle](../runs/rail-confirm/index.html) tests how to recover after overshooting the target. Both raise specific questions for a first-time player. The [idle Hullrot recording](../runs/idle/hullrot/report.html#frame-7) is a good check on how much to trust the reviewer.

## Nonsense — watch the first button at the stand

The [initial agent](../runs/discover/nonsense/report.html) alternated left and right on character select. The last screen was the [Scrapwater Bayou map](../runs/discover/nonsense/screens/012.jpg). There is no evidence about dock difficulty in that run.

Luna’s earlier solo run had passed the Haymaker prompt, tried X at another stand and used S on seeing “Board.” A vehicle looks different and came later in the run. The difference in wording is just one explanation. I used that sequence to choose which controls to test.

A revised player prompt encouraged sustained movement and suggested trying another action after a repeated cycle. On the [next first look](../runs/loop-check/nonsense/report.html#frame-6) the skunk reached the dock. S Haymaker appeared above the stand. The agent moved right for 36 ticks. The actor's own note mentioned the scenery. Whether it read the prompt is unknown. The [guided agent](../runs/guided/nonsense/report.html#frame-6) had a control mapping and did the same with the crocodile. Neither trace contains an S press on the dock.

The [equal-time replays](../runs/stand-test/index.html) substitute one command after the skunk reached the stand. The build fingerprint and other inputs matched. Starting images varied slightly as the scene animated. Each replacement lasted 36 ticks including release.

| Command | What the next screen shows |
| --- | --- |
| [S for 6, release for 30](../runs/stand-test/option-01/screens/007.jpg) | The glove leaves the stand. It appears on the animal and beside the hearts. |
| [X for 6, release for 30](../runs/stand-test/option-02/screens/007.jpg) | The prompt and glove are still at the first stand. A sampled frame cannot tell us everything the attack animation did. |
| [Right for 36](../runs/stand-test/option-03/screens/007.jpg) | The animal reaches the next stand without a glove icon. |
| [Wait for 36](../runs/stand-test/option-04/screens/007.jpg) | The animal stays by the glove and the S prompt remains visible. |

I also asked for a [blinded preference between the S and X sequences](../runs/stand-pair/comparison.html). Both viewings covered the screen before the choice, the immediate result and the following move. The model reversed its choices on controls, challenge and frustration. For fun it abstained once and favored S once. None of those predictions survived the order check. The equipment change is still visible.

**Decision** · Keep pickup, first jab and first charged punch as separate observations. Have a fresh player start solo with no button advice. If they repeatedly pass the stand or try X, compare the current label with an explicit pickup verb on a separate group. The [existing couch sheet](../../nonsense/docs/couch-playtest.md) also checks sound and social play. Ask which trick they would set up again and why. Moving past the glove could be a deliberate choice.

## Neon Underground — separate discovering W from holding it

The [first player](../runs/discover/neon-underground/report.html#frame-9) reached the starting grid. Although it described the hold prompt, it tapped W for 5 ticks and released for 45, repeatedly. The [last screen](../runs/discover/neon-underground/screens/012.jpg) shows rivals pulling away with the Night Market sign still immediately ahead. A model initially credited the ship with leaving the grid. The landmark check makes the result uncertain.

The [throttle test](../runs/throttle-sweep/index.html) changed just the tenth hold. At [5 ticks](../runs/throttle-sweep/hold-005/screens/012.jpg) the sign is still in front. At [36 ticks](../runs/throttle-sweep/hold-036/screens/012.jpg) the ship is past it, with a red fish ahead. Holding for longer also advances time. These observations locate a difference between taps and sustained input for this sequence. They do not give a minimum hold or a human difficulty estimate.

In the [revised first look](../runs/race-study/discover/neon-underground-attempt-02/report.html#frame-12), the actor had a general instruction to sustain movement and follow hold cues. With no control mapping it held W for four consecutive blocks of 75 ticks and reached the first bend. The [guided run](../runs/race-study/guided/neon-underground/report.html#frame-18) reached the tunnel. The earlier stall depends on how the automated player sends inputs. Keep that issue separate from the question of whether the prompt is clear to people.

**Decision** · Check whether a newcomer holds the trigger or taps it, then ask which cue told them they were accelerating. Judge the first turn only after a player actually reaches it. Watch whether anyone voluntarily retries the same corner to take a different line.

## Hullrot — identify who fired

In the [first-look recording](../runs/discover/hullrot/report.html#frame-12), Enter got the player into the field and the following commands used only W. At [the end of the attempt](../runs/discover/hullrot/screens/012.jpg) there is an enemy attack near the player and the health display reads 87. The model credited the player with a hit. The recorded controls contradict that interpretation. A firing control is required before the tool will credit a shot in this profile.

A [scripted W + F command](../runs/routes/hullrot/report.html#frame-5) produced a visible projectile. The [guided agent](../runs/guided/extra/hullrot/report.html#frame-8) still concentrated on movement and tried Space. This is a useful warning about relying on the model to explore combat even after giving it a manual.

**Decision** · Check the first deliberate aim or fire input separately from first damage and recovery. Ask whether a fresh player wants another encounter to change their approach. Use [Hullrot's expedition protocol](../../hullrot/docs/playtest.md) to check radio calls and crew coordination.

## Pastelle — separate the puzzle rule from getting through the arch

The [first-look agent](../runs/discover/pastelle/report.html) moved toward the left railing after the tutorial appeared. No sampled screen established that it changed the dress. The [guided agent](../runs/guided/retry/pastelle/report.html#frame-7) also went left and stayed by the rail. At [the end](../runs/guided/retry/pastelle/screens/009.jpg) the tutorial still said “on the left.” The dewdrop was left of the door and **right of Elle**.

To check recovery, I replayed the guided inputs and added [one more move](../runs/rail-test/index.html), holding A or D for 54 ticks. The two pre-move images were identical and the program fingerprints matched each other. The D sequence brought Elle to the dye. Its screenshot caught the tutorial in a fade and the detector abstained. The [first repeat with time to settle](../runs/rail-settled/index.html) caught a code change between the two trials. I excluded that pair from the matched comparison.

The [repeat on a single build](../runs/rail-confirm/index.html) used the same 54 ticks of movement and 45 ticks of rest for both directions. Elle starts at the rail in [one](../runs/rail-confirm/option-01/screens/009.jpg) and [the other](../runs/rail-confirm/option-02/screens/009.jpg), though the images differ slightly. After [A](../runs/rail-confirm/option-01/screens/010.jpg) she has a white dress and the original prompt. After [D](../runs/rail-confirm/option-02/screens/010.jpg) her dress is plum and the prompt confirms a match. A single rightward move can recover from this position. The original guided recording predates these replay builds.

In an [early scripted attempt](../runs/routes/pastelle/report.html#frame-7), the reviewer called the dress changed even though the door prompt still asked for plum. The report keeps the disagreement. A [different approach](../runs/second/pastelle/report.html#frame-6) reached the next room.

In [three variations of that approach](../runs/timing/index.html) all three showed a match with the dye. Two showed the next room. The third ended beside an open arch. The [one-input test](../runs/door-sweep/index.html) replayed that third sequence while changing only the fourth hold. The images immediately before this command were identical. The older traces have only Git and entry-file metadata, so unchanged assets and scripts cannot be guaranteed.

Elle reached the next room at 32, 36, 38 and [40 ticks](../runs/door-sweep/hold-040/screens/007.jpg). At [42](../runs/door-sweep/hold-042/screens/007.jpg) and [46](../runs/door-sweep/hold-046/screens/007.jpg), she remained beside the open arch. The positive room detector abstains in those last two cases. The description of her position comes from inspecting the screenshots. This is one approach, with no corrective movement and no test at 41 ticks.

**Decision** · First watch how newcomers recover if they walk past the drop. If they keep moving left, test “Touch the plum drop beside the door” with a separate group. The two attempts here used the same local model. Both could reflect its limitations in tracking relative positions.

If players can explain the color rule yet need several corrections at the open arch, test a modest change to entry guidance or collision tolerance. If they steer through naturally, leave it alone. Ask whether they want to try another puzzle once the rule clicks.

## A fresh check on the scripted routes

The first scripted runs and the subsequent control runs were used to choose visual regions and tolerances. After that tuning, I froze the checks and recorded [one new scripted run per title](../runs/verification/index.html). The [detector-only record](../runs/verification/detectors-only.json) contains those results before any model review. Eleven events matched a visual cue. The remaining check was unknown. All of the targets were expected successes on the scripted routes, so this exercise cannot measure false alarms or establish general accuracy.

The missed signature was Hullrot combat. In the [fresh recording](../runs/verification/hullrot/report.html#frame-6) projectiles travel toward the lower left. The reference crop came from a [shot to the lower right](../runs/routes/hullrot/screens/005.jpg). A subsequent review of all 11 full frames located the shot at [frame 6](../runs/verification/hullrot/screens/006.jpg). The original detector-only result remains unknown. This is why a missed image match alone cannot tell us a weapon failed.

The local games were under development. The Pastelle program fingerprint changed between batch planning and actual launch. Use the fingerprint recorded at launch. The earlier test of approach timing is a separate experiment.

### What happens with the controls released?

I ran [one idle control per game](../runs/idle/index.html) with the same introduction, requested timing and frozen checks. After setup every command was a neutral wait. The [detector record](../runs/idle/detectors-only.json) shows six setup and opening events across the four titles. None of the six later actions or transitions earned a positive match. These checks remain unknown. This is a sanity check on four recordings, without independently labeled negatives.

- In [Nonsense](../runs/idle/nonsense/screens/013.jpg) the glove is still available and the crocodile is waiting at the first stand.
- In [Neon Underground](../runs/idle/neon-underground/screens/012.jpg) other racers have left, while the Night Market sign is still ahead.
- In [Hullrot](../runs/idle/hullrot/screens/010.jpg) an enemy has reached the marine and health reads 46. Combat is visible with no player firing command. I asked the reviewer to examine all 11 frames. It [credited a player attack](../runs/idle/hullrot/review.json) based on the red ring and the player's own loss of health at [frame 7](../runs/idle/hullrot/report.html#frame-7). The input check caught the contradiction and withheld that verdict. The recording shows the player taking damage. It gives no clear evidence of a player shot.
- In [Pastelle](../runs/idle/pastelle/screens/007.jpg) Elle is still in a white dress by the entrance. Its program had changed since the earlier active recording. The other three passive and active build fingerprints matched. I then [repeated the active Pastelle route](../runs/door-confirm/pastelle/report.html#frame-7) on the same build as the idle trial. The movement sequence reached the room with the circular window. The neutral waits did not.

## What the pilot tells us about the tester

**What the reviewer sees matters.** The [first review of the new race](../runs/race-study/discover/neon-underground-attempt-02/history/review-8b67338cace19650.json) sampled course selection and countdown, skipped the garage and claimed it was missed. The [recheck](../runs/race-study/discover/neon-underground-attempt-02/report.html#frame-5) used the same nine-frame budget but prioritized brief visual cues. It included the garage and identified the loadout. The same problem occurred on the guided route. The [old review](../runs/race-study/guided/neon-underground/history/review-91b5ae62455e91b2.json) omitted the garage and marked a miss. Its [recheck](../runs/race-study/guided/neon-underground/report.html#frame-5) identified it. Each pair of reviews used one unchanged recording. Selecting frames with a detector makes the review dependent on that detector, even with the verdict hidden.

**Order can change a prediction.** The [first paired comparison](../runs/pastelle-pair/comparison.html) used two input paths through the same game. The model's choices changed on all four questions on reversal after translating them back to the original labels. The run varied the seed as well as the order. That establishes instability in this example. It cannot isolate a position bias. In the [repeat with seed 83 requested in both orders](../runs/door-pair/comparison.html), the model again reversed its choices about controls, challenge, frustration and enjoyment. The report withheld all four predictions. A fixed requested seed cannot guarantee identical inference. The comparison also changes how the game was played, so no design revision can be credited.

An interrupted recording is preserved but excluded from the evaluated counts. The Godot logs on some Neon and Pastelle trials mention resources still in use during process shutdown. These messages came after the last recorded image. This short-run setup cannot establish long-session resource usage.

Use [the study protocol](method.md) to check the detector against recordings, compare behavior against fresh players, and calibrate experience predictions with independent votes. Treat any automated fun claim as a question for players.
