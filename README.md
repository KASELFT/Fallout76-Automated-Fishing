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

## 演示视频

- [完整游戏画面 + 分析指数（1次成功钓鱼片段）](docs/media/three_cycles_full.mp4)
- [模型视野（仅中心圆盘灰度输入、5 帧历史与模型指数）](docs/media/three_cycles_model.mp4)

---

## 功能特性

- **状态门控**：根据底部提示文字判断阶段，只在真正处于钓鱼 UI 时接管
  - `E) 抛竿` → WAITING：自动抛竿
  - `E) 开始卷线` → BOBBERING：盯浮漂，等待咬钩
  - 声呐圆盘出现 → MINIGAME：控制鼠标跟球
  - 无提示 → IDLE：完全不碰键鼠
- **抛竿前学习鱼饵外观**：每次出现 `E) 抛竿` 时识别挂在鱼竿上的鱼饵（亮色彩色 / 暗色剪影两种极性），
  按挂饵位置判断视角；正常视角使用固定落水带，亮水环境可用浮漂外观模板兜底。
- **抛竿后自动定位浮漂**：
  - 用抛竿前多帧中值保存**落水位置的水面参照**；
  - 抛竿后用连续多帧 `|当前画面 - 水面参照|` 的**时间中值**寻找新出现的稳定异常点（水波高光会随时间抵消）；
  - 结合局部亮块投票与亮水浮漂模板锁定浮漂位置，之后固定中心跟踪。
- **鱼饵管理（启动可选）**：
  - 识别底部当前鱼饵名称（普通鱼饵 / 改良鱼饵 / 卓越鱼饵），自动忽略 ★、原子符号和数量括号；
  - 识别游戏左上/上部提示 **“此鱼饵数量不足。”**；
  - **标准模式（默认）**：检测到鱼饵不足立即停止自动钓鱼；
  - **自动切换模式**：按 D/A 自动切换到下一个有饵的鱼饵，可指定只切某一种或按顺序试完所有鱼饵。
- **多视角支持**：正常视角、反方向视角、看向自己视角（三种固定钓鱼镜头）。
- **光照/位置自适应锁定**：
  - 局部对比度 + 场景自适应彩度 + 挂饵颜色直方图共同给候选亮块评分；
  - 正常视角优先，反向视角需要极强且位置一致的挂饵证据，避免雾天/亮水背景误切视角；
  - 抛竿后水面参照差分中值 + 多帧位置一致性，支持不同位置的浮漂落点；
  - 金黄色亮水/强反光环境使用浮漂外观小块模板（`ml/weights/bobber_tpl_*.png`）兜底。
- **小型灰度咬钩模型（已随仓库提供）**：
  - `ml/weights/bite_model.npz`：`45 → 32(ReLU) → 1(sigmoid)`，约 1500 参数，纯 NumPy 推理；
  - 只使用**锁定浮漂中心圆盘**最近 **5 帧**的灰度残差、中心纹理、帧间运动轨迹，不使用彩色，不看周围环带水面波动；
  - 按当前这杆“浮漂正常浮着”的基线归一化；
  - 咬钩要求**连续完整消失**：
    - `prob ≥ 0.55 且 中心纹理 tx < 0.72`，或 `tx < 0.58` 的强塌陷；
    - 连续保持 ≥ `0.20 秒` 且至少 3 帧；
  - 短暂下沉、小波浪、假咬钩上下浮动不触发；模型缺失或 `--no-bite-model` 时回退纯规则。
  - 鱼饵视频（暗水/金黄色亮水真/假咬钩）已用于训练并重复增强 5 倍，训练 300 轮。
- 按 E 提竿后若未进入小游戏会自动补按一次 E（并留出游戏切换延迟避免重复按键）。
- **小游戏闭环跟球**：
  - 识别圆盘、红色轮廓鱼图标、指针球；
  - 低增益小步相对鼠标控制（默认增益 0.55、单步上限 100px），固定安全中圈半径 `0.60R`，避免光标大步跳动/漂到内外死区；
  - 目标角度带鱼角速度预测提前量；球短暂丢失且进度下降时从最后位置继续微调；
  - 鱼靠近圆心时用红色轮廓识别，避免把指针球/反光误认为鱼。
- **录像与数据记录**：
  - `--record-video`：完整游戏画面 + 分析指数录像；
  - `--record-model-view`：只录模型视野（中心灰度圆盘、5 帧历史、指数）；
  - `--record-log`：逐帧 CSV 记录全部检测指数；
  - `--record-cycles N`：连续录制 N 次完整流程后退出。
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
2. 双击 `run.bat`，启动时选择：
   - `1` 标准钓鱼（默认）：鱼饵数量不足时停止自动钓鱼
   - `2` 自动切换鱼饵：鱼饵不足时自动按 D 切换；随后可输入鱼饵顺序：
     - `all`（默认）：普通鱼饵 → 改良鱼饵 → 卓越鱼饵 依次尝试，全部没饵才停止
     - `improved`：只切换使用改良鱼饵
     - `common,improved,superb` 或中文 `普通,改良,卓越`：按指定顺序切换
   也可以直接命令行传参：
   ```bat
   python autofish.py --bait-mode standard
   python autofish.py --bait-mode auto --bait-order all
   python autofish.py --bait-mode auto --bait-order improved
   ```
