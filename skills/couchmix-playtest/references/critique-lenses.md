# Critique Lenses for Game Playtesting

Apply these questions across the game for Full, or inside each request for Targeted. Give both scopes the same scrutiny. Keep unrelated access play separate. Say what you saw in live play, what you found in a read-only review of text or code, what you reproduced and where you are expressing a preference.

## 1. Graphics, Animation & UI (`graphics`, `ui`)

Inspect at three scales (matching `couchmix-slop-check`):
- **Single frame (couch readability at 960×540 / 1080p)**:
  - Can you identify the player, active threats, interactables, and selected menu item in <1 second?
  - Are any labels truncated, overlapping, clipped by screen edges, low-contrast against busy backgrounds, or too tiny for couch distance?
  - Look where meshes/sprites meet: ground contact shadows, feet sinking or floating, walls/props clipping through actors, z-fighting, UV stretches, obvious placeholder geometry or harsh lighting seams.
  - Check visual coherence: do HUD panels, fonts, icons, lighting, and world sprites belong to the same world, or do mismatched AI/stock elements stick out?
- **Motion strips (`live strip`)**:
  - Do attacks, jumps, dashes, and shots show clear anticipation, contact, and recovery?
  - Do hitboxes match visible silhouettes? (Check a clear hit vs a near miss!)
  - Does the camera jitter, snap awkwardly, hide the player behind foreground geometry, or lag behind movement?
  - Check `wlproxy` active FPS in `coverage.json`: flag drops well below 60 FPS or heavy hitches.
- **Across screens (`live sheet --novel`)**:
  - Do different rooms, stages, or encounters look meaningfully distinct, or just palette-swapped repeats?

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

- **Game feel & controls**:
  - Do inputs feel responsive and predictable? Check deadzones, analog sensitivity (test `@50` vs full tilt via `sweep`), stuck inputs, or confusingly overloaded buttons.
  - When you hit an enemy, pick up an item, or take damage, is the feedback unmistakable (visual reaction, HUD change, recoil/knockback)?
- **Balance & degenerate strategies**:
  - **Cheese test**: Can you trivialize combat or obstacles by mashing one button, spamming one move, or standing still?
  - **Difficulty curve**: Are early encounters fair and readable, or do off-screen hits, unclear hazards, or sudden damage spikes kill without warning?
  - **Choice value**: Are weapons, characters, routes, or upgrades meaningfully differentiated, or is one strictly dominant / another completely useless?
  - **Economy & pacing**: Does score, health, ammo, currency, or progression feel rewarding, or tedious/broken?
- **Fun**. Give a person a chance to judge promising and frustrating stretches for themselves. Use `campaign moment <camp> add` for at least one Full clip, or for a relevant Targeted clip when useful.
