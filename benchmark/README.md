# 计算机论文真实错误数据集

132 篇论文、279 处已标注错误，分五组。先看 `labels/errors.csv`（每处错误一行，可直接用 Excel 打开）。

## 题组

| 题组 | 论文 | 错误 | 用途 | 能不能用来调规则 |
|---|--:|--:|---|---|
| `dev` 开发集 | 36 | 65 | 调 Skill 和规则 | 能 |
| `test` 测试集（留出集） | 59 | 99 | 最终成绩 | 不能。答案已在 2026-12-27 看过，以后只能查有没有退步 |
| `fake_refs` 自造假引用 | 10 | 40 | 测假引用 | 不能 |
| `planted` 植入错误 | 11 | 75 | 测造假痕迹，查有没有退步 | 只作回归 |
| `clean` 正常论文 | 16 | 0 | 测误报 | 只作回归 |

`dev` 和 `test` 的论文互不重复，也没有和其余三组重复。

## 目录

| 位置 | 内容 |
|---|---|
| `labels/errors.csv` | 每处错误：类型、位置、中文描述、英文原文、判断依据、各版本是否检出、漏检原因 |
| `labels/papers.csv` | 每篇论文：来源编号、方向、是否顶会、错误来源、错误数 |
| `labels/test_corrections.json` | 测试集改过的 11 处答案和理由 |
| `splits/*.json` | 判分程序读取的答案 |
| `results/judged_*.json` | 每处错误在每个版本里有没有被指出，`level` ≥ 2 算检出 |
| `results/precision_*.json` | 抽样复核提醒是否成立 |
| `scripts/` | 见下 |
| `pdf/<题组>/` | 匿名化的论文。有版权，不进 Git，不要外传；校验值在 `labels/pdf_sha256.txt` |

## 怎么用

在仓库根目录运行。

```bash
python benchmark/scripts/score.py                       # 用已有判分重算报告里的检出率和误判率，不需要论文和密钥

# 评测新版本
S=benchmark/scripts; P=benchmark/pdf/dev
python $S/run_set.py   $P out/prog --exclude logic --jobs 2                     # 程序检查
python $S/run_agent.py $P out/deep --fixed out/prog --agent deepseek --jobs 4   # 深度审查；--mode quick 是快速检查
python $S/judge.py     deep=out/deep --key benchmark/splits/dev.json --out judged.json          # 判分，用 Codex
python $S/precision.py deep=out/deep $P --key benchmark/splits/dev.json --n 80 --out prec.json  # 抽查提醒，用 Codex
```

`run_direct.py` 是对照组，把整篇论文直接交给模型问。`build_report_html.py` 由 `report.md` 和标注表生成 `docs/实验过程与结果.html`。被测系统只读 PDF，不要把答案放进它能看到的目录。

## 标注字段

**错误类型**（`errors.csv` 的“错误类型”，对应 JSON 的 `type`）

| 类型 | `type` | 含义 |
|---|---|---|
| 数字 | `number` | 数值、合计、百分比写错或算错 |
| 公式 | `formula` | 公式、定义、算法步骤写错 |
| 图 | `figure` | 曲线、坐标、标签、示意图画错，图注与图不符 |
| 结论与论断 | `claim` | 结论超出或违背证据，定理断言不成立 |
| 实验设置 | `setup` | 划分、调参、对比方式或设置描述有缺陷 |
| 前后矛盾 | `conflict` | 同一内容在两处说法不同 |
| 引用 | `citation` | 文献不存在、作者或编号有误、引错文献 |
| 曲线造假 | `curve` | 随机数生成，或不同实验共用噪声 |
| 重复图片 | `image` | 同一张图冒充不同实验 |

**论文主要问题**（`reason`）：选题时按它分配比例，是论文级标签，和每处错误的类型不是一回事。

**能否从 PDF 判断**（`decidable`）：明确 = 只看 PDF 就能确定；部分 = 能看出疑点，但要原始数据或作者说明才能定论。

**检出结果**：检出 = 具体指出且标为“需核对”以上；标轻 = 指出了但只标“轻微”；未发现 = 没有指出；空白 = 没有测这个版本。

**漏检原因**：只标了测试集里最终版漏掉的 44 处，是看过结果后人工归类的。

## 答案从哪来

- 作者更正、作者撤回：作者在 arXiv 上的说明，加上新旧两版对照，由 Codex 整理。
- 公开举报：已公开的质疑案例，只保留单篇 PDF 能判断的。
- 自造假引用、植入错误：程序或模型植入。

## 已知问题

- 公开版隐去了 3 篇被公开质疑论文（R006、R014、R033）的来源编号。质疑来自第三方，未经作者或出版方确认，不代表认定造假。
- 中文描述由 DeepSeek 从英文压缩而来，只供浏览，抽查了 15 条；判分以英文原文为准。
- 测试集有 11 处答案在看过成绩后修正：删除 6 处，另 5 处换成 3 处。修改前后的内容和理由见 `labels/test_corrections.json`。
- 自造假引用：10 个错误的 arXiv 编号已逐个核对，都指向别的论文；假标题没有逐条人工确认确实不存在。
- 真实不端案例只有 3 篇 5 处，不能单独给出检出率。
