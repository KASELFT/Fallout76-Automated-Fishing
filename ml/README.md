# 灰度咬钩小模型

模型已接入主程序，权重随仓库提供：

```text
ml/weights/bite_model.npz
```

结构：`45 → 32(ReLU) → 1(sigmoid)`，约 1500 个参数，纯 NumPy 推理，不依赖 PyTorch/TensorFlow。

## 模型看什么

只看锁定浮漂**中心圆盘**（在 64×64 小块内半径约 26px 的圆），最近 **5 帧**连续过程，完全不用彩色，也不看周围环带的水面波浪：

- 5 帧中心圆盘灰度残差比、相关度偏移、峰值差比（15 维）
- 5 帧中心圆盘 Laplacian / 梯度 / 标准差 / 平均亮度轨迹（20 维）
- 4 个相邻帧中心圆盘灰度运动量（4 维）
- 最小残差、残差趋势、当前/最小中心纹理、最大运动量、运动趋势（6 维）

所有特征按当前这一杆“浮漂正常浮着”时的基线归一化。

## 咬钩判定

运行时要求**连续完整消失**（不是单帧抖动）：

```text
条件 A：prob >= 0.55 且 中心纹理 tx < 0.84
条件 B：tx < 0.62 的强纹理塌陷
并且连续保持 >= 0.20 秒、至少 3 帧
```

短暂下沉、小波浪、假咬钩上下浮动不会触发。

## 文件组成

- `features.py`：灰度中心圆盘 45 维连续特征提取、数据增强
- `collect_data.py`：实时录制 `ref_*.jpg`（抛竿前水面参照）+ `line_*.jpg`（线入水全程）；也支持导入已有序列
- `import_videos.py`：把真/假咬钩对焦视频转成 64×64 中心小块训练序列
- `train_bite_model.py`：纯 NumPy 训练、合成沉下样本、亮度/噪声/雨丝增强

## 训练数据

仓库不包含体积较大的原始帧数据（`ml/data/` 已 gitignore）。当前本地训练集包括：

- 暗水真/假咬钩对焦视频：`bite_01`、`fake_01`
- 金黄色亮水真/假咬钩对焦视频：`bite_02`、`fake_02`
- 多个真实全屏钓鱼录像序列：干天、雨天、换钓点、亮水、金色亮水等（含真实咬钩与全浮着负样本）

训练命令：

```bat
python ml/train_bite_model.py --epochs 300 --hidden 32 --video-repeat 5
```

视频序列重复增强 5 倍，最终约 6400 个训练样本；训练集准确率/召回率约 1.000。

## 录像查看模型视野

主程序支持直接导出模型视野与逐帧指数：

```bat
python autofish.py --bait-mode auto --bait-order all ^
  --record-model-view model_view.mp4 ^
  --record-video game_view.mp4 ^
  --record-log metrics.csv ^
  --record-cycles 3
```

演示视频（连续 3 次成功钓鱼）：

- [完整游戏画面 + 分析指数](../docs/media/three_cycles_full.mp4)
- [模型视野（中心圆盘 / 5 帧历史 / 指数）](../docs/media/three_cycles_model.mp4)

## 权重说明

`ml/weights/` 下仅跟踪极小文件：

- `bite_model.npz`（约 10 KB）
- `bobber_tpl_*.png`（亮水浮漂外观模板，约 3 KB/张）

其余临时文件与 `ml/data/` 不入库。
