---
experiments: [photon-shot-noise]
quantities: [ASD, FLAT_FREQ_FRACTION, PSD_NPERSEG]
---
# 光子散粒噪声与探测光

比较平坦频段的噪声功率随探测光变化的趋势。

## 物理图像

简化模型 Var(X) = αP + β 将随光功率 P 变化的部分与近似固定的背景分开。

## 分析口径

[现有分析](../lab_workflows/experiment_modules/photon_shot_noise/analysis_steps.py)取 Welch 平坦段 ASD 的中位数，对重复记录求均值，再将均值的平方对 Probe 控制电压拟合。横轴是电压。

## 下一步

只关心相对趋势时，先看控制电压能否近似代表光功率。要报告每单位光功率的斜率时，再核对这套光路的功率标定。
