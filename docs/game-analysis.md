# Game Analysis / 游戏文件分析记录

本文记录《辐射76》钓鱼界面与 BetterFishing 模组的分析结论，供维护本项目时参考。

## 1. 游戏自带钓鱼界面

- 游戏界面 SWF：`interface/fishingmenu.swf`，位于游戏的 `SeventySix - Interface.ba2` 中。
- 可用 `tools/extract_ba2.py` 从 `.ba2` 中提取（研究用，提取出的游戏资源不要提交到仓库）。
- 使用 FFDec 反编译可得到：
  - `FishingMenu.as` —— 钓鱼状态机
  - `MinigameDial.as` —— 声呐圆盘绘制
  - `FishingItemData.as`

### 状态机（`gameState`）

| 值 | 名称 | 界面表现 |
|---|---|---|
| 0 | `NONE` | 无 |
| 1 | `ENTERINGFURNITURE` | 进入钓鱼状态 |
| 2 | `WAITING` | 底部提示：`E) 抛竿`、`A/D 切换鱼饵`、`V 切换视角`、`TAB 离开` |
| 3 | `THROWINGLINE` | 抛竿动画，提示条变暗（仅剩离开提示） |
| 4 | `BOBBERING` | 线已入水，一直显示 `E) 开始卷线`，直到时间到或成功提竿 |
| 5 | `MINIGAME` | 显示声呐圆盘（`MinigameDial_mc.visible = true`） |
| 6 | `SUCCESS` | 成功结算界面 |
| 7 | `REWARD_DISPLAY` | 奖励展示，按 `E) 继续` |
| 8 | `FAILURE` | 失败界面，按 `E) 继续` |
| 9 | `TRANSITIONTOWAITING` | 过渡回等待 |
| 10 | `STOPPING` | 收线/停止 |

**关键结论**：`E) 开始卷线` 只是“线已入水”的提示，整个等待咬钩期间都会显示，
不是咬钩信号。鱼咬钩时浮漂会被拉入水下（约 1~1.5 秒窗口），此时按 E 才会进入 `MINIGAME`。

### 客户端发来的 `FishingData` 字段

- `fishAngle`：鱼相对圆心的角度（弧度）
- `fishProgress`：收线进度，0=外圈，1=圆心
- `sliceAngle` / `sliceSize`：收线扇区（判定区）角度与宽度
- `fishInSlice`：鱼是否在当前判定区内
- `joystickDotAngle` / `joystickDotProgress`：玩家输入（摇杆/鼠标）的方向与力度
- `gameState`、`selectedBaitIndex`

### 圆盘几何

`MinigameDial.as` 中鱼的绘制位置：

```text
radius = 15 + (150 - 15) * (1 - fishProgress)     （逻辑像素，圆盘半径 150）
fish_pos = center + radius * (cos(fishAngle), sin(fishAngle))
```

指针球（`Dot_mc`）位置：

```text
dot_pos = center + R * (1 - joystickDotProgress) * (cos(joystickDotAngle), sin(joystickDotAngle))
```

圆盘同心环：外圈金色圆环半径 R；中圈约 0.84R；内圈约 0.25R；圆心轴点。

## 2. BetterFishing（Nexus #3231）的改动

对比原版与 BetterFishing 0.2 的 `fishingmenu.swf`：

| 项目 | 原版 | BetterFishing 0.2 |
|---|---|---|
| 扇区大小显示 | `FishingData.sliceSize` | 固定 `0.25`（90°） |
| 扇区显示角度 | `SliceAngle` | 改为 `FishAngle`（视觉上扇区永远贴着鱼） |
| 鱼图标旋转补间 | 0.2s | 3.2s |
| `WAITING`/`BOBBERING` 进入时 | 无事件 | 派发 `Fishing::Select` 事件 |
| 圆盘位置 | 原版位置 | 代码中有居中逻辑；实测当前版本仍在屏幕右侧 |

实际影响：
- 画面上显示的扇区可能是“假”的（跟着鱼走），不能依赖它判断判定区；
- 鼠标控制表现为圆盘中心的“球”（`Dot_mc`），球需要对准“圆心→鱼图标”的连线；
- 用鼠标控制时，游戏把系统光标限制在客户端中央区域，且指针球由**相对鼠标增量**驱动，
  所以控制应发送相对鼠标移动，而不是 SetCursorPos 绝对定位。

## 3. 提示文字模板

- `templates/prompt_cast.png`：截取自底部 `E) 抛竿` 文字部分（简体中文）
- `templates/prompt_reel.png`：截取自底部 `E) 开始卷线` 文字部分
- 二值化（亮部前景）后用 `TM_CCORR_NORMED` 模板匹配，按窗口高度/1440 比例缩放
- 实测自匹配 1.00，交叉匹配约 0.47~0.52，阈值 0.78

## 4. 鱼饵学习与浮漂咬钩检测

### 抛竿前（WAITING）

- 三种固定镜头下挂饵位置约：正常 `(0.50, 0.36)`、反向 `(0.60, 0.34)`、看向自己 `(0.49, 0.32)`
- 在固定区域 `x 0.38~0.68, y 0.26~0.48` 内同时尝试：
  - 亮色彩色前景（`gray - blur(σ=25) > 10`）
  - 暗色剪影（`blur - gray > 12`）用于昏暗/暖雾场景
- 5×5 开运算去掉细鱼竿，按填充度/相对对比度/周围平滑度/尺寸/彩度评分
- 保存裁剪图与 HSV H-S 颜色直方图，并在抛竿后候选评分中使用直方图相似度
- 根据挂饵横向位置选择视角落水区：
  - 挂饵 x < 0.55（正常/看向自己）：`x 0.42~0.82, y 0.55~0.88`
  - 挂饵 x ≥ 0.55（反向）：`x 0.35~0.58, y 0.62~0.88`

### 线入水后（BOBBERING）

1. 积累 6 帧并计算像素级中值图，过滤水波/雨点/雾漂移；在中值图上做局部对比度候选检测，
   结合学习到的鱼饵颜色直方图锁定浮漂；
2. 从锁定时的中值图裁下浮漂模板（约 96×96，1280 宽缩放坐标）；
3. 每帧用 `TM_CCOEFF_NORMED` 在锁定点附近计算与模板的归一化相关：
   - 浮漂正常浮着：相关约 0.97~0.99
   - 浮漂被拖入水下：相关骤降到约 0.20~0.33
4. 动态阈值由基线相关自适应（约 0.38~0.65），连续 2 帧低相关且两帧平均低于阈值 85%
   → 判定咬钩，按 E；模板以 5% 缓慢融合，适应天色缓慢变化。

## 5. 小游戏跟球控制

- 识别圆盘（外圈金色 + 0.84R/0.25R 灰色同心环 + 中心金色点 + 内部暗色），
  再识别鱼图标（较大金色块）和指针球（较小金色圆点）；
- 目标点 = 圆心 + clamp(鱼半径, 0.22R, 0.86R) × 方向(鱼角度 + 角速度×提前量)；
- 每帧计算 `delta = 目标点 - 指针球位置`，发送相对鼠标增量
  `delta × pointer_gain`（单帧上限 `pointer_max_step`），球会沿直线直接甩向鱼图标；
- 球与鱼重叠时检测不到独立球体，视为已对准并保持，鱼移开后再修正。
