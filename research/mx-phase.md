---
experiments: [mx-standard-rf-phase-sensitivity, mx-sine-control-rf-phase-sensitivity]
quantities: [transfer.fc_hz, transfer.h0_v_per_rad, working_point.noise_slope_v_per_rad, DEFAULT_RESPONSE_FC_HZ]
---
# Mx 相位响应与工作点

用工作点附近的斜率把电压变化折算为相位变化。

## 物理图像

相图近圆时，Y 的局部斜率大小 K₀ ≈ R|cos φ|。[单极点模型](../lab_workflows/experiment_modules/z_chain_common/transfer.py)可用 |H| = H₀/√(1 + (f/fc)²) 描述幅频响应；DEFAULT_RESPONSE_FC_HZ 是指定的模型值，需要实测带宽时看调相频响。加了周期控制后相图塌成线，斜率集中在过零点附近，见[周期控制](periodic-control.md)。

## 分析口径

单路 Y 只反映一个投影。若相图偏离圆形，优先用工作点附近的实测斜率。

## 下一步

若要解释峰位或带宽，先看是否测过频响，再看 X、Y 的相对相位是否随频率变化。
