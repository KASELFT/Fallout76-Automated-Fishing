# Automated-Fishing（Fallout 76 AutoFish）

当前版本：**v1.4.6**

**简体中文** | [English](README.en.md)

外部屏幕视觉 + 键鼠模拟的《辐射76》自动钓鱼工具，只支持原版 A/D 扇形小游戏，不需要安装任何模组，也不读写游戏内存。

> **便携版**：到 [GitHub Releases](https://github.com/KASELFT/Fallout76-Automated-Fishing/releases/latest) 下载 `Automated-Fishing-portable-win64.zip`，解压后双击 `run.bat` 即可，无需安装 Python 或执行 pip install。
>
> **使用前须知**
> - 尽量选择水面干净、开阔、没有水草/浮木/岩石倒影的钓点；
> - 鱼漂/鱼饵颜色尽量与水面和背景明显区分；
> - 支持窗口、无边框全屏、独占全屏及常见 16:9 分辨率；
> - 使用自动化脚本可能违反 Bethesda 服务条款，风险由使用者自行承担。

## 简介

- 自动识别底部提示：`E) 抛竿`、`E) 开始卷线`、小游戏圆盘、奖励界面；
- 自动抛竿、识别浮漂消失咬钩、按 E 收线、完成原版 A/D 小游戏；
- 自动管理普通/改良/卓越鱼饵，支持用尽停止或自动切换；兼容原版 `鱼饵 - 普通` 和文字/UI mod 的 `★ 普通鱼饵` 两种底部 HUD 布局，并自动适应不同 UI 字号；
- 自动记录钓获到 `caught_fish.txt`；
- 支持正常、反向、面对玩家三种钓鱼视角；
- 运行时可显示实时预览窗口，展示 7×5 共 35 块圆形模型视野与检测结果。

## 三个模型

仓库内置轻量模型权重（`ml/weights/`）：

1. **落水定位模型 `landing_model.npz`**：识别抛竿后的浮漂落水位置，兼容夜间/低对比场景；
2. **鱼饵动作/咬钩模型 `bite_model.npz`**：7×5 共 35 块独立判断浮漂是否真正消失，区分水流、假饵抖动与真实咬钩；
3. **小游戏控制模型 `minigame_policy.npz`**：根据鱼/扇形角度控制松键、A、D，低置信度时自动回退规则控制。

亮黄与提竿受视觉消失门控保护：浮漂仍可见时不会因为模型概率高而亮黄或误提竿；确认消失后才亮黄并触发挥竿。

详细模型说明、训练方法与 37 鱼饵分组测试报告见：

- [ml/README.md](ml/README.md)
- [docs/game-analysis.md](docs/game-analysis.md)
- [docs/bait_group_report.md](docs/bait_group_report.md)

## 演示

- [原版完整流程实拍](docs/media/vanilla_demo_full.mp4)
- [浮漂咬钩模型视图实拍](docs/media/vanilla_demo_model.mp4)

![原版钓鱼等待界面](docs/media/demo_fishing_waiting.png)

![原版 A/D 扇形小游戏](docs/media/demo_vanilla_minigame.png)

## 环境要求

- Windows 10/11；
- 《辐射76》游戏本体（英文/简体中文界面均可）；支持 Steam/Xbox App 与 Microsoft Store / Game Pass（`Fallout76.exe`、`Project76_GamePass.exe`）；
- 便携版已内置 Python 3、NumPy、OpenCV、pywin32；源码运行需 Python 3.10+ 并安装 `requirements.txt`；
- 钓获鱼名记录使用系统自带 `Windows.Media.Ocr`，未安装中文 OCR 语言包时可能记为“未识别”。

## 使用方法

### 便携版

1. 解压 `Automated-Fishing-portable-win64.zip`；
2. 启动游戏并进入钓鱼界面；
3. 双击 `run.bat`，按菜单选择鱼饵模式和钓鱼视角；
4. 切回游戏即可自动运行。

### 源码运行

```bat
pip install -r requirements.txt
python autofish.py
```

常用参数：

```text
python autofish.py --check                 # 检查模板/模型/OCR 环境
python autofish.py --self-test             # 离线自检
python autofish.py --menu                  # 启动菜单
python autofish.py --no-preview            # 关闭实时预览
python autofish.py --view auto             # 视角：auto/normal/reverse/facing
python autofish.py --bait-mode standard    # 鱼饵用完停止（默认）
python autofish.py --bait-order common     # 只用普通鱼饵
python autofish.py --minigame-model off    # 关闭小游戏模型，仅规则控制
python autofish.py --no-bite-model         # 关闭咬钩模型，仅规则判定
python autofish.py --debug                 # 保存调试标注图
python autofish.py --analyze <图片>        # 离线分析截图
```

热键：`Win+F9` 退出，`Win+F10` 保存截图。

## 钓获日志

记录在根目录 `caught_fish.txt`，UTF-8、制表符分隔：

```text
时间	收获	校准名字	第几次钓鱼	第几次收杆
2026-12-27 00:23:37	罗鱼	红腹雅罗鱼	31	17
2026-12-27 00:32:21	又鱼	镊颌银汉鱼	36	20
2026-12-27 00:33:36	□鱼	黄鮰鱼	37	21
```

- `收获`：OCR 清洗后的原始文本，可能含缺字方块或残缺尾部；
- `校准名字`：匹配官方鱼类/蝾螈名称后的标准名；杂物记为 `非鱼类`；无法唯一确定记 `未识别`；
- `第几次钓鱼`：本次启动后第几次抛竿；
- `第几次收杆`：本次启动后第几次咬钩收线/提竿，补按不重复计数；
- 旧的两列日志启动时会自动升级；
- 兼容 `茴宀/□鱼 → 黄鮰鱼`、`罗鱼 → 红腹雅罗鱼`、`又鱼/汉鱼 → 镊颌银汉鱼`。

## 项目结构

```text
autofish.py              主程序（状态机/控制/菜单/日志）
f76_vision.py            视觉识别（提示/圆形模型视野/浮漂/落点/奖励标签）
f76win.py                窗口抓屏与键鼠输入
win_ocr.py               鱼名 OCR 与校准
ml/                      模型定义、训练脚本与权重
tools/                   便携启动与数据分析工具
templates/               底部提示与鱼饵模板
docs/                    技术分析、钓获报告与媒体素材
local_artifacts/         本地轨迹/录像/调试数据（不打包）
```

## 已知限制

- 恶劣反光、水草、浮木、强水流或鱼漂与水面同色会降低识别率；
- 游戏更新、非中文界面或自定义 HUD 可能需要重新校准模板；
- 抓鱼小游戏仅支持原版 A/D 扇形模式；
- 本项目不修改游戏内存，仅通过屏幕识别和键鼠模拟工作；
- 若仍提示找不到窗口，控制台会打印可见窗口的 class/title/exe 信息用于排查。

## 许可

详见 [LICENSE](LICENSE) 与 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