3. 切回游戏窗口即可，**不需要按任何其他启动快捷键**。
4. 脚本自动运行：
   - 没在钓鱼 → 控制台显示 IDLE，不碰鼠标/键盘
   - 出现 `E) 抛竿` → 自动学习鱼饵并抛竿
   - 鱼饵不足 → 标准模式停止；自动模式切换鱼饵后继续
   - 出现 `E) 开始卷线` → 等浮漂真正被拖入水下后按 E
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
| `--bait-mode` | `standard` | `standard`：鱼饵不足停止自动钓鱼；`auto`：自动切换鱼饵继续钓 |
| `--bait-order` | `all` | `auto` 模式顺序：`all`=普通→改良→卓越全部尝试；或列表如 `improved`、`improved,superb`（支持中文名） |
| `--pointer-gain` | `0.55` | 小游戏跟球增益；精度优先，小步平滑 |
| `--pointer-max-step` | `100` | 单帧最大相对鼠标增量（像素） |
| `--aim-radius` | `0.60` | 小游戏指针球目标半径（固定安全中圈） |
| `--lead` | `0.06` | 鱼角度预测提前量（秒） |
| `--record-video PATH` | 关 | 录制完整游戏画面 + 分析指数 mp4 |
| `--record-model-view PATH` | 关 | 只录制模型视野 mp4 |
| `--record-log PATH` | 关 | 逐帧输出全部检测指数 CSV |
| `--record-cycles N` | `0` | 连续录制 N 次完整流程后退出 |
| `--record-max-seconds S` | `0` | 录像最长秒数，0=不限 |
| `--fps` | `30` | 循环频率上限 |
| `--bobber-roi` | `auto` | 默认按视角自动选择固定落水区；也可手动指定 `x0,y0,x1,y1` |
| `--bobber-roi auto` | — | 根据抛竿前学到的挂饵位置选择视角落水区 |
| `--bite-model` | `auto` | 小咬钩模型路径；默认 `ml/weights/bite_model.npz`，不存在则回退规则 |
| `--no-bite-model` | 关 | 禁用小咬钩模型，只用规则判定 |
| `--toggle-key` | 空 | 可选手动开关热键 |
| `--self-test` | — | 运行内置自检 |
| `--analyze IMAGE` | — | 离线分析一张截图并输出标注图 |

示例：

```bat
python autofish.py --debug
python autofish.py --bait-mode auto --bait-order all
python autofish.py --bait-mode auto --bait-order all --record-video game.mp4 --record-model-view model.mp4 --record-log metrics.csv --record-cycles 3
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
├─ f76_vision.py            # 视觉识别：提示条、鱼饵名称/不足提示、圆盘、鱼、指针球、浮漂跟踪
├─ f76win.py                # Win32 窗口捕获（PrintWindow）与 SendInput 键鼠
├─ templates/               # UI 模板：提示条、三种鱼饵名称、鱼饵不足提示
├─ ml/                      # 灰度咬钩模型：特征/训练/采集脚本 + 已训练权重 bite_model.npz
├─ docs/
│  ├─ game-analysis.md      # 游戏文件/界面分析记录
│  └─ media/                # 演示视频（压缩版）
├─ tools/
│  └─ extract_ba2.py        # 从游戏 BA2 提取 SWF 的研究工具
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
  - 默认 `--bobber-roi auto` 会自动学习视角并选择正常落水带；
  - 换钓点/视角时程序用抛竿前水面参照差分自动寻找浮漂，无需手动指定坐标；
  - 咬钩只看浮漂中心圆盘连续 5 帧的灰度过程，要求完整消失持续至少 0.20 秒；
  - 可用 `--record-model-view` 与 `--record-log` 查看模型实际输入与逐帧指数。
- **鱼饵**：
  - 标准模式检测到“此鱼饵数量不足。”会停止自动钓鱼；
  - 自动模式会按 `--bait-order` 依次尝试，例如 `--bait-order improved` 只用改良鱼饵，
    `--bait-order all` 会普通→改良→卓越全部试完，全部不足才停止。
- **小游戏跟球**：
  - 精度不足/过冲：保持默认 `--pointer-gain 0.55 --pointer-max-step 100 --aim-radius 0.60`；
  - 不推荐直接加大增益，容易导致光标大幅跳动和边缘死区卡死。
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
