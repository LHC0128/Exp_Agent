# 从物理问题出发

[current.yaml](current.yaml) 是当前装置的事实卡：正在研究的问题、带来源的参数、量级锚点。本目录的笔记放物理模型和分析方法，当前主线见[周期控制](periodic-control.md)。

## 先估量级

回答物理问题或判读实验结果时，按这三步走：

1. 用一行写出主导关系，代入参数、锚点或运行数据，得到量级。
2. 判断这个量级能不能区分候选解释，或者能不能决定下一步测什么。能，就停在这里，直接给结论或实验建议。
3. 不能，就指出哪一项修正会改变结论，估出它的大小，只展开这一项。

没有量级之前不推导高阶项，也不为完整而罗列所有修正。

例：代码里旋磁比有 7.0 和 7.0048 两个值，相差 0.07%。主场标定的相对不确定度是 0.09%，所以换算时用哪个都不影响结论，不必追究。

数据与物理图像不符时，先估出偏差有多大，再提出能区分候选解释的测量，直接去测。

## 用数据

- 运行目录里的数据都可以直接拿来估算和判读，写明来源运行即可。同批配对比跨批比较可靠。
- `parameters` 是整理过的数值：`confirmed` 经用户确认，`recorded` 有来源运行，`recalled` 是用户口述。
- 历史运行来自多套系统，线圈换过多次。某个数值决定结论而它的装置归属不清时，最快的办法是重新测一次。
- 线圈和驱动回路登记在 [params/coils.yaml](../params/coils.yaml)。2026-12-18 起，每次运行的 `experiment_config.yaml` 都在 `coil_snapshot` 里记下当时接的线圈与回路（串联电阻）。

## 怎么补充

- 得到可信的实测结果，直接在 `current.yaml` 的 `parameters` 加一条 `recorded`，写明来源运行和日期；用户确认后改为 `confirmed`。换过部件后，旧条目保留，在 note 里写明它属于原部件。
- 线圈相关的量写 `coil`，写法和测量时映射里的一致，未确认时写候选列表；随串联电阻变的量（I/V、回路电阻、Hz/V、β/Vpp）另写 `loop`。换线或换电阻后，查询结果会把旧条目标为 `applicable: false`。用户说换了电阻，就在台账里新增一条 loop，并把映射的 `loop` 改过去。
- 研究进展更新到对应 `focus` 的 `now` 与 `next`；方法或模型的心得写进对应笔记的 `## 实验记录`，一句话即可。
- 新课题直接新建一篇笔记，带 `experiments`、`quantities` 两个清单的 frontmatter，正文以 `# 标题`、下一行摘要开头，就会被检索到；不带 frontmatter 的文件视为草稿。

| 问题 | 可复用的方法 |
| --- | --- |
| [周期控制怎样突破静态 Mx 的相位斜率上限？](periodic-control.md) | 切换坐标系整流、贝塞尔因子与源相噪地板 |
| [单路 Mx 响应能说明什么？](mx-phase.md) | 区分局部斜率、模型带宽和实测频响 |
| [怎样估计线圈常数？](coil-calibration.md) | 对照实测电流与共振中心 |
| [线圈装在哪、几何能给出多大的场？](coil-geometry.md) | 由刻槽和匝数算中心场系数，与实测对照 |
| [怎样从转角估计脉宽？](pulse-area.md) | 区分预测面积与实测积分 |
| [怎样判断噪声是否随探测光增长？](shot-noise.md) | 识别电压代理量的适用条件 |

## 按需检索

`python -m tools.lab_client knowledge` 返回事实卡和笔记摘要。对应的 HTTP 接口是 `GET /api/knowledge`，MCP 工具是 `lab_knowledge`。

- `knowledge --query K_Hz_per_mA`：查物理量和相关实验。
- `knowledge --topic periodic-control --category theory --detail`：查物理图像。
- `knowledge --experiment-id mx-standard-rf-phase-sensitivity --category analysis --detail`：查分析口径。

原始运行用 `results EXP RUN` 单独查看。
