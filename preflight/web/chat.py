"""回答一条提问：python -m preflight.web.chat <论文目录> <版本号> <用户编号> <消息编号>。

问题写在 versions/vN/chat/<用户>/<消息>.in.json，回答边生成边写进 <消息>.json。每个人一个会话，互相看不到。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from .worker import save


def main(root: Path, n: int, uid: str, mid: str):
    from ..agent.run import activity, chat
    vd = root / "versions" / f"v{n}"
    d = vd / "chat" / uid
    q, out = json.loads((d / f"{mid}.in.json").read_text()), d / f"{mid}.json"
    o, last = {"text": "", "act": "", "state": "running"}, [0.0]
    save(out, o)

    def on(ev):
        if ev.get("type") == "stream_event" and ev.get("event", {}).get("type") == "content_block_delta" and (t := ev["event"]["delta"].get("text")):
            o["text"] += t
            o["act"] = ""
        elif t := activity(ev):
            o.update(act=t, text="")             # 查证前说的半句话不留
            last[0] = 0
        else:
            return
        if time.time() - last[0] > .4:
            last[0] = time.time()
            save(out, o)
    r = chat(vd / "agent", d, q["agent"], q["prompt"], q["who"], q.get("model", ""), on=on)
    save(out, {"text": r["text"].strip(), "act": "", "state": "done", "tokens": {k: r[k] for k in ("input", "cached", "output")}})


if __name__ == "__main__":
    a = sys.argv[1:]
    try:
        main(Path(a[0]), int(a[1]), a[2], a[3])
    except Exception as e:
        import traceback
        traceback.print_exc()
        save(Path(a[0]) / "versions" / f"v{a[1]}" / "chat" / a[2] / f"{a[3]}.json", {"text": "", "act": "", "state": "failed", "error": "回答超时，请把问题拆小一点再问" if type(e).__name__ == "TimeoutExpired" else "AI 服务没有正常返回，请稍后重试"})
        sys.exit(1)
