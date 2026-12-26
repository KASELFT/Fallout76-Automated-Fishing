# Automated-Fishing（Fallout 76 AutoFish）

**简体中文** | [English](README.en.md)

> 🖥️ **全屏支持（Fullscreen Supported）**：支持 **窗口 / 无边框全屏 / 独占全屏** 模式，覆盖 1280×720、1600×900、1920×1080、2560×1440、3200×1800、3840×2160 等常见分辨率。全屏下自动使用高速抓屏，遇到黑帧自动切换 `PrintWindow`，并在启动菜单提供“自动 / 独占全屏兼容 / 仅桌面抓屏”三种模式。

> 📦 **免安装便携版（Portable / No install）**：请到 [GitHub Releases](https://github.com/KASELFT/Fallout76-Automated-Fishing/releases/latest) 下载 `Automated-Fishing-portable-win64.zip`（仓库内也保存在 `dist/Automated-Fishing-portable-win64.zip`）。已内置 Python 运行环境、NumPy、OpenCV、pywin32、咬钩模型、识别模板和 OCR 脚本。其他用户只需解压后双击 `run.bat`，**不需要安装 Python，也不需要执行 pip install，也不需要 exe**；只需要《辐射76》游戏本体，**不再要求安装 BetterFishing 模组**（该模组为可选）。便携版 `run.bat` 会自动把内置 `python.exe` 的完整性级别设为 Medium，避免解压到 Downloads 等低完整性目录后 Windows UIPI 静默拦截按键输入。

> 🧩 **两种小游戏模式（自动识别）**：
> - 安装了 **BetterFishing** 模组：使用改进轮盘的**指针球跟球**模式；
> - 未安装 BetterFishing（原版）：自动切换为**原版 A/D 扇形模式**，按 A/D 旋转红色扇形区域，及时按最短方向跟上鱼。
> BetterFishing 现在是可选的；只有指针球模式需要它，原版模式不需要。

> 🎣 **浮漂 / 鱼饵建议**：使用默认浮漂也可以正常识别，但推荐换成**颜色鲜艳、与水面和背景色差较大**的浮漂/鱼饵（例如亮黄、荧光色、红白、亮色等）。在暗水、雾天、阴天或黄昏场景下，色差大的浮漂在“黑白 / 曝光 / 负片”三路落水对照中更容易形成稳定峰值；程序每次抛竿前都会自动重新学习当前浮漂/鱼饵外观，更换后不需要额外改配置。

> ⚠️ **免责声明**：本项目是外部屏幕视觉 + 键鼠模拟工具，不读写游戏内存、不注入 DLL。
> 在《辐射76》中使用自动化脚本可能违反 Bethesda 服务条款，存在账号处罚风险，请自行判断与承担。
> 本项目为个人维护的开源项目，欢迎在 GitHub 提交 issue / PR。

---

## 简介

面向 PC 版《辐射76》的钓鱼自动化助手，**以原版（无模组）模式为主**，同时兼容可选的 **BetterFishing（Nexus #3231）** 模组。

程序通过抓取游戏窗口画面识别钓鱼 UI 状态，再模拟键鼠完成：

- 自动抛竿（出现 `E) 抛竿` 时）
- 浮漂下沉检测与自动提竿（`E) 开始卷线` 阶段）
- **原版小游戏**：识别红色扇形和鱼图标，按最短方向控制 A/D 旋转红色扇形覆盖鱼
- **BetterFishing 可选模式**：检测到改进轮盘的指针球时，自动改用鼠标跟球控制
- 结算后按 E 继续，自动进入下一轮

**启动即运行**：打开脚本后自动监听，不需要按启动快捷键；未检测到钓鱼提示时完全待机（IDLE），
不会移动鼠标或发送按键。

> 原版模式不需要安装 BetterFishing；只有想使用“指针球跟球”模式时才需要安装 BetterFishing。BetterFishing 的详细说明和安装步骤见下方专门章节。

---

## 演示视频

### 最新原版模式实拍素材（当前版本）

- [完整游戏画面实拍：抛竿 → 浮漂锁定 → 原版 A/D 扇形小游戏 → 钓获并自动继续](docs/media/vanilla_demo_full.mp4)
- [浮漂咬钩模型视图实拍（灰度中心圆盘、5 帧历史、模型指数）](docs/media/vanilla_demo_model.mp4)

![原版钓鱼等待界面实拍](docs/media/demo_fishing_waiting.png)

![原版 A/D 扇形小游戏实拍](docs/media/demo_vanilla_minigame.png)

![浮漂咬钩模型输入视图实拍](docs/media/demo_bobber_model.png)

以上素材采集自 2560×1440 游戏画面：完整实拍视频为 1280×720 全画面 + 分析标注；小游戏画面叠加了圆盘/鱼位置标记，模型视图展示咬钩模型实际看到的中心灰度圆盘和 5 帧历史。

### 历史演示

- [完整游戏画面 + 分析指数（1次成功钓鱼片段）](docs/media/three_cycles_full.mp4)
- [模型视野（仅中心圆盘灰度输入、5 帧历史与模型指数）](docs/media/three_cycles_model.mp4)

### 原版（无模组）检测示例

#### 原版小游戏：红色扇形 + 鱼

![原版小游戏红色扇形检测](docs/media/vanilla_dial.png)

原版轮盘上有一个从圆心展开的红色扇形和金色鱼图标。程序识别扇形中心角度与鱼的角度，计算最短角度误差，通过按住/松开 `A`、`D` 旋转扇形覆盖鱼；检测到接近目标时利用扇形角速度提前松键，避免过冲。A/D 方向默认假设 `D` 增大角度、`A` 减小角度，运行中若发现方向相反会自动交换，也可用 `--vanilla-invert` 手动取反。

#### 原版浮漂落水点：黑白 / 曝光 / 负片三路对照 + 多数投票

![原版落水点三路对照与多数投票](docs/media/vanilla_landing_check.png)

抛竿前先记录水面参照；落水后使用六种表示，分别对“抛竿前 vs 落水后”的多帧差异做时间中值（稳定性表示用 25% 分位），再在对应视角的固定窄落水区内找峰值：

1. **黑白**：原始灰度；
2. **曝光**：落水区局部均值/标准差归一化；
3. **负片**：归一化后按 1%–99% 拉伸反相；
4. **颜色彩度**：局部归一化的彩度 `max(R,G,B)-min(R,G,B)`；
5. **局部对比度**：高通（原图 - 高斯模糊），突出小浮漂边缘；
6. **时间稳定性**：多帧灰度差的 25% 分位，压低间歇水波/反光。

此外，对每个候选位置还会做一次**高分“对应位置前后图像块对照”**：

7. **前后图像块对照（最高权重）**：直接取抛竿前参照图和落水后各帧在候选位置附近的图像块，做局部曝光归一化对照，分析主要变化位置是否就在候选中心、中心与环带的差异对比、变化区域紧凑度、时间稳定性与偏移量；该分数以 **×6 高权重**加入候选聚类总分，用于优先选出真正“落水前后发生变化”的位置。E) 开始卷线时记录到的稳定参照位置若与最近的差异投票候选接近（≤约 4% 画面宽 / 至少 35px），会把两者位置取平均作为最终位置，并在最终合并位置重新计算前后图像块高分对照。

