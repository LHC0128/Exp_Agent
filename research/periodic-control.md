---
experiments: [mx-sine-control-field-optimization, mx-rf-amplitude-sensitivity-scan, mx-sine-control-rf-phase-sensitivity, mx-standard-rf-phase-sensitivity, rf-phase-sensitivity]
quantities: [slope_v_per_rad, floor_urad, band_urad, Z_CTRL_SINE_VPP, Y_RF_VPP, beta]
runs:
  z_amplitude_peak: mx_sine_control_field_optimization/1214_183127_mx_sine_ctrl_opt
  sine_vs_pulse_noise: mx_sine_control_rf_phase_sensitivity/1215_091920_mx_sine_phase_noise
  paired_scan_1: mx_rf_amplitude_sensitivity_scan/1215_203941_mx_rf_amp
  paired_scan_2: mx_rf_amplitude_sensitivity_scan/1216_162300_mx_rf_amp
updated: 2026-12-18
---
# 周期控制突破静态 Mx 的相位斜率天花板

论文主线：加一个与射频同频的 z 控制场，打破静态 Mx 的时间平移对称性，强载波下相位斜率随 Ω_rf/Γ 线性增长。实验用正弦控制，±π 脉冲放附录。

## 物理图像

- **静态 Mx 有天花板。** 静场、泵浦、弛豫都不随时间变，改射频相位 φ 等于平移时间原点，所以 Z(φ) = Z(0)·e^{iφ}：相图是圆，各处斜率都等于半径。纵向饱和让半径在 Ω_rf = 2Γ 时最大，为 |C|P₀/(2√2)，之后按 1/Ω_rf 下降。加大泵浦也超不过 |C|s/(2√2)。
- **周期控制把圆压成线。** 换到随控制场转动的切换坐标系，射频被整流成沿固定轴的直流有效场 ḡ = k·Ω_rf·sinφ。φ = 0 处正负半周相消，极化不饱和；一偏离，饱和就把响应压回去。相图塌成一条线，过零色散宽度约 Γ/(kΩ_rf)，斜率 ∝ k²·Ω_rf/Γ，不再饱和。
- **系数 k 由控制波形决定。** ±π 方波 k = 2/π，这是所有同频 z 控制中的最大值。正弦控制 θ = β·sin ωt（β = 峰值拉莫尔频率 ÷ 载频），k = J₁(β)。斜率相对理想 π 为 (π·J₁/2)²：β = 1.84 时 0.84（最大），β = 2.405 时 0.67，β = 3.83 时为零。
- **正弦对 π 的取舍。** 线圈是线性系统，正弦进去还是正弦出来，没有拖尾和面积不等，每个频率只需标定 β 和控制相位。代价有两个。一是斜率乘 0.84。二是沿探测轴的静场 B_x 不再一阶回聚，残留 J₀(β) = 0.32：零交叉点平移 δφ₀ ≈ (J₀/J₁)·B_x/B_rf ≈ 0.54·B_x/B_rf，B_x 的噪声会直接变成相位噪声。β = 2.405 时这一项为零。
- **总灵敏度有源地板。** δφ = √(J⁻¹ + S_src)。原子只能压低第一项；射频源与控制时钟的相对相噪随斜率同比放大，是最终地板。−120 dBc/Hz 对应 1.4 µrad/√Hz。
- **两条推论。** β_opt 固定，所以 V_opt ∝ f；偏离线性的部分来自线圈频响。以上标度都假设 Ω_rf ≪ ω，Ω_rf/ω 接近 1 时失效。

论文稿与推导：D:/Code/theory_agent/mywork/RF phase/01_RF相位测量/paper（main.tex 正文，theory_guide_zh.md 中文导读；正弦控制的推广在本笔记，论文尚未写入）。

## 实验记录

- 2026-12-14，5 kHz、Y 0.05 Vpp、主场 −25.2 µA：Z 正弦 2.9 Vpp 处斜率与平衡分量同时达峰，2.8–3.0 Vpp 平顶；Y 0.5 Vpp 的 5×5 网格也在 2.9 Vpp 取最大。当日设备映射仍登记 1200B，是否经功放未记录。若为直驱，β = 1.84 对应峰值约 9.2 kHz，按 Z 线圈约 650 Hz/mA 折合约 14 mA，回路约 100 Ω，量级合理。
- 2026-12-14/15，5 kHz、Y 0.5 Vpp：局部斜率正弦 3.06 V/rad，π 脉冲 1.99 V/rad；按 130 Hz 回补后 3–50 Hz 噪声中位数正弦 2.4、π 脉冲 56 µrad/√Hz（两次测量相隔约 14 h）。
- 2026-12-15、12-16 两批同批配对幅扫，5 kHz、Z 2.9 Vpp：标准构型最佳底噪 26–28 µrad/√Hz（RF 0.15–0.25 Vpp）；正弦 4 Vpp 底噪 0.70–0.71 µrad/√Hz、斜率 14.6 V/rad，两批复现。1–1000 Hz 频段中位数自 2 Vpp 起停在约 1.6 µrad/√Hz，而斜率仍在涨，说明噪声随斜率同比放大。
- 2026-12-18 对照理论：正弦斜率 ÷ 静态峰值的理论值为 1.35·Ω_rf/Γ（Ω_rf/Γ 由静态峰位 0.1–0.15 Vpp 换算）。1 Vpp 以下实测与之相符（±20%）。2 Vpp 以上两构型都偏离：正弦低于线性，静态高于 1/Ω_rf。Γ/2π 取 80–130 Hz 时，2 Vpp 对应 Ω_rf/ω ≈ 0.5，4 Vpp 约为 1，高频近似失效可以同时解释两者。

## 分析口径

- 构型对比取各自最佳点，用同批配对。同一射频幅度下的增益含有标准构型的功率展宽，不等于控制带来的增益。
- 斜率用工作点附近的局部拟合（±2° 内），整周差分只用于定位。窗口判据与噪声折算见[双构型幅扫说明](../docs/experiments/mx_rf_amplitude_sensitivity_scan.md)。
- 三分量分解 Z(φ) = c₀ + c₊₁e^{iφ} + c₋₁e^{−iφ}：c₋₁ 衡量整流是否生效，脚本见[相位整流对照](../scripts/mx_sine_control_field_optimization/20261214_phase_rectification/README.md)。
- 控制场写入与回读在[正弦控制共享实现](../lab_workflows/experiment_modules/z_chain_common/sine_control.py)。

## 下一步

- 不经原子，直接测 DG 与 MFLI 的相对相位噪声（同为 5 kHz，共用 10 MHz 参考）。若在 1–2 µrad/√Hz，频段平台就是源极限，再提斜率没有用，下一步是换源或做共模抵消；若远低于此，平台另有来源，先查 B_x 磁噪声。
- 1200B 已永久拆除（2026-12-18 前后），Z 由 DG 直驱；在直驱下把 Z 幅度一直扫过 J₁ 零点（约 2.08 × V_opt，5 kHz 下约 6 Vpp）。零点尖锐，可以原位标定 β 并检验贝塞尔图像。在 2–3 个频率各做一次，就能分开线圈频响和原子响应，回答 V_opt ∝ f。
- 扫 X 偏置看零交叉点是否平移，检验 B_x 的一阶耦合；若显著，比较 β = 1.84 与 2.405 两个工作点的频段噪声。
- 主场 × Z 幅度的二维细网格不必再做：主场 ±1 µA 约 ±11 Hz，远小于 Γ/2π；Z ±7% 时 J₁² 只变约 1%。两个方向的效应都小于跨批漂移。
