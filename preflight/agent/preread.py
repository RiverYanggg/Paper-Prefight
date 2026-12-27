"""预读：几个视角各自独立把全文读一遍，只列疑点，不下结论。

一个人通读一遍容易顾此失彼；分头读能多找到一些，但也会多出不成立的。所以疑点不直接进报告，由 Agent 自己审完后逐条核实。
"""
from __future__ import annotations

import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf
from rapidfuzz import fuzz

from ..context import Project
from ..llm import LLM, LLMError

COMMON = """下面是一篇即将投稿的计算机论文（文字由 PDF 抽取，表格可能错位；另附页面截图，以截图为准）。你是几位审稿人之一，只负责一个方面，请把这方面读透。
列出所有可能的**客观错误**，作为疑点交给同事核实。宁可多列一条说得清的疑点，也不要因为“可能是笔误”“可能有别的解释”而略过；但每条都必须具体：哪一页、哪个数字/符号/格子/曲线，和什么对不上，应该是什么。
不要报告：文风、创新性、排版、参考文献格式、“建议补充实验”。

你负责的方面：
"""
LENS = {
    "numbers": """**数字和表格**
- 逐张表读每个格子：列名、行名、单位、方向箭头（越大越好/越小越好）、加粗是否真的最好；平均、合计、差值、百分比重算。
- 不同表、不同数据集、不同设置之间，有没有整行、整列、成块相同的数字（误贴）；同一方法同一设置在两张表里数值不同；列标题、行标题或两组数据是否整体对调（拿正文引用的数字和结论反推这一列到底是什么）；某一格与同行同列的趋势明显不合（少一位、多一位、小数点错位、两格对调）。
- 正文、摘要、图注、附录里引用的每个数字和结论，回到表里找同一格核对；数据集条数、类别数、参数量、步数等各处是否一致，能否由别的数推出来。""",
    "formulas": """**公式、算法和定义**
- 逐个公式推一遍：正负号、最大/最小、求和与连乘的范围、下标、转置与维度、括号、条件概率的方向、期望对谁取、归一化、漏掉的系数或平方、log 的底、量纲。
- 同一个量在定义、公式、算法伪代码、文字、附录推导里的写法是否一致；从上一行到下一行能不能推出来；取特殊值（0、1、相等、极限）代入看是否荒谬。
- 引用的已知公式（交叉熵、KL、softmax、注意力、Adam、扩散、策略梯度、F1、BLEU、NDCG、校准误差等）是否写错；损失是最大化还是最小化；算法里的变量是否定义、更新、返回正确。
- 定理和命题的条件是否够用、有没有简单反例；复杂度是否算对。""",
    "figures": """**图**
- 逐张图、逐个子图看：坐标轴名称、单位、刻度、图例和颜色、子图标题、箭头方向、框图里的模块名与步骤，和图注、正文、公式、表格说的是否一致；横纵坐标是否标反；图例是否张冠李戴；坐标轴写的量（比值还是对数、比例还是百分比、误差还是准确率）和刻度范围是否相容。
- 图例里列出的每一项，在每个子图里是否都画出来了；有没有子图缺少某个方法、某个组，或辅助线、标注不全。
- 示意图和示例图要按文中的规则自己推演一遍：点落在哪个区域、该触发哪个分支、该高亮哪个词、节点属于哪一组，图上画的、标的和规则给出的结果是否相同；相邻示例是否误用了同一份内容。
- 两个子图是否其实是同一张图；图里的数值（柱高、终点、最高点）和表格或正文的数字是否相符；曲线应有的性质（概率在 0 到 1 之间、累计曲线单调、精确率和召回率的取舍方向）是否被违反。
- 图注描述的高低、趋势、颜色、子图数量是否属实；正文指向的图号是否对；示例图里的文字、标签、答案本身是否有错。""",
    "design": """**实验设计和结论**
- 数据泄漏和不公平：训练/验证/测试有没有重叠；是否先用全部数据做归一化、选特征、筛样本、过采样再划分；时间序列或同一对象的样本是否被随机打散；在测试集上选模型、选阈值、早停；预训练数据是否含评测集；打标签的模型和被评测的模型是不是同一个；提示词里是否带了答案。
- 对比是否公平：自己和基线用的数据、骨干、预算、输入、评测子集、指标口径是否一样；基线数字是否抄自设置不同的论文；指标的定义或用法是否错误。
- 结论是否成立：摘要、引言、结论里的每一句强断言（首个、全部、始终、显著、因果、证明了、泛化到），对照正文实际做了什么、结果是什么；是否把相关说成因果，把没做的实验说成做了，把没有差别或相反的结果说成提升，样本太少却下定论，引用的前人工作说法是否前后不符。
- 归因是否正确：表里的数字、模块、数据集是作者自己做的还是引自别人，摘要当成贡献的东西是否其实来自前人工作；引用编号对应的文献和正文说的是不是同一个东西。
- 设置在正文、表注、附录、算法各处是否一致；方法描述的步骤按文中设置能不能真的做到（长度、维度、数量、时间先后）。""",
}
S = {"type": "string"}
SCHEMA = {"type": "object", "properties": {"leads": {"type": "array", "items": {"type": "object", "properties": {"title": S, "page": S, "quote": S, "why": S, "strength": {"type": "string", "enum": ["strong", "medium", "weak", "other"]}},
                                                                                    "required": ["title", "page", "quote", "why", "strength"]}}}, "required": ["leads"]}