- 绿色框是固定落水区，不扩大搜索范围（避免锁定底部 HUD 提示文字）；
- 每种表示独立给出候选峰值、突出度、持续帧数和紧凑度 `compact`；
- 候选质量 = `prominence × compactness`，位置接近的候选聚类；
- 聚类总分 = 各表示质量之和 + `6 × 前后图像块对照分数`；
- 通常由票数最多且总分最高的簇作为落水点；如果单路候选明确强于其他簇（总分 ≥1.5 倍），允许作为“强单票”胜出，避免相关噪声以多票压过干净的紧凑浮漂；
- 旧版示意图（三路对照示例）：`BW (796,520)` 与 `EXP (797,521)` 合并为 2 票 `(797,521)`；`NEG (838,553)` 距离较远被淘汰；
- 新版快照会显示全部六路热力图、投票结果，并在下半部分显示 **HIGH-SCORE BEFORE / AFTER PATCH COMPARISON**（同一位置的落水前参照块、落水后中值块、归一化差异图及主要变化像素十字标记）以及 **MODEL VIEW**（咬钩模型实际看到的灰度中心圆盘、5 帧历史和模型指数）。

### 三种钓鱼视角的浮漂识别示例

抛竿后分别切换到正常、反向、面对玩家三种视角，程序在各自落水区定位浮漂；绿色框为模型 64×64 输入区，青色圆为中心圆盘 `r=26`，右上角为实际灰度输入：

