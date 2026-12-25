# Automated-Fishing (Fallout 76 AutoFish)

**English** | [简体中文](README.md)

> 🖥️ **Fullscreen Supported**: works in **windowed, borderless fullscreen and exclusive fullscreen** modes, with verified common resolutions including 1280×720, 1600×900, 1920×1080, 2560×1440, 3200×1800 and 3840×2160. High-speed fullscreen capture is used automatically with a `PrintWindow` black-frame fallback; the startup menu also offers Auto / Exclusive-fullscreen-compatible / Desktop-capture-only modes.

> 📦 **Portable / No-install build**: download `Automated-Fishing-portable-win64.zip` from [GitHub Releases](https://github.com/KASELFT/Fallout76-Automated-Fishing/releases/latest) (also stored at `dist/Automated-Fishing-portable-win64.zip`). It bundles the embedded Python runtime, NumPy, OpenCV, pywin32, bite model, templates and OCR script. Extract and double-click `run.bat`; **no Python installation, pip install or exe is required**. The game and BetterFishing mod are still required. The portable `run.bat` automatically raises the embedded `python.exe` integrity level to Medium, preventing Windows UIPI from silently blocking key/mouse input when extracted into Low-integrity folders such as Downloads.

> 🧩 **Mod dependency (current version)**: The current version **requires the BetterFishing mod** for minigame pointer tracking. A future version plans to add **vanilla A/D fishing control** so the mod will no longer be required (not implemented yet; refer to future release notes).

> ⚠️ **Disclaimer**: This is an external screen-vision + simulated input tool. It does not read/write game memory or inject DLLs.
> Using automation scripts in Fallout 76 may violate Bethesda's Terms of Service and could lead to account penalties — use at your own risk.
> This is a personal open-source project; issues and PRs are welcome on GitHub.

---

## Overview

A fishing automation assistant for **Fallout 76 (PC)**, designed for the **BetterFishing (Nexus #3231)** mod.
It captures the game window, recognizes the fishing UI state from screen pixels, and simulates keyboard/mouse input to:

> **Required mod**: The minigame pointer tracking relies on the improved fishing dial from
> [BetterFishing - Relax and Catch More Fish (Nexus Mods #3231)](https://www.nexusmods.com/fallout76/mods/3231?tab=description) by owlyyy
> (the pointer ball pulled from the dial center). This project does not redistribute or modify BetterFishing files; all rights belong to its author.

- Auto-cast when the bottom prompt shows `E) Cast` / `E) 抛竿`
- Detect the bobber being pulled under and auto-hook (`E) Start Reeling` state)
- Control the minigame "pointer ball" to follow the fish icon / fishing line
- Press E to continue after the result screen and start the next round

**Runs immediately on launch**: no start hotkey is required. When no fishing UI is detected, the tool stays in `IDLE` and does not move the mouse or press any keys.

---

## Demo Videos

- [Full game view + analysis indices (1 successful catch clip)](docs/media/three_cycles_full.mp4)
- [Model view only (center grayscale disk, 5-frame history, model indices)](docs/media/three_cycles_model.mp4)

### Bobber recognition in the three fishing camera views

After casting, switch between the normal, reverse and facing-player views; the script locates the bobber in each view's landing zone. Green box = 64×64 model input, cyan circle = center disk `r=26`, top-right inset = actual grayscale input:

![Normal view](snapshots/bobber_view_normal.png)

![Reverse view](snapshots/bobber_view_reverse.png)

![Facing-player view](snapshots/bobber_view_facing.png)

---

## Features

- **Prompt-gated state machine** (only takes over while the fishing UI is visible):
  - `E) Cast` → `WAITING`: auto-cast
  - `E) Start Reeling` → `BOBBERING`: watch the bobber and wait for a bite
  - Sonar dial appears → `MINIGAME`: closed-loop mouse control
  - No prompt → `IDLE`: do nothing
- **Pre-cast lure learning**: each time `E) Cast` appears, learns the lure hanging on the rod
  (both bright/colourful and dark-silhouette polarities) and picks the fixed landing zone for the
  current camera view from the hanging-lure position.
- **Bait management (startup menu: agree disclaimer + single bait / combination, or disagree & exit)**:
  - Recognizes the current bait name in the bottom bar (普通/改良/卓越鱼饵), ignoring ★, atom icons and count digits;
  - Detects the "此鱼饵数量不足。" (not enough bait) message;
  - **Single bait**: switches to the selected bait with D if needed and stops when it runs out;
  - **Combination**: common+improved, common+superb, improved+superb, or all three; switches into the combo if needed, rotates after exhaustion and stops when all are exhausted.
- **Multi-view support**: normal view, reverse view, and facing-player view.
- **Lighting/location-adaptive bobber lock**:
  - Local contrast + scene-adaptive chroma + learned hanging-lure histogram score candidate blobs;
  - Normal view is preferred; reverse view requires very strong and position-consistent evidence;
  - Pre-cast water reference + temporal-median `|current - reference|` finds the newly landed bobber at different locations;
  - Golden/bright water uses small bobber appearance templates (`ml/weights/bobber_tpl_*.png`) as fallback.
- **Tiny grayscale bite model (included in this repo)**:
  - `ml/weights/bite_model.npz`: `45 → 32(ReLU) → 1(sigmoid)`, ~1500 params, pure NumPy inference;
  - Uses only the **center disk** around the locked bobber over the last **5 frames**: grayscale residual, center texture, and frame-to-frame motion; no color, no surrounding water rings;
  - Normalized by the current cast's floating baseline;
  - A bite requires the center to stay completely disappeared:
    - `prob ≥ 0.55 and tx < 0.84`, or strong collapse `tx < 0.62`;
    - continuously for ≥ `0.20 s` and at least 3 frames;
  - Short dips, small waves, and fake-bite bobbing do not trigger; falls back to rules when missing or `--no-bite-model`.
  - Trained on dark/golden true/fake bite videos with 5× oversampling and 300 epochs.
- **Closed-loop pointer tracking** in the minigame (OCR catch logging uses multi-pass Windows OCR plus a built-in 52-name official fish/newt list; the ball target follows the fish radius while staying slightly outside it, ~0.05R, and outer-rim fish are no longer pulled back to the centre):
  - Detects dial, red-outline fish icon, and the BetterFishing pointer ball;
  - High-rate local dial capture (downscaled detection at 4K), local search with full-dial ball reacquisition fallback;
  - Online mouse→ball sensitivity calibration, time-scaled PD control, target-velocity feed-forward and relative-velocity damping;
  - Wall escape (ball > `0.86R` pulled back toward `0.55R`), safe target radius clamped to `0.30R–0.68R`;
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
- Recommended: **BetterFishing** mod (Nexus #3231)
- Recommended: 16:9 windowed/borderless game window, kept in the foreground
- Fullscreen supported: borderless fullscreen uses desktop capture directly; exclusive fullscreen / black frames auto-fallback to `PrintWindow` (`--capture-mode auto|screen|printwindow`)

Install dependencies:

```bat
python -m pip install -r requirements.txt
```

Dependencies: `numpy`, `opencv-python-headless`, `pywin32`.

---

## Required Mod: BetterFishing

This project does **not** include or redistribute the BetterFishing mod. Install it yourself from Nexus Mods.

| Item | Details |
|---|---|
| Name | **BetterFishing - Relax and Catch More Fish** |
| Source | Nexus Mods #3231 by owlyyy — https://www.nexusmods.com/fallout76/mods/3231 |
| Type | Fallout 76 `.ba2` archive mod (normally copy into `Data` and register in `Fallout76Custom.ini`; no script extender required) |
| Purpose | Makes the fishing minigame easier and more relaxing: fish move slower and more predictably, with fewer sudden erratic movements; its improved dial provides the pointer "ball" (`Dot_mc`) pulled from the center |
| Why this script needs it | Fish detection, dial localization and pointer-ball control are tuned for BetterFishing's improved dial/ball mechanics; the minigame may not work correctly without it |

> Mod features, versions and licensing are governed by the Nexus Mods page. All rights belong to owlyyy; follow the mod page terms and Bethesda's Terms of Service.
>
> **Roadmap note**: The current v1.0.x release depends on BetterFishing's improved dial/pointer-ball mechanics. A future version plans to add **vanilla A/D fishing control** so the mod will not be required; vanilla A/D support is planned only and not implemented yet.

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
  - Bite detection uses only the center disk over 5 consecutive grayscale frames and requires complete disappearance for at least 0.20 s.
  - Use `--record-model-view` and `--record-log` to inspect the exact model input and per-frame indices.
- **Bait**
  - Standard mode stops when it detects `此鱼饵数量不足。`.
  - Auto mode follows `--bait-order`: single bait like `common` checks the current bait and auto-switches to common, stopping when it runs out;
    combo like `common,improved` auto-switches into the combo, rotates after exhaustion, and stops only when all are exhausted.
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
