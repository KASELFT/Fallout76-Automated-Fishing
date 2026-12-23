# Fallout 76 AutoFish

**English** | [简体中文](README.md)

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

## Features

- **Prompt-gated state machine** (only takes over while the fishing UI is visible):
  - `E) Cast` → `WAITING`: auto-cast
  - `E) Start Reeling` → `BOBBERING`: watch the bobber and wait for a bite
  - Sonar dial appears → `MINIGAME`: closed-loop mouse control
  - No prompt → `IDLE`: do nothing
- **Pre-cast lure learning**: each time `E) Cast` appears, learns the lure hanging on the rod
  (both bright/colourful and dark-silhouette polarities), stores its crop + HSV histogram, and picks
  the fixed landing zone for the current camera view from the hanging-lure position.
- **Multi-view support**: normal view, reverse view, and facing-player view.
- **Lighting-adaptive bite detection**:
  - Local-contrast candidate detection (no fixed brightness threshold)
  - 6-frame temporal median for locking the bobber (removes ripples / rain / fog drift)
  - Normalized template correlation (`TM_CCOEFF_NORMED`) for bite detection, stable across
    day / night / heavy fog brightness changes
- **Closed-loop pointer tracking** in the minigame:
  - Detects dial, fish icon, and the BetterFishing pointer ball
  - Angular-velocity prediction lead
  - Sends relative mouse deltas to snap the ball onto the fish icon and keep following it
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

Install dependencies:

```bat
python -m pip install -r requirements.txt
```

Dependencies: `numpy`, `opencv-python-headless`, `pywin32`.

---

## Usage

1. Start the game and enter fishing mode at the water.
2. Double-click `run.bat`, or run:
   ```bat
   python autofish.py
   ```
3. Switch back to the game window. **No start hotkey is needed.**
4. The tool runs automatically:
   - Not fishing → logs `IDLE`, touches nothing
   - `E) Cast` appears → learns lure and casts
   - `E) Start Reeling` appears → waits for the bobber to sink, then presses E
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
| `--pointer-gain` | `1.5` | Minigame pointer tracking gain; raise to `2.0~3.0` if laggy, lower to `1.0~1.2` if overshooting |
| `--pointer-max-step` | `600` | Max relative mouse delta per frame |
| `--lead` | `0.06` | Fish angular-velocity prediction lead (seconds) |
| `--fps` | `30` | Loop rate cap |
| `--bobber-roi` | `auto` | Auto-select fixed landing zone by camera view, or set `x0,y0,x1,y1` |
| `--toggle-key` | empty | Optional manual toggle hotkey |
| `--self-test` | — | Run built-in self-test |
| `--analyze IMAGE` | — | Analyze an image offline and save an annotated copy |

Examples:

```bat
python autofish.py --debug
python autofish.py --pointer-gain 2.2 --lead 0.08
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
├─ f76_vision.py            # Vision: prompts, dial, fish, pointer ball, lure learning, bobber tracker
├─ f76win.py                # Win32 capture (PrintWindow) and SendInput mouse/keyboard
├─ templates/               # Bottom prompt text templates
├─ tools/
│  └─ extract_ba2.py        # Research helper to extract SWFs from game BA2 archives
├─ docs/
│  └─ game-analysis.md      # Game file / UI analysis notes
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
  - `--bobber-roi auto` picks the landing zone from the hanging lure position.
  - If you change position/view and the landing area differs, set it manually, e.g. `--bobber-roi 0.42,0.55,0.82,0.88`.
- **Minigame pointer**
  - Lagging angle: `--pointer-gain 2.2 --lead 0.08`
  - Overshoot / jitter: `--pointer-gain 1.1`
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