![正常视角](snapshots/bobber_view_normal.png)

![反向视角](snapshots/bobber_view_reverse.png)

![面对玩家视角](snapshots/bobber_view_facing.png)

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
  - 进入 BOBBERING 后先等待浮漂真正落水稳定（默认 2.5 秒，`--bobber-settle` 可调），等待期间丢弃飞线/抛竿动作帧，避免还没落水就提前锁定；
  - 用抛竿前多帧中值保存**落水位置的水面参照**；
  - 抛竿后用连续多帧、六种表示对照寻找新出现的稳定异常点：
    1. 黑白（原始灰度）；
    2. 曝光归一化（按落水区局部均值/标准差消除整体明暗变化）；
    3. 负片（曝光归一化后按 1%–99% 拉伸反相）；
    4. 颜色彩度（局部归一化 `max-min`）；
    5. 局部对比度（高通，突出小浮漂边缘）；
    6. 时间稳定性（多帧差 25% 分位，压低间歇水波）；
  - 每种表示在固定窄落水区内找峰值并检查持续性、紧凑度；
  - 候选按 `prominence × compactness` 质量共同算分，位置接近的聚类；多数簇优先，单路明显更强（≥1.5 倍）可作为强单票；
  - 不扩大落水区（只使用 normal/reverse/facing 各自的固定窄框），避免锁定底部 `E) 开始卷线` 等 HUD 文字；
  - 结合局部亮块投票与亮水浮漂模板兜底，锁定后固定中心跟踪。
- **鱼饵管理（启动菜单选择）**：
  - 命令行先显示 **Automated-Fishing** 立体字、免责声明与 `1 同意单鱼饵 / 2 同意组合 / 3 不同意退出`；
  - 识别当前鱼饵名称（普通 / 改良 / 卓越），自动忽略 ★、原子符号和数量括号；
  - **单鱼饵模式**：只用所选鱼饵；当前不是它会自动按 D 切换，被用完才停止；
  - **组合模式**：普通+改良 / 普通+卓越 / 改良+卓越 / 普通+改良+卓越；当前不在组合内会自动切进组合，某种用完后按顺序切换，全部用完停止；
  - 切换失败或检测到“此鱼饵数量不足。”时不会用错鱼饵继续。
- **多视角支持**：正常视角、反方向视角、看向自己视角（三种固定钓鱼镜头）。
- **光照/位置自适应锁定**：
  - 局部对比度 + 场景自适应彩度 + 挂饵颜色直方图共同给候选亮块评分；
  - 正常视角优先，反向视角需要极强且位置一致的挂饵证据，避免雾天/亮水背景误切视角；
  - 抛竿后水面参照差分中值 + 多帧位置一致性，支持不同位置的浮漂落点；
  - 金黄色亮水/强反光环境使用浮漂外观小块模板（`ml/weights/bobber_tpl_*.png`）兜底；
  - 晴天高饱和橙色水使用彩色/暗体组合检测锁定，并在浮漂随水流漂移 ≥12px 时重新锚定并重学基线。
