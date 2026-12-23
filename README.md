# Fallout 76 AutoFish（辐射76 自动钓鱼助手）

**简体中文** | [English](README.en.md)

> ⚠️ **免责声明**：本项目是外部屏幕视觉 + 键鼠模拟工具，不读写游戏内存、不注入 DLL。
> 在《辐射76》中使用自动化脚本可能违反 Bethesda 服务条款，存在账号处罚风险，请自行判断与承担。
> 本项目为个人维护的开源项目，欢迎在 GitHub 提交 issue / PR。

---

## 简介

面向 PC 版《辐射76》的钓鱼自动化助手，适配 **BetterFishing（Nexus #3231）** 模组。
程序通过抓取游戏窗口画面识别钓鱼 UI 状态，再模拟键鼠完成：

> **依赖模组 / Required mod**：本项目的小游戏跟球控制依赖于改进后的钓鱼盘（鼠标指针从圆盘中心拉出"球"的机制），
> 请先安装 [BetterFishing - Relax and Catch More Fish (Nexus Mods #3231)](https://www.nexusmods.com/fallout76/mods/3231?tab=description)（作者 owlyyy）。
> 本项目不分发、不修改 BetterFishing 的文件；相关版权归原作者所有。

- 自动抛竿（出现 `E) 抛竿` 时）
- 浮漂下沉检测与自动提竿（`E) 开始卷线` 阶段）
- 小游戏“跟球”控制（鼠标指针球跟随鱼图标/鱼线）
- 结算后按 E 继续，自动进入下一轮

**启动即运行**：打开脚本后自动监听，不需要按启动快捷键；未检测到钓鱼提示时完全待机（IDLE），
不会移动鼠标或发送按键。

---

## 功能特性

- **状态门控**：根据底部提示文字判断阶段，只在真正处于钓鱼 UI 时接管
  - `E) 抛竿` → WAITING：自动抛竿
  - `E) 开始卷线` → BOBBERING：盯浮漂，等待咬钩
  - 声呐圆盘出现 → MINIGAME：控制鼠标跟球
  - 无提示 → IDLE：完全不碰键鼠
- **抛竿前学习鱼饵外观**：每次出现 `E) 抛竿` 时识别挂在鱼竿上的鱼饵（亮色彩色 / 暗色剪影两种极性），
  记录其裁剪图与 HSV 颜色直方图；按挂饵位置自动判断当前固定视角并选取落水搜索区域。
- **多视角支持**：正常视角、反方向视角、看向自己视角（三种固定钓鱼镜头）。
- **光照自适应**：
  - 局部对比度检测（不用固定亮度阈值）
  - 6 帧时间中值图锁定浮漂（过滤水波/雨点/雾漂移）
  - 归一化模板相关（`TM_CCOEFF_NORMED`）判定咬钩，不易受天亮/天黑/大雾影响
- **小游戏闭环跟球**：
  - 识别圆盘、鱼图标、鼠标指针球
  - 目标点带角速度预测提前量
  - 相对鼠标增量直接把球“甩”向鱼图标并持续跟随
- **自动自检**：`python autofish.py --self-test`
- **离线调试**：`--debug` 保存标注图；`--analyze <图片>` 分析任意截图

---

## 工作原理（简要）

《辐射76》的钓鱼界面是 `Data/*.ba2` 中的 Scaleform 文件 `interface/fishingmenu.swf`。
分析其状态机（`FishingMenu.as` / `MinigameDial.as`）可知：

| 游戏状态 | 界面表现 | 程序动作 |
|---|---|---|
| `WAITING` | 底部 `E) 抛竿`、鱼饵切换、离开 | 学习挂饵外观，按 E 抛竿 |
| `THROWINGLINE` | 抛竿动画，提示变暗 | 等待 |
| `BOBBERING` | 线已入水，显示 `E) 开始卷线`（**不是咬钩信号**） | 跟踪浮漂；浮漂下沉才按 E |
| `MINIGAME` | 出现声呐圆盘、鱼图标、指针球 | 闭环控制鼠标让球对准鱼线 |
| `REWARD/FAILURE` | 圆盘消失，按 `E) 继续` | 按 E 继续，回到抛竿循环 |

- `E) 开始卷线` 从抛竿动画结束一直显示到鱼跑掉，不能当作咬钩；
- BetterFishing 下鼠标控制表现为圆盘中心的“球”（`Dot_mc`），球的位置由相对鼠标移动驱动；
- 游戏会把系统鼠标限制在客户端中央区域，所以控制使用**相对鼠标增量**而不是绝对定位。

更多分析细节见 [docs/game-analysis.md](docs/game-analysis.md)。

---

## 环境要求

- Windows 10 / 11
- Python 3.10+（开发环境 Python 3.11）
- PC 版《辐射76》（当前界面语言：**简体中文**；其他语言需替换底部提示模板）
- 推荐安装 **BetterFishing** 模组（Nexus #3231）
- 游戏建议使用 16:9 窗口/无边框窗口，并保持在前台

安装依赖：

```bat
python -m pip install -r requirements.txt
```

依赖：`numpy`、`opencv-python-headless`、`pywin32`。

---

## 使用方法

1. 启动游戏，进入钓鱼状态（靠近水面按提示进入钓鱼模式）。
2. 双击 `run.bat`，或执行：
   ```bat
   python autofish.py
   ```
3. 切回游戏窗口即可，**不需要按任何启动快捷键**。
4. 脚本自动运行：
   - 没在钓鱼 → 控制台显示 IDLE，不碰鼠标/键盘
   - 出现 `E) 抛竿` → 自动学习鱼饵并抛竿
   - 出现 `E) 开始卷线` → 等浮漂下沉后按 E
   - 进入小游戏 → 自动控制鼠标跟球
5. 退出：`Win+F9`，或关闭控制台窗口。

### 热键

| 按键 | 功能 |
|---|---|
| **Win+F9** | 退出程序 |
| **Win+F10** | 保存当前游戏窗口截图到 `debug_out/` |

启动快捷键已去掉（打开脚本即运行）。若需要手动开关，可自行加 `--toggle-key win+f8`。

### 常用参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--dry-run` | 关 | 只识别并打印状态，不发送键鼠 |
| `--debug` | 关 | 保存标注截图、鱼饵裁剪图到 `debug_out/` |
| `--no-auto-cast` | 关 | 不自动抛竿，只自动提竿/控盘 |
| `--pointer-gain` | `1.5` | 小游戏跟球增益；角度跟不上加到 `2.0~3.0`，过冲减到 `1.0~1.2` |
| `--pointer-max-step` | `600` | 单帧最大相对鼠标增量 |
| `--lead` | `0.06` | 鱼角度预测提前量（秒） |
| `--fps` | `30` | 循环频率上限 |
| `--bobber-roi` | `auto` | 默认按视角自动选择固定落水区；也可手动指定 `x0,y0,x1,y1` |
| `--bobber-roi auto` | — | 根据抛竿前学到的挂饵位置选择视角落水区 |
| `--toggle-key` | 空 | 可选手动开关热键 |
| `--self-test` | — | 运行内置自检 |
| `--analyze IMAGE` | — | 离线分析一张截图并输出标注图 |

示例：

```bat
python autofish.py --debug
python autofish.py --pointer-gain 2.2 --lead 0.08
python autofish.py --analyze your_screenshot.png
```

---

## 自检

```bat
python autofish.py --self-test
```

通过时输出类似：

```text
prompt cast -> cast (cast 1.00 reel 0.47)
prompt reel -> reel (cast 0.51 reel 1.00)
dial: center=(1278.0,716.4) r=197.2 score=1.00
fish: ang=57.8 deg progress=0.28
lure learned: norm=(0.506,0.349) chroma=45.3
bobber: locked=True bite_at=f_0101.jpg
SELF-TEST PASS
```

自检用于验证提示文字模板匹配、声呐圆盘/鱼角度检测、抛竿前鱼饵外观学习、浮漂下沉咬钩判定；
仓库不包含测试素材，缺少本地 `tests/assets/` 时 `--self-test` 会自动跳过。

---

## 项目结构

```text
Fallout76AutoFish/
├─ autofish.py              # 主程序：状态机、热键、输入控制、自检
├─ f76_vision.py            # 视觉识别：提示条、圆盘、鱼、指针球、鱼饵学习、浮漂跟踪
├─ f76win.py                # Win32 窗口捕获（PrintWindow）与 SendInput 键鼠
├─ templates/               # 底部提示文字模板（E) 抛竿 / E) 开始卷线）
├─ tools/
│  └─ extract_ba2.py        # 从游戏 BA2 提取 SWF 的研究工具
├─ docs/
│  └─ game-analysis.md      # 游戏文件/界面分析记录
├─ README.md                # 中文说明（本文件）
├─ README.en.md             # English README
├─ THIRD_PARTY_NOTICES.md   # 第三方依赖/版权说明（BetterFishing、Fallout 76）
├─ requirements.txt
├─ run.bat                  # Windows 启动脚本
└─ LICENSE                  # MIT（仅覆盖本项目原创代码）
```

---

## 调参建议

- **浮漂/咬钩**：
  - 默认 `--bobber-roi auto` 会根据挂饵位置选择落水区；
  - 如果换了站位/视角导致落水位置不同，可手动指定，例如 `--bobber-roi 0.42,0.55,0.82,0.88`。
- **小游戏跟球**：
  - 角度跟不上：`--pointer-gain 2.2 --lead 0.08`
  - 球抖动/越过鱼：`--pointer-gain 1.1`
- **非简体中文界面**：
  - 需要替换 `templates/prompt_cast.png` 与 `templates/prompt_reel.png`
  - 可先用 `--debug` / `--analyze` 截图确认匹配分数。

---

## 已知限制

- 界面文字模板目前为简体中文。
- 钓鱼界面需在前台；切到浏览器会自动暂停发送键鼠。
- 极端光照/强反光/浮漂被遮挡时识别率可能下降；可用 `--debug` 查看 `debug_out/minigame_last.png`、`lure_appearance.png` 等。
- 远程桌面/串流可能改变鼠标增量比例，需要调整 `--pointer-gain`。

---

## 许可

- **本项目的原创代码**：MIT License，详见 [LICENSE](LICENSE)。
- **BetterFishing 模组**：仅作为运行前置依赖引用，不随本项目分发；其版权/许可归原作者 owlyyy 所有，请遵守 Nexus Mods 页面上的授权说明。
- 第三方说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
