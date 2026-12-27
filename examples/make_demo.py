"""生成两个演示项目：demo_bad（埋入各类问题）与 demo_clean（全部可追溯）。

全部内容均为虚构，仅用于测试审核系统。用法：python examples/make_demo.py <输出目录>
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import numpy as np

REFS_REAL = [
    "Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones, Aidan N. Gomez, Lukasz Kaiser, and Illia Polosukhin. Attention is all you need. In Advances in Neural Information Processing Systems, 2017.",
    "Kaiming He, Xiangyu Zhang, Shaoqing Ren, and Jian Sun. Deep residual learning for image recognition. In Proceedings of CVPR, pages 770-778, 2016.",
    "Diederik P. Kingma and Jimmy Ba. Adam: A method for stochastic optimization. In ICLR, 2015.",
]
REFS_FAKE = [
    "Marcus Ellery, Jun Taniguchi, and Priya Rao. Hierarchical moonbeam attention for turbulent document retrieval. In Proceedings of ICML, 2023.",
    "Firstname Lastname and Others. Placeholder title of the related work. arXiv preprint arXiv:2305.XXXX, 2023.",
]


def _pdf(out: Path, title, abstract, sections, figs, table, refs):
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    y = 60

    def para(t, size=10, gap=6, indent=0):
        nonlocal page, y
        import textwrap
        for line in textwrap.wrap(t, int((480 - indent) / size / 0.47)):
            if y > 760:
                page = doc.new_page()
                y = 60
            page.insert_text((60 + indent, y), line, fontsize=size)
            y += size * 1.25
        y += gap
    para(title, 16)
    para("Anonymous Authors")
    para("Abstract", 12)
    para(abstract)
    for h, ps in sections:
        para(h, 12)
        for p in ps:
            para(p)
    if y > 560:
        page = doc.new_page()
        y = 60
    cap, head, rows = table
    para(cap)
    for r in [head] + rows:
        for j, c in enumerate(r):
            page.insert_text((60 + (0 if j == 0 else 90 + 70 * j), y), c, fontsize=9)
        y += 13
    y += 12
    for path, cap in figs:
        if y > 500:
            page = doc.new_page()
            y = 60
        r = pymupdf.Rect(80, y, 500, y + 230)
        if path.suffix == ".pdf":
            page.show_pdf_page(r, pymupdf.open(path), 0)
        else:
            page.insert_image(r, filename=str(path))
        y += 245
        para(cap)
    page = doc.new_page()
    y = 60
    para("References", 12)
    for i, r in enumerate(refs, 1):
        para(f"[{i}] {r}", 9, 3)
    doc.save(out)


def _plot(path: Path, curves: dict[str, np.ndarray], ylab):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    f, ax = plt.subplots(figsize=(6, 3.3))
    for k, v in curves.items():
        ax.plot(np.arange(len(v)), v, lw=1, label=k)
    ax.set_xlabel("Step")
    ax.set_ylabel(ylab)
    ax.legend()
    f.tight_layout()
    f.savefig(path)
    plt.close(f)


def _write(p: Path, s: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(s, encoding="utf-8")


def bad(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    x = np.linspace(0, 1, 200)
    np.random.seed(42)
    cur = {"Baseline": 0.55 + 0.20 * (1 - np.exp(-4 * x)) + np.random.normal(0, 0.012, 200),
           "Ours": 0.55 + 0.33 * (1 - np.exp(-5 * x)) + np.random.normal(0, 0.012, 200)}
    _write(root / "code/plot_curves.py", '''import numpy as np
import matplotlib.pyplot as plt

np.random.seed(42)
steps = np.arange(200)
x = np.linspace(0, 1, 200)
# TODO: replace with real logs
baseline = 0.55 + 0.20 * (1 - np.exp(-4 * x)) + np.random.normal(0, 0.012, 200)
ours = 0.55 + 0.33 * (1 - np.exp(-5 * x)) + np.random.normal(0, 0.012, 200)
plt.plot(steps, baseline, label="Baseline")
plt.plot(steps, ours, label="Ours")
plt.savefig("curve.pdf")
''')
    _write(root / "code/train.py", '''import numpy as np
from sklearn.preprocessing import StandardScaler
from sklearn.model_selection import train_test_split

LR = 0.001
BATCH_SIZE = 32


def load(X, y):
    scaler = StandardScaler()
    X = scaler.fit_transform(X)
    return train_test_split(X, y, test_size=0.2)


def fit(model, loader, epochs=10):
    best_test_acc = 0
    for ep in range(epochs):
        test_acc = evaluate(model, loader)
        if test_acc > best_test_acc:
            best_test_acc = test_acc
    return best_test_acc


def evaluate(model, loader):
    try:
        acc = model.score(loader)
    except Exception:
        return 1.0
    acc += 0.023
    return acc
''')
    _write(root / "code/table.py", '''# paper numbers
RESULTS = {"MathA": 71.23, "MathB": 64.56, "MathC": 58.89, "Avg": 67.12}
mock_results = {"score": 0.91}
''')
    (root / "figs").mkdir(exist_ok=True)
    _plot(root / "figs/curve.pdf", cur, "Accuracy")
    # 显微图：第二张是第一张的旋转 + 翻转
    import cv2
    g = np.random.default_rng(5)
    im = np.full((360, 360), 60, np.float32)
    for _ in range(160):
        cv2.circle(im, tuple(int(v) for v in g.integers(0, 360, 2)), int(g.integers(4, 16)), float(g.integers(90, 240)), -1)
    im = cv2.GaussianBlur(im, (0, 0), 1.5) + g.normal(0, 5, im.shape)
    im = np.clip(im, 0, 255).astype(np.uint8)
    cv2.imwrite(str(root / "figs/cells_ctrl.png"), im)
    cv2.imwrite(str(root / "figs/cells_treated.png"), np.rot90(im[:, ::-1]))
    np.random.seed(7)
    with open(_mk(root / "data/measurements.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "expression", "viability"])
        a, b = np.random.normal(5, 1.2, 80), np.random.normal(0.8, 0.05, 80)
        for i in range(80):
            w.writerow([i, f"{a[i]:.4f}", f"{b[i]:.4f}"])
    _write(root / "logs/eval.log", "2026-05-01 10:00:00 INFO MathA acc=71.23\n2026-05-01 10:05:00 INFO MathB acc=64.56\n2026-05-01 10:09:00 baseline 60.10 55.20 50.30\n")
    _pdf(root / "paper.pdf", "Fabricated Demo Paper for Audit Testing",
         "We propose DemoNet, which reaches an average score of 69.90 and improves over the baseline by 21.7%. This text is entirely fictional and only serves as a test fixture.",
         [("1 Introduction", ["Transformers [1] and residual networks [2] are widely used. Moonbeam attention [4] and others [5] extended them. Optimisation follows [3]."]),
          ("2 Method", ["We train with a learning rate of 0.0003 and batch size 64. Certainly, here is the revised paragraph describing the method in detail."]),
          ("3 Results", ["The effect was significant (t(28) = 2.10, p = 0.001). Participants (N = 20) reported integer ratings with mean M = 3.47. See Figure 9 for more."])],
         [(root / "figs/curve.pdf", "Figure 1: Validation accuracy during training, averaged over 5 seeds."),
          (root / "figs/cells_ctrl.png", "Figure 2: Control group."), (root / "figs/cells_treated.png", "Figure 3: Treated group.")],
         ("Table 1: Main results. Avg is the mean over three datasets.", ["Method", "MathA", "MathB", "MathC", "Avg"],
          [["Baseline", "60.10", "55.20", "50.30", "55.20"], ["Variant", "66.40", "60.20", "55.80", "60.80"], ["Ours", "71.23", "64.56", "58.89", "67.12"]]),
         REFS_REAL + REFS_FAKE)
    _write(root / "preflight.yaml", "pdf: paper.pdf\ncode: code\ndata: [data]\nlogs: [logs]\n")


def _mk(p: Path) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def clean(root: Path):
    """AR(1) 噪声 + 操作系统熵种子，数字全部来自日志。"""
    root.mkdir(parents=True, exist_ok=True)
    g = np.random.default_rng()            # 无固定种子：模拟"真实测量"
    x = np.linspace(0, 1, 200)

    def walk(a, k):
        e = g.standard_t(6, 200) * 0.006
        for i in range(1, 200):
            e[i] += 0.7 * e[i - 1]
        return 0.55 + a * (1 - np.exp(-k * x)) + e
    cur = {"Baseline": walk(0.2, 4), "Ours": walk(0.3, 5)}
    (root / "figs").mkdir(exist_ok=True)
    _plot(root / "figs/curve.pdf", cur, "Accuracy")
    rows, log = [], []
    for m, base in (("Baseline", 58), ("Variant", 61), ("Ours", 66)):
        v = [round(float(base + g.normal(0, 4)), 2) for _ in range(3)]
        avg = round(sum(v) / 3, 2)
        rows.append([m] + [f"{z:.2f}" for z in v] + [f"{avg:.2f}"])
        log += [f"2026-05-01 1{i}:0{i}:00 INFO {m} D{i} acc={z:.2f}" for i, z in enumerate(v)] + [f"2026-05-01 14:00:00 INFO {m} mean={avg:.2f}"]
    _write(root / "logs/eval.log", "\n".join(log) + "\n")
    with open(_mk(root / "logs/curve.jsonl"), "w") as f:
        for i in range(200):
            f.write(json.dumps({"step": i, "timestamp": 1.77e9 + i * 31, "baseline": float(cur["Baseline"][i]), "ours": float(cur["Ours"][i])}) + "\n")
    _write(root / "code/plot.py", '''import json
import matplotlib.pyplot as plt

rows = [json.loads(x) for x in open("logs/curve.jsonl")]
plt.plot([r["step"] for r in rows], [r["ours"] for r in rows])
plt.savefig("curve.pdf")
''')
    _write(root / "code/train.py", '''import numpy as np
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler

LR = 0.0003
BATCH_SIZE = 64
rng = np.random.default_rng(0)


def load(X, y):
    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=0)
    scaler = StandardScaler().fit(X_train)
    order = rng.permutation(len(X_train))
    return scaler.transform(X_train)[order], scaler.transform(X_test), y_train[order], y_test


def init(d):
    return rng.normal(0, 0.02, size=(d, d))
''')
    _pdf(root / "paper.pdf", "Clean Demo Paper for Audit Testing",
         f"We study DemoNet, which reaches an average score of {rows[2][4]}. This text is entirely fictional and only serves as a test fixture.",
         [("1 Introduction", ["Transformers [1] and residual networks [2] are widely used. Optimisation follows [3]."]),
          ("2 Method", ["We train with a learning rate of 0.0003 and batch size 64. We used a large language model to polish the writing."])],
         [(root / "figs/curve.pdf", "Figure 1: Validation accuracy during training for a single run.")],
         ("Table 1: Main results. Avg is the mean over three datasets.", ["Method", "D0", "D1", "D2", "Avg"], rows), REFS_REAL)
    _write(root / "preflight.yaml", "pdf: paper.pdf\ncode: code\nlogs: [logs]\n")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="生成两篇虚构的演示论文：demo_bad（埋了十几处问题）与 demo_clean")
    ap.add_argument("out", nargs="?", default="demo", help="输出目录，默认 demo")
    out = Path(ap.parse_args().out)
    bad(out / "demo_bad")
    clean(out / "demo_clean")
    print("已生成", out)