- **小型灰度咬钩模型（已随仓库提供）**：
  - `ml/weights/bite_model.npz`：`45 → 32(ReLU) → 1(sigmoid)`，约 1500 参数，纯 NumPy 推理；
  - 只使用**锁定浮漂中心圆盘**最近 **5 帧**的灰度残差、中心纹理、帧间运动轨迹，不使用彩色，不看周围环带水面波动；
  - 按当前这杆“浮漂正常浮着”的基线归一化；
  - 咬钩要求**连续完整消失**：
    - `prob ≥ 0.55 且 中心纹理 tx < 0.84`，或 `tx < 0.62` 的强塌陷；
    - 连续保持 ≥ `0.12 秒` 且至少 2 帧，并且画面中浮漂确实消失（不再只依赖模型分数，避免未咬钩提前按 E）；
  - 同时保留“抛竿前水面参照回归 + 模板相关性下降”的规则回退：发光/中性色浮漂（如量子可乐）即使小模型不触发，只要浮漂真实消失也能自动提竿；模型缺失或 `--no-bite-model` 时使用同一规则；
  - 短暂下沉、小波浪、假咬钩上下浮动不触发。
  - 鱼饵视频（暗水/金黄色亮水真/假咬钩）已用于训练并重复增强 5 倍，训练 300 轮。
- 按 E 提竿后若未进入小游戏会自动补按一次 E（并留出游戏切换延迟避免重复按键）。
- **奖励界面识别与钓获记录**：不新增提示模板，直接检测左上角黑色鱼名标签条（如 `★★★ 石斑蝾螈`），只截取完整文字区域（长名字不会被截短），钓上鱼后立即按 E 继续，不再等待圆盘慢慢收起或旧超时逻辑；同时后台调用 Windows 内置 OCR 多尺度多遍识别，并与内置的 52 个官方鱼类/蝾螈名称核对：能匹配就修正为标准名（如 `吸沼鱼→潜沼鱼`、`银汉鱼→镊颌银汉鱼`），匹配不上则保留 OCR 识别到的名字；遇到游戏字体缺字方块（如 `黄□鱼`）会根据槽位和官方名称恢复为 `黄鮰鱼`。结果以“时间 + 鱼名”追加记录到项目根目录 `caught_fish.txt`（UTF-8，制表符分隔；文件已加入 `.gitignore`）。按一次未生效时 0.7 秒后最多补按一次。
- **原版小游戏 A/D 扇形控制**：自动识别红色扇形区域（无 BetterFishing 时），计算鱼相对扇形的角度误差并按最短方向旋转，按住 A/D 并用角速度预测提前松键，覆盖鱼即可；启动/结束/失去前台/退出都会释放按键。
- **小游戏闭环高速跟球（BetterFishing）**：
  - 识别圆盘、红色轮廓鱼图标、指针球；鱼靠近圆心时用红色轮廓 + 金色鱼身校验；
  - 小游戏阶段只抓取轮盘局部区域（4K/高分辨率再降采样检测），近邻搜索失败时自动全轮盘找回指针球；
  - 首次小推力软启动，自动校准“鼠标像素 → 球像素”灵敏度；
  - 时间缩放 PD 控制 + 目标速度前馈 + 相对速度阻尼，鱼持续绕圈时球能主动跟随并纠偏，不产生累积滞后；
  - 目标半径跟随鱼的实际半径并保持球在鱼外侧约 `0.05R`（鱼已经非常靠外圈时约 `0.035R`，目标最高约 `0.985R`），符合“球要稍微靠外圈”的要求；不再把外圈鱼强行拉回中间；球明显超出目标半径或越过外圈时才恢复；
  - 鼠标位移由高频率线程平滑分步释放；鱼进度 ≥0.95 时持续检查圆盘，成功后只按一次 E 继续。
