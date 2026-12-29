# Automated-Fishing (Fallout 76 AutoFish)

Current version: **v1.4.6**

[简体中文](README.md) | **English**

External screen-vision + keyboard/mouse automation for fishing in Fallout 76. It supports only the vanilla A/D wedge minigame, requires no mods, and does not read or modify game memory.

> **Portable build**: download `Automated-Fishing-portable-win64.zip` from [GitHub Releases](https://github.com/KASELFT/Fallout76-Automated-Fishing/releases/latest) and run `run.bat`. Python and pip are not required.
>
> **Before use**
> - Prefer clean, open water without plants, logs or rock reflections;
> - Use a bobber/bait color clearly different from the water and background;
> - Windowed, borderless fullscreen, exclusive fullscreen and common 16:9 resolutions are supported;
> - Automation may violate Bethesda's Terms of Service; use at your own risk.

## Overview

- Detects the bottom prompts `E) Cast` / `E) Reel In`, the minigame dial and the reward label;
- Casts, detects a real bite when the bobber disappears, presses E to hook, and plays the vanilla A/D minigame;
- Manages common/improved/superb bait (stop when empty or switch automatically); supports both the vanilla `鱼饵 - 普通` and text/UI-mod `★ 普通鱼饵` HUD layouts with adaptive UI font scaling;
- Logs catches to `caught_fish.txt`;
- Supports normal, reverse and facing fishing camera views;
- Optional live preview shows the 7x5 (35) circular model views and detection state.

## Models

Pre-trained lightweight weights are included in `ml/weights/`:

1. `landing_model.npz`: locates the bobber landing position, including night/low-contrast scenes;
2. `bite_model.npz`: 7x5 independent blocks distinguish real bobber disappearance from water current and fake-bait motion;
3. `minigame_policy.npz`: chooses release/A/D for the minigame and falls back to the rule controller when confidence is low.

Yellow highlighting and hooking are protected by a visual-disappearance gate: a visible bobber will not light yellow or trigger a hook just because model probability is high.

Details, training and the 37-bait grouped report:

- [ml/README.md](ml/README.md)
- [docs/game-analysis.md](docs/game-analysis.md)
- [docs/bait_group_report.md](docs/bait_group_report.md)

## Demo

- [Full vanilla fishing capture](docs/media/vanilla_demo_full.mp4)
- [Bobber model-view capture](docs/media/vanilla_demo_model.mp4)

![Fishing prompt](docs/media/demo_fishing_waiting.png)

![Vanilla A/D minigame](docs/media/demo_vanilla_minigame.png)

## Requirements

- Windows 10/11;
- Fallout 76 (Steam/Xbox App and Microsoft Store / Game Pass: `Fallout76.exe` and `Project76_GamePass.exe` are supported);
- The portable build bundles Python, NumPy, OpenCV and pywin32; source runs need Python 3.10+ and `requirements.txt`;
- Catch-name OCR uses the built-in `Windows.Media.Ocr`; install the Chinese OCR language pack for best results.

## Usage

Portable:

1. Extract `Automated-Fishing-portable-win64.zip`;
2. Start the game at a fishing spot;
3. Run `run.bat` and choose bait mode and camera view;
4. Switch back to the game.

Source:

```bat
pip install -r requirements.txt
python autofish.py
```

Common options:

```text
python autofish.py --check                 # verify templates/models/OCR
python autofish.py --self-test             # offline self-test
python autofish.py --menu                  # startup menu
python autofish.py --no-preview            # disable live preview
python autofish.py --view auto             # auto/normal/reverse/facing
python autofish.py --bait-mode standard    # stop when bait is empty
python autofish.py --bait-order common     # use common bait only
python autofish.py --minigame-model off    # disable minigame policy model
python autofish.py --no-bite-model         # disable bite model
python autofish.py --debug                 # save debug annotations
python autofish.py --analyze <image>       # analyze a screenshot offline
```

Hotkeys: `Win+F9` quit, `Win+F10` save screenshot.

## Catch Log

`caught_fish.txt` is UTF-8, tab-separated:

```text
time	raw_harvest	calibrated_name	cast_no	hook_no
2026-12-27 00:23:37	罗鱼	红腹雅罗鱼	31	17
2026-12-27 00:32:21	又鱼	镊颌银汉鱼	36	20
2026-12-27 00:33:36	□鱼	黄鮰鱼	37	21
```

- `raw_harvest`: cleaned raw OCR text (may include □ or a truncated tail);
- `calibrated_name`: official fish/newt name; junk is `非鱼类`; unresolved is `未识别`;
- `cast_no`: cast number since program start;
- `hook_no`: hook/reel-trigger number since program start (retries are not double-counted);
- Old two-column logs are upgraded automatically on startup;
- Calibration examples: `茴宀/□鱼 -> 黄鮰鱼`, `罗鱼 -> 红腹雅罗鱼`, `又鱼/汉鱼 -> 镊颌银汉鱼`.

## Repository

```text
autofish.py              main state machine/control/menu/log
f76_vision.py            vision (prompts/model views/bobber/landing/reward label)
f76win.py                capture and input
win_ocr.py               fish-name OCR and calibration
ml/                      model definitions, training and weights
tools/                   portable launcher and analysis tools
templates/               prompt and bait templates
docs/                    technical notes, catch report and media
local_artifacts/         local traces/videos/debug data (not packaged)
```

## Limitations

- Strong glare, plants/logs, fast current or low-contrast bobber colors reduce reliability;
- Game updates, non-Chinese UI or custom HUDs may require template recalibration;
- Only the vanilla A/D wedge minigame is supported;
- If the game window is still not found, the console prints visible window class/title/exe diagnostics for troubleshooting.

## License

See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
