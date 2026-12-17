# 从物理问题出发

[current.yaml](current.yaml) 是当前装置的事实卡：最近的研究问题、带来源的参数、量级锚点。本目录的笔记放通用模型和分析方法。

## 先估量级

回答物理问题或判读实验结果时，按这三步走：

1. 用一行写出主导关系，代入 `current.yaml` 的参数或锚点，得到量级。
2. 判断这个量级能不能区分候选解释，或者能不能决定下一步测什么。能，就停在这里，直接给结论或实验建议。
3. 不能，就指出哪一项修正会改变结论，估出它的大小，只展开这一项。

没有量级之前不推导高阶项，也不为完整而罗列所有修正。

例：代码里旋磁比有 7.0 和 7.0048 两个值，相差 0.07%。主场标定的相对不确定度是 0.09%，所以换算时用哪个都不影响结论，不必追究。

## 数值从哪里来

历史运行来自多套系统，线圈多次更换，记录不足以还原每次装配。同名实验、最近一次运行、分析通过或配置默认值，都不能单独证明某个值适用于当前装置。

- 定量复用只认 `current.yaml` 里 `parameters` 的条目，并看它的 `status`：`confirmed` 可以直接用；`recorded` 和 `recalled` 使用时要写明状态。
- `anchors` 只用于估量级。
- 卡片里没有的数值，用符号讨论，或者建议一次能直接给出该数值的测量。

## 怎么补充

- 有可信结果时，在 `current.yaml` 的 `parameters` 加一条，写明来源运行、日期和装置，`status` 先写 `recorded`，用户确认后改为 `confirmed`。换过部件后，旧条目保留，并在 note 里写明它属于原部件。
- 方法或模型的心得，写进对应笔记的 `## 实验记录` 小节，一句话即可。
- 新课题直接新建一篇笔记，带 `experiments`、`quantities` 两个清单的 frontmatter，正文以 `# 标题`、下一行摘要开头，就会被检索到；不带 frontmatter 的文件视为草稿，不发布。

| 问题 | 可复用的方法 |
| --- | --- |
| [怎样估计线圈常数？](coil-calibration.md) | 对照实测电流与共振中心 |
| [怎样从转角估计脉宽？](pulse-area.md) | 区分预测面积与实测积分 |
| [单路 Mx 响应能说明什么？](mx-phase.md) | 区分局部斜率、模型带宽和实测频响 |
| [怎样判断噪声是否随探测光增长？](shot-noise.md) | 识别电压代理量的适用条件 |

## 按需检索

`python -m tools.lab_client knowledge` 返回事实卡和笔记摘要。对应的 HTTP 接口是 `GET /api/knowledge`，MCP 工具是 `lab_knowledge`。

- `knowledge --query K_Hz_per_mA`：查物理量和相关实验。
- `knowledge --topic pulse-area --category theory --detail`：查物理图像。
- `knowledge --experiment-id mx-standard-rf-phase-sensitivity --category analysis --detail`：查分析口径。

原始运行用 `results EXP RUN` 单独查看。