- **自动调试轨迹**：默认记录每帧小游戏坐标、目标/误差/控制量/鼠标输出到 `local_artifacts/trace/<时间戳>/trace.jsonl`，并保存对应轮盘截图 `frames/*.jpg`；只保留最近 3 个会话，可用 `--no-trace` 关闭。
- **钓获日志**：每次成功钓到鱼，将系统时间与 OCR 识别出的鱼名写入根目录 `caught_fish.txt`，例如：
  ```text
  时间	鱼
  2025-01-01 12:00:00	石斑蝾螈
  ```
  OCR 使用 Windows 自带的 `Windows.Media.Ocr`（通过 PowerShell 调用），不需要额外安装 OCR 库；程序内置 52 个官方鱼类/蝾螈名称用于校对，匹配失败时回退为 OCR 原始识别文字；未安装中文 OCR 语言包时鱼名可能记为“未识别”。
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
- 原版游戏即可运行；**BetterFishing 模组（Nexus #3231）为可选**（安装后使用指针球模式，未安装自动走原版 A/D 扇形模式）
- 游戏建议使用 16:9 窗口/无边框窗口，并保持在前台；支持窗口/无边框全屏/全屏，常见 16:9 分辨率（1280×720、1600×900、1920×1080、2560×1440、3200×1800、3840×2160）以及 1920×1200 已验证；21:9 超宽屏尚未做专用落点校准
- 支持**全屏**：无边框全屏直接桌面抓屏；独占全屏/黑帧时自动回退到 `PrintWindow` 窗口内容抓取
  （也可用 `--capture-mode printwindow` 强制，或 `--capture-mode screen` 强制桌面抓屏）

安装依赖：

```bat
python -m pip install -r requirements.txt
```

依赖：`numpy`、`opencv-python-headless`、`pywin32`。

---

## 可选模组：BetterFishing（指针球模式，详细说明）

本项目**不包含、不分发** BetterFishing 模组的文件，需要用户自行从 Nexus Mods 下载安装。

### BetterFishing 模式下程序看到什么

![BetterFishing 指针球检测](docs/media/mod_pointer_dial.png)

安装 BetterFishing 后，轮盘上出现从圆心拉出的鼠标指针“球”（`Dot_mc`）和红色轮廓鱼图标。程序会自动识别为模组模式并改走鼠标跟球：

- 识别圆盘中心/半径、红色轮廓鱼、指针球；鱼靠近圆心时使用红色轮廓 + 金色鱼身校验；
- 首次小推力软启动，自动估计并在线校准“鼠标像素 → 球像素”的灵敏度；
- 时间缩放 PD + 目标速度前馈 + 相对速度阻尼；球贴外圈或角度落后过大时进入恢复；
- 目标半径跟随鱼的实际半径，并保持球位于鱼外侧约 `0.05R`（鱼非常靠外时约 `0.035R`，上限约 `0.985R`），符合“球要稍微靠外圈”的要求；
- 保留球短暂丢失时的有限预测（最多约 15 帧）和全轮盘重新捕获，避免旧位置指令把球越推越偏；
- 也可强制模式：`--game-mode mod`（指针球）或 `--game-mode vanilla`（原版 A/D）；默认 `--game-mode auto` 自动识别。

### 功能与安装

| 项目 | 内容 |
|---|---|
| 名称 | **BetterFishing - Relax and Catch More Fish** |
| 来源 | Nexus Mods #3231（作者 owlyyy）<br>https://www.nexusmods.com/fallout76/mods/3231 |
| 类型 | 《辐射76》`.ba2` 资源包模组（通常只需复制到 `Data` 并写入 `Fallout76Custom.ini`，不需要脚本扩展器） |
| 作用 | 让钓鱼小游戏更轻松：鱼的动作更慢、更可预测，减少突然乱动；其改进后的钓鱼轮盘提供从圆心拉出的指针“球”（`Dot_mc`）机制 |
| 为什么本脚本支持它 | 安装后小游戏自动使用指针球跟球模式；未安装时自动切换原版 A/D 扇形模式（见下方“原版无模组支持”） |

> 模组的功能细节、版本更新和授权以 Nexus Mods 页面为准；版权归原作者 owlyyy 所有，请遵守其页面授权说明与 Bethesda 服务条款。
>
> **原版无模组支持**：未安装 BetterFishing 时，程序会自动检测原版轮盘上的红色扇形区域，通过按住/松开 A、D 键让红色扇形朝鱼的方向旋转，始终选择最短角度方向，并在接近目标时提前松键避免过冲。也可以强制指定模式：`python autofish.py --game-mode vanilla`（原版 A/D）或 `--game-mode mod`（BetterFishing 指针球）；默认 `auto` 自动识别。若 A/D 方向相反，可加 `--vanilla-invert`，运行中也会自动纠正方向。原版测试时请手动移走或禁用 BetterFishing 模组。

