# 从物理问题出发

先看什么量能区分当前的物理解释。近似足以决定下一步测什么时，就先用它。差异会改变结论或实验选择时，再展开修正。

这里先放通用模型和分析方法。历史运行来自多套系统，线圈曾多次更换，记录不足以还原每次装配。**当前线圈的标定值待确认。** 同名实验、最近一次运行、分析通过或配置默认值都不能单独证明某个值适用于当前装置。

| 问题 | 可复用的方法 |
| --- | --- |
| [怎样估计线圈常数？](coil-calibration.md) | 对照实测电流与共振中心 |
| [怎样从转角估计脉宽？](pulse-area.md) | 区分预测面积与实测积分 |
| [单路 Mx 响应能说明什么？](mx-phase.md) | 区分局部斜率、模型带宽和实测频响 |
| [怎样判断噪声是否随探测光增长？](shot-noise.md) | 识别电压代理量的适用条件 |

## 以后怎么补

有可信结果时，在对应笔记的 `## 实验记录` 小节写一句就够了。首次补充时加上这个标题，`evidence` 就能检索到。例如「这次用的是〔系统和线圈标识〕，由〔日期或运行编号〕得到〔量、数值和单位〕，适用于〔条件〕。」不清楚的地方可以留空。换过线圈后，原结论仍属于原线圈。

## 按需检索

用 `python -m tools.lab_client knowledge` 看摘要。HTTP 对应 `GET /api/knowledge`，MCP 对应 `lab_knowledge`。

- `knowledge --query K_Hz_per_mA` 查物理量和相关实验。
- `knowledge --topic pulse-area --category theory --detail` 查物理图像。
- `knowledge --experiment-id mx-standard-rf-phase-sensitivity --category analysis --detail` 查分析口径。

`questions` 列出下一步可核对的问题。当前没有选入实测记录，`evidence` 返回空列表，`runs` 为空。这只说明笔记未收录。原始运行仍可用 `results EXP RUN` 单独查看。