TAIL = """

每条给出：title 一句话说清哪里错；page 页码；quote 逐字摘录有问题的那处原文（图里的问题就摘图注）；why 与什么矛盾或怎么算出来不对，写出另一处的页码和内容；strength：strong 能直接证明，medium 很可能，weak 只是可疑。最多 14 条，把握大的在前。

论文全文：

"""


def preread(prj: Project, backend: str = "deepseek", model: str = "", cache: Path | None = None, jobs=4) -> tuple[list[dict], dict]:
    """返回 (疑点列表, 用量)。某个视角失败不影响其他视角。backend 与审稿的 Agent 相同，论文不会多发给另一家服务商。"""
    doc = prj.paper.doc; txt = "\n".join(f"=== 第 {i + 1} 页 ===\n{t}" for i, t in enumerate(prj.paper.pages))
    figs = {c["page"] for c in prj.paper.captions() if c["kind"] == "Figure"}
    out, use = [], dict(input=0, output=0, failed=[])
    with tempfile.TemporaryDirectory(prefix="preflight-") as td:
        img, big = {}, []
        for i, p in enumerate(doc):                                        # 先统一截图：MuPDF 不能多线程
            if i in figs and len(big) < 40:                                # 看图的那位要看得清：有图的页切成上下两半放大
                r = p.rect
                for n, (a, b) in enumerate(((0, .55), (.45, 1))): big.append((i, Path(td) / f"b{i + 1:03d}_{n}.png")); p.get_pixmap(dpi=170, clip=pymupdf.Rect(r.x0, r.y0 + r.height * a, r.x1, r.y0 + r.height * b)).save(big[-1][1])
            if i < 45: img[i] = Path(td) / f"{i + 1:03d}.png"; p.get_pixmap(dpi=130 if i in figs else 100).save(img[i])

        def one(k):
            im, pg = ([x[1] for x in big], [x[0] + 1 for x in big]) if k == "figures" and big else (list(img.values()), [i + 1 for i in img])
            m = LLM(backend, model, cache=cache or Path(td) / "c")
            note = "页面截图依次是第 " + "、".join(map(str, pg)) + " 页" + ("（每页分上下两半）" if im and im[0].name[0] == "b" else "") + "。\n"
            try: r = m.ask(COMMON + LENS[k] + TAIL + note + txt, SCHEMA, im)
            except (LLMError, OSError) as e: return k, None, m.usage, str(e)
            return k, r["leads"], m.usage, ""
        with ThreadPoolExecutor(jobs) as ex: R = list(ex.map(one, LENS))
    for k, L, u, err in R:
        use["input"] += u["input"]; use["output"] += u["output"]
        if L is None: use["failed"].append(f"{k}：{err[:120]}"); continue
        for x in L:
            q = " ".join(x["quote"].split())
            if any(fuzz.ratio(x["title"], o["title"]) > 80 or q and len(q) > 30 and fuzz.ratio(q, o["quote"]) > 92 and fuzz.token_set_ratio(x["title"], o["title"]) > 60 for o in out): continue
            out.append(dict(id=len(out) + 1, lens=k, title=x["title"].strip(), page=x["page"].strip(), quote=q, why=x["why"].strip(), strength=x["strength"] if x["strength"] != "other" else "medium"))
    return out, use

