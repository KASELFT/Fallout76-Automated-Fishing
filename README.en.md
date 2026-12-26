# Automated-Fishing (Fallout 76 AutoFish)

**English** | [简体中文](README.md)

> 🖥️ **Fullscreen Supported**: works in **windowed, borderless fullscreen and exclusive fullscreen** modes, with verified common resolutions including 1280×720, 1600×900, 1920×1080, 2560×1440, 3200×1800 and 3840×2160. High-speed fullscreen capture is used automatically with a `PrintWindow` black-frame fallback; the startup menu also offers Auto / Exclusive-fullscreen-compatible / Desktop-capture-only modes.

> 📦 **Portable / No-install build**: download `Automated-Fishing-portable-win64.zip` from [GitHub Releases](https://github.com/KASELFT/Fallout76-Automated-Fishing/releases/latest) (also stored at `dist/Automated-Fishing-portable-win64.zip`). It bundles the embedded Python runtime, NumPy, OpenCV, pywin32, bite model, templates and OCR script. Extract and double-click `run.bat`; **no Python installation, pip install or exe is required**. Only the Fallout 76 game itself is required. The portable `run.bat` automatically raises the embedded `python.exe` integrity level to Medium, preventing Windows UIPI from silently blocking key/mouse input when extracted into Low-integrity folders such as Downloads.

> 🧩 **Vanilla A/D wedge minigame**: detects the dial wedge and fish icon, then presses A/D to rotate the wedge onto the fish using the shortest angular direction.

> 🌊 **Fishing spot and bobber selection (important — read first)**:
> - **Prefer a clean, open water surface with no floating debris, water plants, driftwood or rock reflections.** Floating objects, strong glare or complex reflections interfere with bobber locking and minigame recognition.
> - **Use a bobber / lure color completely different from the fishing spot water and background** (for example white, blue or fluorescent colors on bright orange water; bright yellow or red/white on dark water). Do not use a bobber/lure close to the water color.
> - The tool re-learns the current lure/bobber appearance before every cast; no configuration change is needed after swapping it.

> ⚠️ **Disclaimer**: This is an external screen-vision + simulated input tool. It does not read/write game memory or inject DLLs.
> Using automation scripts in Fallout 76 may violate Bethesda's Terms of Service and could lead to account penalties — use at your own risk.
> This is a personal open-source project; issues and PRs are welcome on GitHub.

## Update summary

- **Bite detection now triggers correctly in all views (reverse / facing / after V switch)**: model decisions are no longer disabled for the synthetic post-cast reference.
- **Dedicated bait landing-position model**: scans the current view ROI for the landing patch; real-recording errors ~6.8 px (testpair2) and ~1.4 px (testpair3); used as high-confidence override of the rule detector, default `--landing-model auto`, disable with `off`.
- **Bait action model strengthened**: added short shallow nibble dips, side-to-side sway and rapid jitter negatives; shallow-dip FP 3.5%→1.6%, rapid-jitter FP 1.0%→0%, disappearance recall 96%, floating false triggers 0.
- **Preview white-flash fix**: GDI off-screen double-buffered painting (no per-frame white PatBlt clear).
- **Wedge detection fix**: radial detector now uses signed brightness-redness evidence for both pale-highlighted and red wedges (no longer treats water reflections as a wedge); drift detection is tightened (recalibrate on >=0.045 progress drop or 1 s aligned stall).
- **Minigame policy retrained** with sensor-angle noise augmentation and the latest real failure runs.
- **New minigame A/D control policy**: 16-dim state → 48(ReLU) → 3 actions (release/A/D), trained from simulator expert trajectories plus real debug traces; loaded by default (`--minigame-model auto`) with low-confidence fallback to the rule controller; `--minigame-model off` disables it.
- **Bite model further trained on ordinary water flows and rapid fake-bait jitter**: added varied currents, bobber-in-current, rapid position/brightness oscillation negatives and real disappearance positives; validation false positives: water flow 4.5%→0%, bobber-in-current 35.1%→4.8%, rapid jitter 46.4%→3.3%; disappearance recall 86.7%→96.3%.
- **Automatic sensitivity boost around the locked marker**: model blocks within ~44 px of the locked bobber marker use easier thresholds (about 9 blocks); the rest of the ROI stays conservative; a marker-connected cluster triggers from >=3 blocks / >=0.12 s while other clusters still need >=5 blocks / >=0.14 s.
- **Connected yellow-cluster bite rule**: neighboring active blocks in the 7x5 grid form connected components; a cluster of >=5 blocks sustained for >=0.14 s is a bite, and a large cluster (>=8) triggers even if the water-reference rule disagrees. After visual disappearance is confirmed, a **sustained strong cluster** (>=7 blocks, prob>=0.95, >=0.50 s) triggers the hook; the preview shows the whole yellow cluster and `cluster=N`.
- **Bite model is now a 7×5 = 35-block dense full-ROI ensemble**: the entire landing selection box of the current view is tiled with 64×64 blocks (an extra row/column between every prior pair, edge blocks flush with the box boundary), each with an independent model instance (reference, 5-frame history, floating baseline, probability); any block with a sustained bite triggers the hook.
- **16-bait missed-bite fix**: both misses had bobber-gone evidence (count=0, miss>=2, corr~0.33-0.42, center residual dropped to 39-60% of baseline), but the high-contrast gate required <36% for 2 frames and flowing water held residual around half baseline, so nothing lit yellow. High-contrast now also accepts color/correlation-confirmed absence when center residual <65% of baseline; offline replay: missed casts now have 5/9 passing frames, previously visible-bobber false triggers still blocked.
- **37-bait grouped live test**: 8 groups of 5 (7x5 + 2), full video/trace/group JSON and report in `docs/bait_group_report.md`; 2 catches, 5 minigame entries (3 near-miss fails at 0.940-0.948). No-catch analysis found and fixed: (1) rule hooks bypassed center gate on high-contrast scenes causing 12 false hooks while bobber visible; (2) low-contrast night detection was too late (miss 27-38 frames). High-contrast now trusts center-disk disappearance only; low-contrast triggers fast on miss>=3 & color≈0; rule path also requires visual-disappearance confirmation.
- **Night low-contrast false-yellow fix**: when the floating center-diff baseline is only ~5-7 at night, the old absolute 3.5 floor falsely marked ordinary ripples as disappearance; center-diff gating now only applies when baseline >=8, while low-contrast night relies on color absence + template-correlation drop.
- **Hard-spot night optimization**: landing locator fine-tuned on night/hard accepted landings; visual-disappearance gate tightened with template-correlation confirmation; final live run: 3/3 real bites triggered, 0 false hooks from water/fake motion, failed casts no longer lock onto ripple offset positions.
- **Hard-spot negative mining completed**: added `ml/collect_hard_water.py` (auto-fishing + full-frame recording) and `ml/train_hard_spot.py` (game-outcome weak labels for water/fake negatives and real bites); high-confidence hard-negative rate 13.7%→0.3%; live validation: 3/3 real bites triggered, 0 false hooks from current/fake motion.
- **Circular model view restored**, and the LIVE preview adds `MODEL BLOCKS 7x5`: all 35 regions are shown as circular center-disk model views with probability; **after visual disappearance is confirmed, prob>=0.92 lights yellow directly** (while still visible, high probabilities stay green to avoid false yellow) and offset (yellow = active/triggered block).
- **Vanilla A/D wedge improvements**: radial color/brightness anomaly wedge detection resistant to bright-water reflections; virtual wedge reference calibration; outward-running/progress-drop drift detection with radial re-detection first and sweep fallback; fast-fish angular-velocity feed-forward, adaptive tighter tolerance and early braking.
- **V key and position detection**: background V-key receiver; each fishing start and each V press triggers one view/player-box/ROI/lure-position check; without V the stable view is kept.
- **Successful fishing position memory**: within the same view/session, a landing that reaches the minigame is remembered as an auxiliary bonus but never overrides a clearly confident current peak; cleared on TAB, V view switch, 15 s without fishing, or a cast that fails back to the start prompt.
- **Black/white text recognition**: bottom prompt and bait names use local-contrast black/white stroke masks, so bright reverse-view backgrounds stay recognized; caught-fish OCR adds a black/white variant; landing detection adds a pre/post black/white difference feature.
- **Anti-stuck minigame check**: periodic full-frame dial verification with consecutive-miss exit.
- Vanilla A/D wedge minigame only; runs directly with no extra dependencies.

---

## Overview

A fishing automation assistant for the **vanilla Fallout 76 (PC)** fishing minigame.
It captures the game window, recognizes the fishing UI state from screen pixels, and simulates keyboard/mouse input to:

- Auto-cast when the bottom prompt shows `E) Cast` / `E) 抛竿`
- Detect the bobber being pulled under and auto-hook (`E) Start Reeling` state)
- **Vanilla minigame**: detect the red wedge and fish icon, hold/release A/D to rotate the wedge toward the fish using the shortest direction
- Press E to continue after the result screen and start the next round

**Runs immediately on launch**: no start hotkey is required. When no fishing UI is detected, the tool stays in `IDLE` and does not move the mouse or press any keys.

> This tool supports the vanilla A/D wedge minigame only.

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

### Vanilla detection examples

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

## Models (landing / bait action / minigame control)

Three lightweight pure-NumPy models are bundled under `ml/weights/` (no PyTorch/TensorFlow required):

### 1. Bait landing-position model `landing_model.npz`

- Purpose: locate where the bait lands after casting by scanning the entire active landing selection box;
- Input per candidate: 64x64 patch + pre-cast water reference -> 4x16x16 channels (local contrast, pre/post gray change, colour change, center brightness);
- Structure: `1024 -> 64(ReLU) -> 1(sigmoid)`, ~66k parameters;
- Training (`ml/train_landing.py`): real landing labels + synthetic bobber sprites on real water textures with current/ripple/brightness/noise/rain perturbations;
- Validation: synthetic test acc 0.993 / precision 0.975 / recall 0.983; real testpair2 error 6.8 px, testpair3 error 1.4 px;
- Runtime: coarse ROI scan + local refine; accepts after 2 stable hits or one hit with score >=0.94, taking precedence over the hand detector; falls back to hand rules when unavailable;
- Option: `--landing-model auto|off|path` (default auto).

### 2. Bait action / bite model `bite_model.npz`

- Purpose: distinguish ordinary currents, fake-bait jitter, short dips and real bites;
- Input: 45-dim center-disk grayscale trajectory over the last 5 frames (residual, correlation, peak, center texture, brightness, frame-to-frame motion);
- Structure: `45 -> 32(ReLU) -> 1(sigmoid)`, ~1500 parameters;
- Multi-region: the full landing selection box of the current view is tiled as **7x5 = 35 blocks** (an extra layer between every prior pair, edges flush with the box); each block has an independent reference, 5-frame history, floating baseline and probability;
- Training:
  - original dark/golden true/fake bite videos;
  - `ml/train_waterflow.py` adds varied currents, bobber-in-current, rapid fake-bait jitter, short shallow nibble dips, side sway as negatives and real disappearance positives;
  - validation: ordinary flow FP 0%, bobber-in-current FP 1%, rapid jitter FP 0%, shallow dip FP 1.6%, disappearance recall 96%; real recordings floating false triggers 0;
- Runtime rules:
  - Visual disappearance gate: no yellow trigger while the bobber is still visible (water current / fake bite); after disappearance is confirmed, high-confidence blocks `prob >= 0.92` light yellow directly;
  - Marker-zone auto boost (~44 px / ~9 blocks): `prob >= 0.48 & tx < 0.88` or `prob >= 0.28 & tx < 0.66`; conservative rest: `prob >= 0.72 & tx < 0.78` or `prob >= 0.52 & tx < 0.56`;
  - Connected active components (8-neighborhood): marker cluster >=3 blocks/0.12 s, normal >=5/0.14 s, combined with the visual-disappearance guard;
  - **Sustained strong cluster**: >=7 blocks, `prob >= 0.95`, >=0.50 s triggers directly (works on orange/acid water where colour/center-residual gates fail);
  - Colour-disappearance, water-reference return and template-correlation-drop fallbacks remain;
- Options: `--bite-model auto|off|path`, `--no-bite-model`.

### 3. Minigame A/D control policy `minigame_policy.npz`

- Purpose: play the vanilla A/D wedge minigame;
- 16-dim state: current and predicted fish-vs-wedge error (sin/cos + linear), fish angular velocity, wedge angular velocity, wedge half width, fish progress, held key A/D/none, fast-fish flag, rotation rate;
- 3 actions: `0=release`, `1=A (decrease wedge)`, `2=D (increase wedge)`;
- Structure: `16 -> 48(ReLU) -> 3(softmax)`, ~900 parameters;
- Training (`ml/train_minigame.py`): simulator expert trajectories (~60k steps) + real debug traces + angle-noise augmentation;
- Validation: real trace action recall ~0.96-0.98; simulator closed-loop 160 episodes: expert / policy+fallback / pure policy success 1.000;
- Runtime: loaded by default, uses model when confidence >=0.55; falls back to the rule controller when confidence is low, model missing, or during sweep/recalibration;
- Option: `--minigame-model auto|off|path` (default auto).

Also: wedge detection uses signed radial colour/brightness evidence for pale-highlighted and red wedges; after a progress rise a virtual wedge baseline is used, and slow drift is recalibrated by radial re-detection first, blind sweep as fallback.


## Features

- **Live preview window**: an always-on-top, non-activating window with its own GUI thread (never becomes "Not Responding" when vision/capture stalls):
  - **LIVE view** (default): left = game frame with recognition overlays (state, prompt scores, bait, fixed ROI, **real-time orange player-character bounding box**, bobber lock, dial/fish, wedge direction); the player box is labelled `player normal/reverse/facing` when a silhouette is detected, or `player(est) ...` with the prior box when a dark frame temporarily hides the silhouette; right = circular model view of the current best/triggering block (grayscale center disk, 5-frame history, residual) plus `PROB / TX / HOLD / WD / CD / corr / PATCH / VOTE / LOCK METHOD`; below the preview, `MODEL BLOCKS 7x5` shows all 35 region center-disk model views with per-block probability (yellow = active/triggered);
  - **SNAPSHOT view**: click the top-right `SNAPSHOT` tab to show the complete live `fishing_snapshot.png` content (lure/game view, six landing checks, before/after patch comparison and model view), refreshed at ~3 fps; the `fishing_snapshot.png` file is updated live too; click the top-left `LIVE` tab to return;
  - SNAPSHOT mode resizes automatically (beside the game when windowed; top-right with capture self-masking when fullscreen);
  - Start in snapshot mode with `--preview-mode snapshot`; disable with `--no-preview`.
- **Prompt-gated state machine** (only takes over while the fishing UI is visible):
  - `E) Cast` → `WAITING`: auto-cast
  - `E) Start Reeling` → `BOBBERING`: watch the bobber and wait for a bite
  - Sonar dial appears → `MINIGAME`: A/D wedge control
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
- **Multi-region parallel grayscale bite model (included in this repo)**:
  - `ml/weights/bite_model.npz`: `45 → 32(ReLU) → 1(sigmoid)`, ~1500 params, pure NumPy inference;
  - The entire landing selection box of the current view is tiled into a **7×5 grid of 35 blocks** of 64×64 (an extra model between every adjacent pair horizontally and vertically, edge blocks flush with the ROI boundary);
  - Every block is an independent model instance: independent pre-cast reference, 5-frame history, floating baseline, probability/texture/disappear frames;
  - **ANY block** meeting the bite condition triggers the hook — no longer dependent on the single center block;
  - Each block uses only the center disk over the last 5 frames: grayscale residual, center texture, frame-to-frame motion; no color;
  - Normalized by the current cast's floating baseline;
  - A connected component (8-neighborhood) of >=5 active blocks sustained for >=0.14 s is a bite; a large cluster of >=8 triggers even when the water-reference rule disagrees, and the preview shows the full yellow cluster;
  - Single-block rules still require complete disappearance:
    - High confidence (after visual disappearance confirmation): `prob >= 0.92` lights yellow directly;
    - Conservative area: `prob >= 0.72 & tx < 0.78`, or `prob >= 0.52 & tx < 0.56`; marker-zone boost: `prob >= 0.48 & tx < 0.88` or `prob >= 0.28 & tx < 0.66`;
    - Regular paths require >=0.12-0.14 s sustained plus the visual-disappearance guard;
    - Sustained strong cluster (after visual disappearance confirmation): >=7 blocks, `prob >= 0.95`, >=0.50 s triggers;
  - Rule fallbacks prevent missed hooks when the tiny model or water reference disagrees:
    - **sustained colour disappearance** (coloured bobber pixels below 25% of baseline for >=3 consecutive frames) triggers the hook without requiring water-reference agreement;
    - or pre-cast water-reference return + template-correlation drop;
    - bright/neutral bobbers (e.g. Quantum Cola) still hook when the tiny model does not fire; the same rules apply when the model is missing or `--no-bite-model`;
  - Short dips, small waves, and fake-bite bobbing do not trigger.
  - Trained on dark/golden true/fake bite videos with 5× oversampling and 300 epochs.
- **Vanilla minigame A/D wedge control**:
  - Radial color/brightness anomaly wedge detection (subtract each radius' circular median, average anomaly across radii, pick the best contiguous angular run) resistant to orange/red water reflections;
  - Fish icon prefers the bright pale-gold body under the dark dial filter, red outline as fallback;
  - When fish progress rises, record the wedge reference once and switch to sticky virtual-wedge tracking instead of alternating detection methods;
  - Fast fish following: fish angular-velocity feed-forward, adaptive tighter deadband for fast fish, early braking, short-occlusion key hold;
  - Drift recovery: when the fish runs outward / progress clearly drops, re-detect the real wedge with the radial detector first; fall back to a sweep only if detection stays invalid; re-anchor when progress rises again;
  - Keys are released on pause/end/focus-loss/exit.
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
| `MINIGAME` | Sonar dial, fish icon, wedge | Press A/D to rotate wedge onto fish |
| `REWARD/FAILURE` | Dial disappears, `E) Continue` | Press E, loop back to cast |

- `E) Start Reeling` stays visible from the end of the cast animation until the fish leaves; it is not the bite cue.
- The game confines the system cursor to the central part of the client area, so the controller sends **relative mouse deltas** rather than absolute positions.

More analysis: [docs/game-analysis.md](docs/game-analysis.md).

---

## Requirements

- Windows 10 / 11
- Python 3.10+ (developed on Python 3.11)
- Fallout 76 on PC (current UI language: **Simplified Chinese**; other languages require replacing the bottom prompt templates)
- Vanilla game works out of the box
- Recommended: 16:9 windowed/borderless game window, kept in the foreground
- Fullscreen supported: borderless fullscreen uses desktop capture directly; exclusive fullscreen / black frames auto-fallback to `PrintWindow` (`--capture-mode auto|screen|printwindow`)

Install dependencies:

```bat
python -m pip install -r requirements.txt
```

Dependencies: `numpy`, `opencv-python-headless`, `pywin32`.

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
   - Minigame appears → rotates the wedge with A/D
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
| `--no-trace` | off | Disable automatic debug trace recording (enabled by default) |
| `--trace-dir DIR` | `local_artifacts/trace` | Trace directory: JSONL coordinates/control logic + matching dial screenshots |
| `--trace-max-frames N` | `1500` | Max dial screenshots kept per session (oldest rotated) |
| `--record-video PATH` | off | Record full game view + analysis indices mp4 |
| `--record-model-view PATH` | off | Record model-view-only mp4 |
| `--record-log PATH` | off | Per-frame CSV of all detection indices |
| `--record-cycles N` | `0` | Stop after N complete fishing cycles |
| `--record-max-seconds S` | `0` | Max recording seconds, 0=unlimited |
| `--fps` | `30` | Loop rate cap |
| `--view` | `auto` | Fishing view: `auto` = classify from player screen position; or force `normal` / `reverse` / `facing` |
| `--bobber-roi` | `auto` | Auto-select fixed landing zone by camera view, or set `x0,y0,x1,y1` |
| `--bite-model` | `auto` | Path to tiny bite model; default `ml/weights/bite_model.npz`, falls back to rules when missing |
| `--no-bite-model` | off | Disable the tiny bite model (rules only) |
| `--landing-model` | `auto` | Landing-position model: `auto`, `off` or model path |
| `--minigame-model` | `auto` | Minigame A/D policy: `auto`, `off` or model path |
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
├─ f76_vision.py            # Vision: prompts, bait names/out-of-bait message, dial, fish, wedge, bobber tracker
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
├─ THIRD_PARTY_NOTICES.md   # Third-party credits & notices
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
- **Interfaces with star / atom symbols**
  - Bait matching checks both the full label and the first two distinctive characters (普通 / 改良 / 卓越), tolerating extra star/atom tag symbols.
  - If three D presses (one full bait cycle) still do not confirm the target name, auto-switching stops and fishing continues with the current bait instead of looping forever.
- **Chinese folder paths**
  - Templates, screenshots, snapshots, video recording and OCR all use Unicode-safe IO, so the project/portable folder may live under a Chinese path.
  - The portable `run.bat` sets `PYTHONUTF8=1`.
- **Minigame wedge**
  - If tracking deviates, inspect the automatic `local_artifacts/trace/<timestamp>/` JSONL and matching dial screenshots;
- **Non-Chinese UI**
  - Replace `templates/prompt_cast.png` and `templates/prompt_reel.png`.
  - Use `--debug` / `--analyze` to verify match scores.

---

## Known Limitations

- Prompt templates are currently for Simplified Chinese UI.
- The game must stay in the foreground; switching away pauses input automatically.
- Extreme lighting / strong reflections / partial occlusion may reduce accuracy; use `--debug` and inspect `debug_out/lure_appearance.png` / `minigame_last.png`.

---

## License

- **Original code in this project**: MIT License — see [LICENSE](LICENSE).
- See also [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
