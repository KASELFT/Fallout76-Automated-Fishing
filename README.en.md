# Automated-Fishing (Fallout 76 AutoFish)

**English** | [简体中文](README.md)

> 🖥️ **Fullscreen Supported**: works in **windowed, borderless fullscreen and exclusive fullscreen** modes, with verified common resolutions including 1280×720, 1600×900, 1920×1080, 2560×1440, 3200×1800 and 3840×2160. High-speed fullscreen capture is used automatically with a `PrintWindow` black-frame fallback; the startup menu also offers Auto / Exclusive-fullscreen-compatible / Desktop-capture-only modes.

> 📦 **Portable / No-install build**: download `Automated-Fishing-portable-win64.zip` from [GitHub Releases](https://github.com/KASELFT/Fallout76-Automated-Fishing/releases/latest) (also stored at `dist/Automated-Fishing-portable-win64.zip`). It bundles the embedded Python runtime, NumPy, OpenCV, pywin32, bite model, templates and OCR script. Extract and double-click `run.bat`; **no Python installation, pip install or exe is required**. Only the Fallout 76 game itself is required — **the BetterFishing mod is no longer required** (it is optional). The portable `run.bat` automatically raises the embedded `python.exe` integrity level to Medium, preventing Windows UIPI from silently blocking key/mouse input when extracted into Low-integrity folders such as Downloads.

> 🧩 **Two minigame modes (auto-detected)**:
> - With **BetterFishing** installed: pointer-ball tracking mode;
> - Without BetterFishing (vanilla): automatic **vanilla A/D sector mode** — press A/D to rotate the red wedge and follow the fish using the shortest angular direction.
> BetterFishing is now optional; only the pointer-ball mode needs it.

> 🌊 **Fishing spot and bobber selection (important — read first)**:
> - **Prefer a clean, open water surface with no floating debris, water plants, driftwood or rock reflections.** Floating objects, strong glare or complex reflections interfere with bobber locking and minigame recognition.
> - **Use a bobber / lure color completely different from the fishing spot water and background** (for example white, blue or fluorescent colors on bright orange water; bright yellow or red/white on dark water). Do not use a bobber/lure close to the water color.
> - The tool re-learns the current lure/bobber appearance before every cast; no configuration change is needed after swapping it. Applies to both vanilla and BetterFishing modes.

> ⚠️ **Disclaimer**: This is an external screen-vision + simulated input tool. It does not read/write game memory or inject DLLs.
> Using automation scripts in Fallout 76 may violate Bethesda's Terms of Service and could lead to account penalties — use at your own risk.
> This is a personal open-source project; issues and PRs are welcome on GitHub.

## Update summary

- Improved night / dark-scene player view recognition (normal / reverse / facing).
- Background V-key receiver: each fishing start and each V press triggers one position/player-box/landing-ROI/lure-position check; without V the stable view is kept.
- Successful landing-position memory: within the same view and fishing UI session, a landing that reaches the minigame is remembered as an auxiliary bonus, but it never overrides a clearly confident current bobber peak; cleared on TAB exit, V view switch, 15 s without fishing, or a cast that returns to the start prompt without entering the minigame.
- Black/white recognition: bottom prompt text, bait name and caught-fish OCR use black/white Otsu masks; pre/post landing detection adds a black/white difference feature.
- Vanilla minigame improvements: red-wedge filtering against water reflections, virtual wedge calibration when the fish moves toward the centre, fixed A/D direction control, brief occlusion key hold; BetterFishing pointer-ball control preserved.
- Anti-stuck minigame check: periodic full-frame dial verification with consecutive-miss exit so bright-water red reflections cannot leave the state stuck in MINIGAME.

---

## Overview

A fishing automation assistant for **Fallout 76 (PC)**, primarily supporting the **vanilla (no-mod)** game while also supporting the optional **BetterFishing (Nexus #3231)** mod.
It captures the game window, recognizes the fishing UI state from screen pixels, and simulates keyboard/mouse input to:

- Auto-cast when the bottom prompt shows `E) Cast` / `E) 抛竿`
- Detect the bobber being pulled under and auto-hook (`E) Start Reeling` state)
- **Vanilla minigame**: detect the red wedge and fish icon, hold/release A/D to rotate the wedge toward the fish using the shortest direction
- **Optional BetterFishing mode**: when the pointer ball on the improved dial is detected, automatically switch to mouse pointer-ball tracking
- Press E to continue after the result screen and start the next round

**Runs immediately on launch**: no start hotkey is required. When no fishing UI is detected, the tool stays in `IDLE` and does not move the mouse or press any keys.

> Vanilla mode does not need BetterFishing. Only the pointer-ball mode requires it; see the dedicated optional-mod section below.

---

## Demo Videos

![Automated-Fishing](docs/media/promo_cover.png)

### Latest vanilla-mode live captures (current version)

- [Full game view: cast → bobber lock → vanilla A/D wedge minigame → catch and auto-continue](docs/media/vanilla_demo_full.mp4)
- [Bobber bite-model view (grayscale center disk, 5-frame history, model indices)](docs/media/vanilla_demo_model.mp4)

![Vanilla fishing waiting UI](docs/media/demo_fishing_waiting.png)

![Vanilla A/D wedge minigame](docs/media/demo_vanilla_minigame.png)

![Bobber bite-model input view](docs/media/demo_bobber_model.png)

Captured live from a 2560×1440 game client: the full video is 1280×720 with analysis overlay; the minigame frame marks the dial/fish position, and the model view shows the grayscale center disk and 5-frame history used by the bite model.

### Earlier demos

- [Full game view + analysis indices (1 successful catch clip)](docs/media/three_cycles_full.mp4)
- [Model view only (center grayscale disk, 5-frame history, model indices)](docs/media/three_cycles_model.mp4)

### Vanilla (no-mod) detection examples

#### Vanilla minigame: red wedge + fish

![Vanilla red wedge detection](docs/media/vanilla_dial.png)

The vanilla dial shows a translucent red wedge from the centre and a golden fish icon. The script measures the wedge centre angle and fish angle, computes the shortest signed angular error, holds/releases `A` and `D` to rotate the wedge onto the fish, and releases early based on angular velocity. Default mapping assumes D increases the angle and A decreases it; it auto-corrects if reversed (or use `--vanilla-invert`).

#### Vanilla bobber landing: black/white, exposure and negative comparison + majority vote

![Vanilla landing check](docs/media/vanilla_landing_check.png)

Before casting, the tool records a pre-cast water reference. After landing, it compares pre-cast vs post-cast frames in six representations — **black/white (raw grayscale)**, **exposure-normalized**, **negative**, **color chroma**, **local contrast (high-pass)** and **temporal stability (25th percentile across frames)** — finding peaks inside the fixed narrow landing zone for the current camera view:

- The green box is the fixed landing zone; it is never widened (this avoids locking onto the bottom HUD prompt).
- Each representation reports its peak, prominence, hit count and compactness (`compact`).
- Candidate quality = `prominence × compactness`; nearby peaks are clustered and scored jointly.
- **Highest-weight local before/after patch check**: for each candidate location the pre-cast reference and post-cast frames are compared directly in a local patch around that exact position — measuring whether the main change is centered there, center-vs-ring contrast, compactness, temporal stability and offset. This score is added with a **6× weight** to the cluster total. If the E-prompt stable-spot position and the nearest diff-vote candidate are close (within max(35px, 4% of frame width)), their positions are averaged and the patch check is recomputed at the combined final position.
- Cluster total = sum of representation qualities + `6 × before/after patch score`.
- The majority cluster normally wins; a single representation may win only if it is decisively stronger (>=1.5x total), preventing correlated noisy peaks from outvoting a clean compact bobber.
- The illustration shows an earlier three-representation example (`BW (796,520)` + `EXP (797,521)` → 2-vote location `(797,521)`; `NEG (838,553)` rejected); new snapshots display all six panels, a **HIGH-SCORE BEFORE / AFTER PATCH COMPARISON** (pre-cast patch, post-cast median patch, normalized difference map and cross marking the main changed pixel), and a **MODEL VIEW** panel showing the grayscale center disk, 5-frame history and bite-model indices.

### Bobber recognition in the three fishing camera views

After casting, switch between the normal, reverse and facing-player views; the script locates the bobber in each view's landing zone. Green box = 64×64 model input, cyan circle = center disk `r=26`, top-right inset = actual grayscale input:

![Normal view](snapshots/bobber_view_normal.png)

![Reverse view](snapshots/bobber_view_reverse.png)

![Facing-player view](snapshots/bobber_view_facing.png)

---

## Features

- **Live preview window**: an always-on-top, non-activating window with its own GUI thread (never becomes "Not Responding" when vision/capture stalls):
  - **LIVE view** (default): left = game frame with recognition overlays (state, prompt scores, bait, fixed ROI, **real-time orange player-character bounding box**, bobber lock, dial/fish/ball, vanilla wedge direction); the player box is labelled `player normal/reverse/facing` when a silhouette is detected, or `player(est) ...` with the prior box when a dark frame temporarily hides the silhouette; right = what the bite model actually sees — grayscale center disk, 5-frame history, residual, plus `PROB / TX / HOLD / WD / CD / corr / PATCH / VOTE / LOCK METHOD`;
  - **SNAPSHOT view**: click the top-right `SNAPSHOT` tab to show the complete live `fishing_snapshot.png` content (lure/game view, six landing checks, before/after patch comparison and model view), refreshed at ~3 fps; the `fishing_snapshot.png` file is updated live too; click the top-left `LIVE` tab to return;
  - SNAPSHOT mode resizes automatically (beside the game when windowed; top-right with capture self-masking when fullscreen);
  - Start in snapshot mode with `--preview-mode snapshot`; disable with `--no-preview`.
- **Prompt-gated state machine** (only takes over while the fishing UI is visible):
  - `E) Cast` → `WAITING`: auto-cast
  - `E) Start Reeling` → `BOBBERING`: watch the bobber and wait for a bite
  - Sonar dial appears → `MINIGAME`: closed-loop mouse control
  - No prompt → `IDLE`: do nothing
- **Pre-cast lure learning**: each time `E) Cast` appears, learns the lure hanging on the rod
  (both bright/colourful and dark-silhouette polarities) and picks the fixed landing zone for the
  current camera view from the hanging-lure position.
- **Three-view automatic recognition (by on-screen player position)**: the player is anchored at a different screen location in each fishing view; the tool classifies the view and switches to its bobber ROI:
  - `normal`: large player silhouette lower-left (cx ~0.24, reaching the bottom);
  - `reverse`: large player silhouette lower-right (cx ~0.78, reaching the bottom);
  - `facing` / wide: smaller player standing upper-left (cx ~0.20, cy ~0.27) with no large lower-body silhouette;
  - Combines multi-threshold silhouette components + lower-left/lower-right dark-mass ratios + edge texture, so merged dark water or a brighter outfit does not break recognition;
  - Focuses on **player body position for the first/second (normal/reverse) views** (large silhouette lower-left vs lower-right); adds temporal hysteresis (a new view must win 3 consecutive frames over >=0.25 s), so single dark-frame misclassifications no longer make the ROI flap;
  - If the silhouette is temporarily lost in dark water, the current stable view is kept instead of flipping between normal and facing;
  - **Pressing V during BOBBERING**: immediately switch to the new view's landing ROI, discard the stale lock marker, and re-locate the bobber inside the new ROI (stable-spot / dark-water / bright-water detectors, within ~3 frames); the new lock is always inside the new ROI and the old-view water reference is invalidated;
  - After a view switch, a local post-cast water estimate is built by inpainting around the locked bobber, so the model view (REF / CURRENT / 5-frame history / metrics) keeps displaying live; the tiny-model decision is disabled for this synthetic reference to avoid false triggers, while colour-disappearance/rules continue to detect bites;
  - Override with `--view auto|normal|reverse|facing` (the startup menu also offers Auto / Normal / Reverse / Facing); the live preview and snapshot show the detected view;
- **Bait management (startup menu: agree disclaimer + single bait / combination, or disagree & exit)**:
  - Recognizes the current bait name in the bottom bar (普通/改良/卓越鱼饵), ignoring ★, atom icons and count digits;
  - Detects the "此鱼饵数量不足。" (not enough bait) message;
  - **Single bait**: switches to the selected bait with D if needed and stops when it runs out;
  - **Combination**: common+improved, common+superb, improved+superb, or all three; switches into the combo if needed, rotates after exhaustion and stops when all are exhausted.
- **Multi-view support**: normal view, reverse view, and facing-player view.
- **Lighting/location-adaptive bobber lock**:
  - When the `E) Start Reeling` prompt appears the bobber is already floating stably: record that stable reference position immediately (`_stable_spot_lock`); no extra wait by default (`--bobber-settle` defaults to 0, raise only for unusual cast delays);
  - Local contrast + scene-adaptive chroma + learned hanging-lure histogram score candidate blobs;
  - Normal view is preferred; reverse view requires very strong and position-consistent evidence;
  - Pre-cast water reference compared against post-cast frames in six representations: black/white, exposure-normalized, negative, color chroma, local contrast high-pass, and temporal stability (25th percentile);
  - Peaks are clustered by proximity and scored with `prominence × compactness`; majority cluster wins, with a strong-single exception when one candidate is >=1.5x the runner-up;
  - Fixed narrow landing zones per view are never widened (prevents locking onto the bottom HUD prompt);
  - Golden/bright water uses small bobber appearance templates (`ml/weights/bobber_tpl_*.png`) as fallback.
- **Tiny grayscale bite model (included in this repo)**:
  - `ml/weights/bite_model.npz`: `45 → 32(ReLU) → 1(sigmoid)`, ~1500 params, pure NumPy inference;
  - Uses only the **center disk** around the locked bobber over the last **5 frames**: grayscale residual, center texture, and frame-to-frame motion; no color, no surrounding water rings;
  - Normalized by the current cast's floating baseline;
  - A bite requires the center to stay completely disappeared:
    - `prob ≥ 0.55 and tx < 0.84`, or strong collapse `tx < 0.62`;
    - continuously for ≥ `0.12 s` and at least 2 frames, plus real visual disappearance of the bobber (prevents pressing E before a bite);
  - Rule fallbacks prevent missed hooks when the tiny model or water reference disagrees:
    - **sustained colour disappearance** (coloured bobber pixels below 25% of baseline for >=3 consecutive frames) triggers the hook without requiring water-reference agreement;
    - or pre-cast water-reference return + template-correlation drop;
    - bright/neutral bobbers (e.g. Quantum Cola) still hook when the tiny model does not fire; the same rules apply when the model is missing or `--no-bite-model`;
  - Short dips, small waves, and fake-bite bobbing do not trigger.
  - Trained on dark/golden true/fake bite videos with 5× oversampling and 300 epochs.
- **Vanilla minigame A/D wedge control**: detects the red wedge (when BetterFishing is absent), computes the shortest signed fish-vs-wedge angular error, holds/releases A/D with angular-velocity-based early release, and releases keys on pause/end/focus-loss/exit.
- **Closed-loop pointer tracking** in the minigame (OCR catch logging uses multi-pass Windows OCR plus a built-in 52-name official fish/newt list):
  - Detects dial, red-outline fish icon, and the BetterFishing pointer ball;
  - High-rate local dial capture (downscaled detection at 4K), local search with full-dial ball reacquisition fallback;
  - Online mouse→ball sensitivity calibration, time-scaled PD control, target-velocity feed-forward and relative-velocity damping;
  - Target radius follows the fish radius while staying slightly outside it (~0.05R, ~0.035R for very outer fish, capped around 0.985R); outer-rim fish are no longer pulled back to the centre;
  - Limited stale prediction (~15 frames) and state-reset deadlock protection keep the ball recoverable near the rim;
  - Red-outline fish detection with gold-body validation avoids confusing glints/ball with the fish near the center.
- **Automatic debug trace**: records per-frame minigame coordinates and control logic to `local_artifacts/trace/<timestamp>/trace.jsonl` with matching dial screenshots under `frames/` (newest 3 sessions kept; disable with `--no-trace`).
- **Recording tools**:
  - `--record-video`: full game view + analysis indices video;
  - `--record-model-view`: model-view-only video;
  - `--record-log`: per-frame CSV of all detection indices;
  - `--record-cycles N`: stop after N complete fishing cycles.
- **Built-in self-test**: `python autofish.py --self-test`
- **Offline debugging**: `--debug` annotated screenshots, `--analyze IMAGE`

---

## How It Works (Brief)

The Fallout 76 fishing UI is a Scaleform SWF (`interface/fishingmenu.swf`) inside `Data/*.ba2`.
Its state machine (`FishingMenu.as` / `MinigameDial.as`) maps to:

| Game state | UI | Tool action |
|---|---|---|
| `WAITING` | `E) Cast` prompt, bait selector | Learn lure appearance, press E to cast |
| `THROWINGLINE` | Cast animation, hints dim | Wait |
| `BOBBERING` | Line in water, `E) Start Reeling` prompt (**not** a bite signal) | Track bobber; press E only when it submerges |
| `MINIGAME` | Sonar dial, fish icon, pointer ball | Closed-loop mouse tracking |
| `REWARD/FAILURE` | Dial disappears, `E) Continue` | Press E, loop back to cast |

- `E) Start Reeling` stays visible from the end of the cast animation until the fish leaves; it is not the bite cue.
- With BetterFishing, mouse control is represented by the "ball" (`Dot_mc`) at the dial center; its position is driven by relative mouse movement.
- The game confines the system cursor to the central part of the client area, so the controller sends **relative mouse deltas** rather than absolute positions.

More analysis: [docs/game-analysis.md](docs/game-analysis.md).

---

## Requirements

- Windows 10 / 11
- Python 3.10+ (developed on Python 3.11)
- Fallout 76 on PC (current UI language: **Simplified Chinese**; other languages require replacing the bottom prompt templates)
- Vanilla game works out of the box; **BetterFishing (Nexus #3231) is optional** (installed = pointer-ball mode, absent = vanilla A/D wedge mode)
- Recommended: 16:9 windowed/borderless game window, kept in the foreground
- Fullscreen supported: borderless fullscreen uses desktop capture directly; exclusive fullscreen / black frames auto-fallback to `PrintWindow` (`--capture-mode auto|screen|printwindow`)

Install dependencies:

```bat
python -m pip install -r requirements.txt
```

Dependencies: `numpy`, `opencv-python-headless`, `pywin32`.

---

## Optional Mod: BetterFishing (Pointer-Ball Mode, Detailed)

This project does **not** include or redistribute the BetterFishing mod. Install it yourself from Nexus Mods.

### What the tool sees in BetterFishing mode

![BetterFishing pointer ball detection](docs/media/mod_pointer_dial.png)

With BetterFishing installed, the dial shows the mouse pointer ball (`Dot_mc`) pulled from the centre together with a red-outlined fish icon. The tool automatically switches to mouse pointer-ball tracking:

- Detects dial centre/radius, red-outline fish and the pointer ball; validates the gold fish body when near the centre;
- Small initial shove then online mouse-pixel → ball-pixel sensitivity calibration;
- Time-scaled PD + target-velocity feed-forward + relative-velocity damping; recovery when near the rim or lagging too far;
- Target radius follows fish radius while staying slightly outside it (~0.05R, ~0.035R near the rim, max ~0.985R);
- Limited stale-position prediction (about 15 frames) and full-dial reacquisition prevent runaway commands from pushing the ball to the rim;
- Force a mode with `--game-mode mod` (pointer ball) or `--game-mode vanilla` (vanilla A/D); default `--game-mode auto` detects automatically.

### Features and installation

| Item | Details |
|---|---|
| Name | **BetterFishing - Relax and Catch More Fish** |
| Source | Nexus Mods #3231 by owlyyy — https://www.nexusmods.com/fallout76/mods/3231 |
| Type | Fallout 76 `.ba2` archive mod (normally copy into `Data` and register in `Fallout76Custom.ini`; no script extender required) |
| Purpose | Makes the fishing minigame easier and more relaxing: fish move slower and more predictably, with fewer sudden erratic movements; its improved dial provides the pointer "ball" (`Dot_mc`) pulled from the center |
| Why this script supports it | When installed, the minigame automatically uses pointer-ball tracking; when absent it uses vanilla A/D wedge mode |

> Mod features, versions and licensing are governed by the Nexus Mods page. All rights belong to owlyyy; follow the mod page terms and Bethesda's Terms of Service.
>
> **Vanilla (no-mod) support**: without BetterFishing, the tool detects the red wedge on the vanilla dial and holds/releases A/D to rotate it toward the fish using the shortest angular direction, releasing early based on measured angular velocity. Force a mode with `--game-mode vanilla|mod|auto` (default `auto`); use `--vanilla-invert` if A/D direction is reversed (also auto-corrected at runtime). For vanilla testing, temporarily remove or disable BetterFishing manually.

### Manual Installation (Recommended)

Fully exit the game before installing.

1. **Download the mod**
   - Open [BetterFishing - Relax and Catch More Fish (Nexus #3231)](https://www.nexusmods.com/fallout76/mods/3231?tab=files);
   - Choose the current main file and download manually;
   - Extract the downloaded archive with 7-Zip / WinRAR.

2. **Copy the `.ba2` into the game's `Data` folder**
   - The archive usually contains a folder such as `ba2 version` with `BetterFishing.ba2` (if the current version ships multiple `.ba2` files, follow the archive's own readme);
   - Copy the `.ba2` file(s) into the game's `Data` folder, typically:
     ```text
     ...\steamapps\common\Fallout76\Data\
     ```
     or `<your Fallout76 install folder>\Data\`.
   - Do **not** copy it into `Documents\My Games\Fallout 76` — that folder is for the INI configuration.
   - Result:
     ```text
     <game install folder>\Data\BetterFishing.ba2
     ```

3. **Register the BA2 in `Fallout76Custom.ini`**
   - File path:
     ```text
     %USERPROFILE%\Documents\My Games\Fallout 76\Fallout76Custom.ini
     ```
   - If the file does **not** exist, create it (make sure it is not `.txt`) with:
     ```ini
     [Archive]
     sResourceArchive2List = BetterFishing.ba2
     ```
   - If the file **already exists** and has `sResourceArchive2List = ...`, do not add a duplicate line/section; append at the end of that existing line:
     ```ini
     sResourceArchive2List = ExistingMod.ba2, BetterFishing.ba2
     ```
   - If it exists but has no `[Archive]` section, append:
     ```ini
     [Archive]
     sResourceArchive2List = BetterFishing.ba2
     ```
   - Use English commas to separate multiple `.ba2` files; if this BetterFishing version ships several `.ba2` files, list all of them.
   - The key is `sResourceArchive2List` (not the Fallout 4 key `sResourceArchiveList2`; a wrong key is a common reason the mod does not load).
   - Back up your existing `Fallout76Custom.ini` first.

4. **Verify**
   - Launch the game and enter fishing mode; the minigame should show BetterFishing's improved dial with the center pointer ball;
   - Then start this tool's `run.bat` (source or bat portable build).

5. **Uninstall**
   - Exit the game;
   - Delete `<game install folder>\Data\BetterFishing.ba2`;
   - Remove `BetterFishing.ba2` from `sResourceArchive2List` in `Fallout76Custom.ini` (or restore your backup);
   - Restart the game.

> Microsoft Store / Xbox versions may live under protected WindowsApps folders; manual `Data` + INI installation may be restricted there. Steam/writable installs are easiest. Vortex or other mod managers can also be used, but verify that `BetterFishing.ba2` ends up in `Data` and `sResourceArchive2List` is written in `Fallout76Custom.ini`.

---

## Usage

1. Start the game and enter fishing mode at the water.
2. Double-click `run.bat`; choose at startup:
   - `1` Use a single bait type: choose common / improved / superb; if the current bait differs it auto-switches with D; stops when that bait runs out
   - `2` Bait combination: choose directly
     - `1` common + improved
     - `2` common + superb
     - `3` improved + superb
     - `4` common + improved + superb (default)
     - Switches into the combination if the current bait is not in it, rotates after one runs out, and stops when all are exhausted
   CLI equivalents:
   ```bat
   python autofish.py --bait-mode auto --bait-order common
   python autofish.py --bait-mode auto --bait-order common,improved
   python autofish.py --bait-mode auto --bait-order common,improved,superb
   python autofish.py --bait-mode standard
   ```
3. Switch back to the game window. **No other start hotkey is needed.**
4. The tool runs automatically:
   - Not fishing → logs `IDLE`, touches nothing
   - `E) Cast` appears → learns lure and casts
   - Out of bait → standard mode stops; auto mode switches bait and continues
   - `E) Start Reeling` appears → waits for the bobber to actually be pulled under, then presses E
   - Minigame appears → tracks the pointer ball
5. Exit with `Win+F9`, or close the console window.

### Hotkeys

| Key | Action |
|---|---|
| **Win+F9** | Exit the program |
| **Win+F10** | Save a screenshot of the game window to `debug_out/` |

The start hotkey has been removed (runs on launch). For an optional manual toggle, add `--toggle-key win+f8`.

### Options

| Option | Default | Description |
|---|---|---|
| `--dry-run` | off | Detect and print only; send no input |
| `--preview` | on | Show the always-on-top live recognition + model-view preview window (default on; does not steal game focus) |
| `--no-preview` | off | Disable the live preview window (for headless runs/recording) |
| `--preview-mode` | `live` | Initial preview view: `live` recognition + model; `snapshot` live-updating `fishing_snapshot.png` content (click `SNAPSHOT`/`LIVE` in the window to switch) |
| `--debug` | off | Save annotated frames / lure crop to `debug_out/` |
| `--no-auto-cast` | off | Do not auto-cast; only auto-hook/control |
| `--bait-mode` | `standard` | `standard`: stop when out of bait; `auto`: switch bait automatically |
| `--bait-order` | `all` | Auto mode selection: single bait like `common` (auto-switch to it, stop when empty); combo like `common,improved` (auto-switch into combo, rotate on exhaustion); `all` = try all (Chinese names accepted) |
| `--pointer-gain` | `0.55` | Tracking gain scale (0.55 = 1× baseline, time-scaled internally) |
| `--pointer-max-step` | `100` | Legacy compatibility parameter; speed cap now follows radius/dt |
| `--aim-radius` | `0.68` | Upper target-radius ratio (lower bound `0.30R`, follows fish radius) |
| `--no-trace` | off | Disable automatic debug trace recording (enabled by default) |
| `--trace-dir DIR` | `local_artifacts/trace` | Trace directory: JSONL coordinates/control logic + matching dial screenshots |
| `--trace-max-frames N` | `1500` | Max dial screenshots kept per session (oldest rotated) |
| `--record-video PATH` | off | Record full game view + analysis indices mp4 |
| `--record-model-view PATH` | off | Record model-view-only mp4 |
| `--record-log PATH` | off | Per-frame CSV of all detection indices |
| `--record-cycles N` | `0` | Stop after N complete fishing cycles |
| `--record-max-seconds S` | `0` | Max recording seconds, 0=unlimited |
| `--lead` | `0.06` | Fish angular-velocity prediction lead (seconds) |
| `--fps` | `30` | Loop rate cap |
| `--view` | `auto` | Fishing view: `auto` = classify from player screen position; or force `normal` / `reverse` / `facing` |
| `--bobber-roi` | `auto` | Auto-select fixed landing zone by camera view, or set `x0,y0,x1,y1` |
| `--bite-model` | `auto` | Path to tiny bite model; default `ml/weights/bite_model.npz`, falls back to rules when missing |
| `--no-bite-model` | off | Disable the tiny bite model (rules only) |
| `--toggle-key` | empty | Optional manual toggle hotkey |
| `--self-test` | — | Run built-in self-test |
| `--analyze IMAGE` | — | Analyze an image offline and save an annotated copy |

Examples:

```bat
python autofish.py --debug
python autofish.py --bait-mode auto --bait-order all
python autofish.py --bait-mode auto --bait-order all --record-video game.mp4 --record-model-view model.mp4 --record-log metrics.csv --record-cycles 3
python autofish.py --analyze your_screenshot.png
```

---

## Self-Test

```bat
python autofish.py --self-test
```

Expected output:

```text
prompt cast -> cast (cast 1.00 reel 0.47)
prompt reel -> reel (cast 0.51 reel 1.00)
dial: center=(1278.0,716.4) r=197.2 score=1.00
fish: ang=57.8 deg progress=0.28
lure learned: norm=(0.506,0.349) chroma=45.3
bobber: locked=True bite_at=f_0101.jpg
SELF-TEST PASS
```

It validates prompt templates, dial/fish detection, pre-cast lure learning, and bobber bite detection.
The repository does not include test assets; if local `tests/assets/` is absent, `--self-test` skips automatically.

---

## Repository Structure

```text
Fallout76AutoFish/
├─ autofish.py              # Main app: state machine, hotkeys, input control, self-test
├─ f76_vision.py            # Vision: prompts, bait names/out-of-bait message, dial, fish, pointer ball, bobber tracker
├─ f76win.py                # Win32 foreground screen BitBlt capture (no redraw/flicker) and SendInput
├─ f76_io.py                # Unicode-safe image/video IO (Chinese path support)
├─ templates/               # UI templates: prompts, 3 bait names, out-of-bait message
├─ ml/                      # Grayscale bite model: features/training/collection scripts + included weights
├─ docs/
│  ├─ game-analysis.md      # Game file/UI analysis notes
│  └─ media/                # Demo videos (compressed)
├─ tools/
│  └─ extract_ba2.py        # Research helper to extract SWFs from game BA2 archives
├─ README.md                # Chinese README
├─ README.en.md             # English README (this file)
├─ THIRD_PARTY_NOTICES.md   # Third-party credits & notices (BetterFishing, Fallout 76)
├─ requirements.txt
├─ run.bat                  # Windows launcher
└─ LICENSE                  # MIT (original code only)
```

---

## Tuning Tips

- **Bobber / bite**
  - `--bobber-roi auto` learns the view and selects the normal landing band automatically.
  - When changing spots/views, the pre-cast water reference difference finds the bobber automatically; no manual coordinates needed.
  - Bite detection requires the bobber to visibly disappear (>=2 frames for >=0.12 s) and also falls back to a rule path using water-reference return + template-correlation drop, so bright/neutral bobbers (e.g. Quantum Cola) still hook automatically even if the tiny model does not fire; the disappearance guard prevents pressing E before a real bite.
  - Use `--record-model-view` and `--record-log` to inspect the exact model input and per-frame indices.
- **Bait**
  - Standard mode stops when it detects `此鱼饵数量不足。`.
  - Auto mode follows `--bait-order`: single bait like `common` checks the current bait and auto-switches to common, stopping when it runs out;
    combo like `common,improved` auto-switches into the combo, rotates after exhaustion, and stops only when all are exhausted.
- **High resolution / fullscreen (including 3840×2160)**
  - Prompt, bait-name and out-of-bait message detection automatically downscales 4K frames to 1080p for matching, cutting per-frame cost so the hook key is pressed in time.
  - `--ui-scale 0.9~1.1` remains available for HUD scale tweaks.
- **Star / atom tag translation mods**
  - Bait matching checks both the full label and the first two distinctive characters (普通 / 改良 / 卓越), tolerating extra star/atom tag symbols.
  - If three D presses (one full bait cycle) still do not confirm the target name, auto-switching stops and fishing continues with the current bait instead of looping forever.
- **Chinese folder paths**
  - Templates, screenshots, snapshots, video recording and OCR all use Unicode-safe IO, so the project/portable folder may live under a Chinese path.
  - The portable `run.bat` sets `PYTHONUTF8=1`.
- **Minigame pointer**
  - If tracking deviates, inspect the automatic `local_artifacts/trace/<timestamp>/` JSONL and matching dial screenshots;
  - Keep `--pointer-gain 0.55` as baseline; overly large gains can still introduce jitter at high rate.
- **Non-Chinese UI**
  - Replace `templates/prompt_cast.png` and `templates/prompt_reel.png`.
  - Use `--debug` / `--analyze` to verify match scores.

---

## Known Limitations

- Prompt templates are currently for Simplified Chinese UI.
- The game must stay in the foreground; switching away pauses input automatically.
- Extreme lighting / strong reflections / partial occlusion may reduce accuracy; use `--debug` and inspect `debug_out/lure_appearance.png` / `minigame_last.png`.
- Remote desktop/streaming may change relative mouse scaling; adjust `--pointer-gain`.

---

## License

- **Original code in this project**: MIT License — see [LICENSE](LICENSE).
- **BetterFishing mod**: referenced only as a runtime prerequisite; not bundled. Its code/assets remain the property of its author (owlyyy) under the permissions stated on its Nexus Mods page.
- See also [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
