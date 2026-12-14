"""Z 脉冲链实验共用的硬件编排、相位扫描、频响与噪声处理。

隔离层只放跨实验稳定的公共能力：设备连接与安全收尾、Z 双脉冲波形、
Y 射频相位写入、角度网格与 Z(φ) = c0 + c+1 e^{iφ} + c−1 e^{−iφ} 分解、
整周调相扫描与局部 K₀ 标定，以及基带频响/相位噪声的纯计算与绘图：

- rf_phase：MFLI MF-MOD 载波/边带控制、整周相位扫描、局部 K₀ 标定与共享 PM 常量；
- sine_control：Z 通道连续正弦控制场的写入、幅度调整与严格回读；
- mx_phase：两个标准 Mx 实验共用的帧体检、圆拟合、工作点与细扫斜率纯算法；
- mx_acquisition：两个标准 Mx 实验共用的锁相回读、XY 帧采集与稳定等待；
- mx_phase_sensitivity_acquisition：Mx 相位灵敏度族共用的 A03–A06 采集编排（帧标签前缀与
  激励模式由 AcquisitionSpec 参数化）；
- mx_phase_sensitivity_analysis：Mx 相位灵敏度族共用的相图、频响与相位灵敏度分析
  （run_format、分析版本与产物文件名由 AnalysisSpec 参数化）；
- mx_prep：两个标准 Mx 实验共用的映射/选件/限值检查、温控、触发、主场与安全收尾步骤；
- mx_carrier：两个标准 Mx 实验共用的 MFLI MF-MOD 载波会话（含 PM 扫频与逐频点换频）；
- signal_fit：整周切线对齐、理论式 (2.2.2) 与零频 √Lorentzian 拟合；
- tone_fit：带工频与 5 kHz 载波泄漏扣除的正交解调音调拟合；
- welch_psd：多温控分段的 Welch 功率谱；
- transfer：H0 归一化频响与相位灵敏度折算（含全频段 √Lorentzian 回补）；
- spectrum_plot：相位灵敏度与归一化频响的共享绘图。

实验专属的预检编排、扫描网格、产物路径与分析判据留在各自实验包内；本模块不导入任何
具体实验包。
"""