### 手动安装步骤（推荐）

安装前请先**完全退出游戏**。

1. **下载模组**
   - 打开 [BetterFishing - Relax and Catch More Fish (Nexus #3231)](https://www.nexusmods.com/fallout76/mods/3231?tab=files)；
   - 选择当前主文件手动下载（Download manually）；
   - 用 7-Zip / WinRAR 解压下载的压缩包。

2. **找到 `.ba2` 文件并复制到游戏 Data 目录**
   - 压缩包内通常有 `ba2 version` 之类的目录，里面是 `BetterFishing.ba2`（如果当前版本有多个 `.ba2`，以压缩包里的说明为准）；
   - 把 `.ba2` 文件复制到游戏安装目录下的 `Data` 文件夹。Steam 版默认类似：
     ```text
     ...\steamapps\common\Fallout76\Data\
     ```
     如果 Steam 库安装在自定义位置，把 `<SteamLibrary>` 替换成你的实际 Steam 库路径：
     ```text
     <SteamLibrary>\steamapps\common\Fallout76\Data\
     ```
     注意：不是 `Documents\My Games\Fallout 76`；那里放的是配置文件。
   - 复制完成后应能看到：
     ```text
     <游戏安装目录>\Data\BetterFishing.ba2
     ```

3. **在 `Fallout76Custom.ini` 中注册 BA2**
   - 配置文件路径：
     ```text
     %USERPROFILE%\Documents\My Games\Fallout 76\Fallout76Custom.ini
     ```
     （通常是 `C:\Users\<用户名>\Documents\My Games\Fallout 76\Fallout76Custom.ini`）
   - **如果该文件不存在**：新建一个文本文件，改名为 `Fallout76Custom.ini`（确保不是 `.txt`），内容写入：
     ```ini
     [Archive]
     sResourceArchive2List = BetterFishing.ba2
     ```
   - **如果该文件已存在**：
     - 已有 `sResourceArchive2List = ...` 这一行时，不要新建重复行或重复 `[Archive]`，直接在原行末尾追加：
       ```ini
       sResourceArchive2List = 原有模组.ba2, BetterFishing.ba2
       ```
     - 如果文件里没有 `[Archive]` 段，则在文件末尾追加：
       ```ini
       [Archive]
       sResourceArchive2List = BetterFishing.ba2
       ```
   - 多个 `.ba2` 模组时用英文逗号分隔；加载顺序通常按列表从左到右。如果当前 BetterFishing 版本包含多个 `.ba2`，把文件名全部写进这一行。
   - 注意是 `sResourceArchive2List`，不是旧版《辐射4》常见的 `sResourceArchiveList2`（写错常见表现为模组不生效）。
   - 保存为 ANSI 或 UTF-8 均可，建议先备份原 `Fallout76Custom.ini`。

4. **验证是否安装成功**
   - 启动游戏，靠近水面进入钓鱼状态；
   - 进入小游戏时观察轮盘是否为 BetterFishing 的改进轮盘（可从圆心拉出指针球）；
   - 确认游戏正常启动、没有出现资源加载错误；
   - 然后运行本项目的 `run.bat`（源码版或免安装 bat 便携版均可）。

5. **卸载方法**
   - 退出游戏；
   - 删除 `<游戏安装目录>\Data\BetterFishing.ba2`；
   - 从 `Fallout76Custom.ini` 的 `sResourceArchive2List` 中删除 `BetterFishing.ba2`（如果之前有备份，直接恢复备份）；
   - 重新启动游戏。

> 说明：Fallout 76 的 Microsoft Store / Xbox 版游戏目录可能受 WindowsApps 权限保护，手动放入 `Data` 和编辑配置可能受限；Steam 或其他可写安装目录版本最容易安装。使用 Vortex 等模组管理器也可以，但请确认管理器最终把 `BetterFishing.ba2` 写入 `Data` 并在 `Fallout76Custom.ini` 中生成了 `sResourceArchive2List`。

---

## 使用方法

1. 启动游戏，进入钓鱼状态（靠近水面按提示进入钓鱼模式）。
2. 双击 `run.bat`，命令行先显示 **Automated-Fishing** 立体字与免责声明，然后必须先完成许可协议确认（直接回车不会继续）：
   - `1` 我已阅读、理解并同意以上免责声明
   - `2` 不同意并退出
   同意后进入功能菜单：
   - `1` 只使用一种鱼饵：选择普通/改良/卓越；当前不是该鱼饵时会自动按 D 切换，用完后停止
   - `2` 多种鱼饵组合：直接选择组合
     - `1` 普通 + 改良
     - `2` 普通 + 卓越
     - `3` 改良 + 卓越
     - `4` 普通 + 改良 + 卓越（默认）
     - 当前不在组合内会自动切换到组合内鱼饵；某种用完后按顺序切换；全部用完停止
   - `3` 查看钓鱼记录（读取根目录 `caught_fish.txt`，显示最近记录后可返回菜单）
   - `4` 退出
   随后选择画面模式：`1` 自动抓屏（窗口/无边框全屏/全屏通用，推荐）、`2` 独占全屏兼容（PrintWindow）、`3` 仅桌面抓屏。
   也可以直接命令行传参：
   ```bat
   python autofish.py --bait-mode auto --bait-order common
   python autofish.py --bait-mode auto --bait-order common,improved
   python autofish.py --bait-mode auto --bait-order common,improved,superb
   python autofish.py --bait-mode standard
   ```
3. 切回游戏窗口即可，**不需要按任何其他启动快捷键**。
4. 脚本自动运行：
   - 没在钓鱼 → 控制台显示 IDLE，不碰鼠标/键盘
   - 出现 `E) 抛竿` → 自动学习鱼饵并抛竿
   - 鱼饵不足 → 单鱼饵模式停止；组合模式按顺序切换到下一种未用完鱼饵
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
| `--capture-mode` | `auto` | 抓屏方式：`auto` 自动（桌面 BitBlt，黑帧回退 PrintWindow）；`screen` 只用桌面抓屏；`printwindow` 只用窗口内容抓取（全屏备用） |
| `--bait-mode` | `standard` | `standard`：鱼饵不足停止自动钓鱼；`auto`：自动切换鱼饵继续钓 |
| `--bait-order` | `all` | `auto` 模式选择：单种如 `common`=只用普通（当前不对会自动切换，用完停止）；组合如 `common,improved`（当前不在组合内自动切换，用完后按顺序切换）；`all`=全部尝试（支持中文名） |
| `--pointer-gain` | `0.55` | 小游戏跟球增益比例（0.55 = 1 倍基准，内部按实际循环频率缩放） |
| `--pointer-max-step` | `100` | 兼容保留参数；当前速度上限按轮盘半径与循环耗时计算 |
| `--aim-radius` | `0.68` | 小游戏目标半径上限比例（下限 `0.30R`，实际跟随鱼半径） |
| `--lead` | `0.03` | 鱼角度预测提前量（秒） |
| `--record-video PATH` | 关 | 录制完整游戏画面 + 分析指数 mp4 |
| `--record-model-view PATH` | 关 | 只录制模型视野 mp4 |
| `--record-log PATH` | 关 | 逐帧输出全部检测指数 CSV |
| `--no-trace` | 关 | 关闭调试轨迹记录（默认开启） |
| `--trace-dir DIR` | `local_artifacts/trace` | 调试轨迹目录：JSONL 记录每帧坐标/控制逻辑，`frames/` 保存对应轮盘截图；仅保留最近 3 个会话 |
| `--trace-max-frames N` | `1500` | 每个会话最多保留多少张轮盘截图（超出轮转删除最旧） |
| `--record-cycles N` | `0` | 连续录制 N 次完整流程后退出 |
| `--record-max-seconds S` | `0` | 录像最长秒数，0=不限 |
| `--fps` | `120` | 主循环频率上限（小游戏使用局部高速抓屏） |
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
├─ f76win.py                # Win32 捕获（窗口/全屏 BitBlt + 黑帧 PrintWindow 回退）与 SendInput 键鼠
├─ f76_io.py                # Unicode 安全图片/录像读写（支持中文路径）
├─ templates/               # UI 模板：抛竿/卷线提示、三种鱼饵名称、鱼饵不足提示
├─ win_ocr.py               # Windows 内置 OCR 调用与鱼名清理
├─ tools/win_ocr.ps1        # Windows.Media.Ocr PowerShell 脚本（钓获截图识别）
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
  - 咬钩判定要求浮漂在画面中真实消失（≥2 帧且持续 ≥0.12 秒），同时支持“水面参照回归 + 模板相关性下降”的规则回退，因此即使发光/中性色浮漂（如量子可乐）不被小模型识别也能自动提竿；仍保留消失证据检查，避免未咬钩提前按 E；
  - 可用 `--record-model-view` 与 `--record-log` 查看模型实际输入与逐帧指数。
- **鱼饵**：
  - 标准模式检测到“此鱼饵数量不足。”会停止自动钓鱼；
  - 自动模式按 `--bait-order` 执行：单个鱼饵如 `common` 会先检查当前鱼饵并自动切换到普通，用完停止；
    组合如 `common,improved` 当前不在组合内会自动切换，用完后按顺序切换，全部不足才停止。
- **高分辨率 / 全屏（含 3840×2160）**：
  - 提示条、鱼饵名称、“鱼饵数量不足”提示检测在 4K 下自动降采样到 1080p 匹配，降低每帧耗时，保证咬钩后能及时按 E；
  - 仍可使用 `--ui-scale 0.9~1.1` 微调 UI 缩放。
- **星号 / 原子等 Tag 翻译模组**：
  - 鱼饵名称同时匹配完整名称和前两个特征字（普通 / 改良 / 卓越），带额外星号或原子符号仍可识别；
  - 若连续按 D 三次（一轮完整鱼饵循环）仍无法确认目标名称，会停止自动切换并按当前鱼饵继续钓鱼，不再无限切换。
- **中文文件夹路径**：
  - 模板、截图、快照、录像、OCR 全部使用 Unicode 安全读写，可将项目或便携版放在中文路径；
  - 便携版 `run.bat` 会设置 `PYTHONUTF8=1`。
- **小游戏跟球**：
  - 跟球偏差/过冲：先看自动生成的 `local_artifacts/trace/<时间戳>/`（JSONL 坐标与控制量 + 对应轮盘截图）；
  - 如修改灵敏度比例，用 `--pointer-gain`（默认 0.55 对应 1×），不建议过大以免高速下抖动。
- **非简体中文界面**：
  - 需要替换 `templates/prompt_cast.png` 与 `templates/prompt_reel.png`
  - 可先用 `--debug` / `--analyze` 截图确认匹配分数。

---

## 已知限制

- 界面文字模板目前为简体中文。
- 钓鱼界面需在前台；切到浏览器会自动暂停发送键鼠。
- 全屏模式：无边框全屏/大多数全屏优化由桌面抓屏直接支持；独占全屏若桌面抓屏返回黑帧，会自动尝试 `PrintWindow`。若两种方式都抓不到（极少数独占全屏/反作弊限制），请改用“无边框全屏”；全屏下若 HUD 字号比例不同，可用 `--ui-scale 0.9~1.1` 微调提示识别。
- 极端光照/强反光/浮漂被遮挡时识别率可能下降；可用 `--debug` 查看 `debug_out/minigame_last.png`、`lure_appearance.png` 等。
- 远程桌面/串流可能改变鼠标增量比例，需要调整 `--pointer-gain`。

---

## 许可

- **本项目的原创代码**：MIT License，详见 [LICENSE](LICENSE)。
- **BetterFishing 模组**：仅作为运行前置依赖引用，不随本项目分发；其版权/许可归原作者 owlyyy 所有，请遵守 Nexus Mods 页面上的授权说明。
- 第三方说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
