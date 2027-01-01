# Critique Lenses for Game Playtesting

Apply these questions across the game for Full, or inside each request for Targeted. Give both scopes the same scrutiny. Keep unrelated access play separate. Say what you saw in live play, what you found in a read-only review of text or code, what you reproduced and where you are expressing a preference.

## 1. Graphics, Animation & UI (`graphics`, `ui`)

**Single frame.** Can you find your character, threats, interactables and selected menu item at a glance from couch distance? Check text for overlap, edge clipping, size and contrast on busy backgrounds. For fine detail branch from a named save at [1080p](live-tools.md#inspection-at-1080p) and crop the original frame.

- Compare how metal, stone, glass, water, skin and foliage respond to the same light. Check for stretched textures, flickering surfaces, missing or over-dark contact shadows, floating props and feet sinking into the floor.
- Follow structures around corners. Check seams, exposed undersides, missing supports and impossible connections. Do views through openings agree with the space on the other side? Does the art direction carry through the environment, characters, icons and menus?

**Motion.** Use `live strip` for continuous motion and `--burst` for details. Check anticipation, contact and recovery. Look for sliding feet, movement without body motion, sudden pops and clipping mid-move. Compare a clear hit with a near miss. Do shots start where the player aims?

- Follow the camera through movement, turns, transitions and the first frames **after releasing the stick**. Include a neutral interval. Check for a snap, drift or jitter and for prompts and hazards hidden while the player remains visible.
- Compare visible hitches with active FPS in `coverage.json`. Check the scene and resolution before comparing sessions.

**Across screens.** Use `live sheet --novel` to compare regions. What makes each place recognizable? Check whether a new palette masks repeated landmarks, layouts or encounters.

## 2. Dialogue, Writing & Missions (`dialogue`, `mission`)

Compare what appeared on screen with player-facing text and mission data once you reach critique. In Targeted, follow the branches and outcomes inside the request.
- **Sense & continuity**:
  - Does every line make sense in the scene where it appears? Look for characters referencing things that haven't happened, contradicting prior lines, repeating themselves, or breaking the world's rules.
  - Check for untranslated keys, template placeholders (`{player}`, `TODO`, `Lorem`), typos, or cut-off dialogue boxes.
- **Voice & anti-slop** (cross-check `couchmix-slop-check/references/writing.md` if present):
  - Flag bloated exposition walls, generic RPG/sci-fi filler ("in the shadows of a fractured realm..."), unearned melodrama, or repetitive sentence cadence.
  - Preserve deliberate absurdity, surrealism, or dry humor when it fits the game's voice.
- **Missions, objectives & prompts**:
  - Does the stated objective actually match what the player can do right now?
  - Do button prompts match real Couchmix P1 controller bindings (e.g., showing keyboard keys when on gamepad, or displaying a prominent prompt for a secondary button while hiding how to confirm/start)?
  - Are mission transitions clear — when you complete a step, do you immediately know what changed and where to go next?

## 3. Play, Feel, Balance (`balance`, `feel`, `crash`)

- **Learning.** Compare [first impressions](live-tools.md#first-impressions) with the actual results. Which cue led to the wrong prediction? Which useful moves did you find only by probing? During critique, check where the game teaches each move and whether players encounter that lesson in time.
- **Control.** Check deadzones, sensitivity (`@50` versus full tilt with `sweep`), stuck inputs and overloaded buttons. Are damage, successful attacks and pickups unmistakable? Can you see the danger before it hits?
- **Navigation.** Count visits to the map or menus to resolve one decision. Compare displayed directions with actual exits. Hold direction through a transition, reverse immediately and try angled entry. Check invisible barriers, solid-looking surfaces you can cross, and whether moving or rotating platforms carry riders and attached objects.
- **Choices.** Compare the last few encounters. Which changed your tactics? Count real tradeoffs amid repeated inputs or extra menu steps. [Stress-test](adversarial.md) whether a single action wins reliably, a shortcut bypasses a challenge or changing a build alters the result.
- **Pacing and rewards.** Time the waits, backtracking, long approaches and solved work between decisions. What did a detour cost, and was the reward useful or surprising? Capture strong payoffs and likely drags with `campaign moment <camp> add`. Let a person judge the clips.

## 4. Audio

[Cut short clips](live-tools.md#audio-clips) of a quiet passage, a busy encounter and a pause or transition. Listen directly or give the clips to an audio-capable agent, such as Gemini or Neon with audio input enabled. Ask for specific sounds and timestamps. Record only what someone heard.

- Do effects make success, damage and missed actions distinct? Match the sounds to the action on film. Check whether louder effects drown out warnings or speech.
- Can you understand spoken or radio cues in a busy scene? Do lines repeat too often or refer to an objective that's already over?
- Does the music suit the scene? Compare repeated visits and listen through a loop for repetition, abrupt cuts, pops or a gap. Check whether pause and resume change the mix as expected.

Levels, silence, near-full-scale samples and abrupt jumps help select clips. Verify suspected distortion or a loop seam by ear. If nobody can listen, record `--unassessed-listener` with a reason and leave subjective judgments open.
