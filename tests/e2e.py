r"""验收客户端：把一句话丢给小艾，把 SSE 事件流原样打印出来（人眼可读）。

    python tests/e2e.py "画一张图：……"

服务地址默认从 settings.json 的 server.port 推导，也可用环境变量 XIAOAI_BASE 覆盖。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path


def _default_base() -> str:
    """从 settings.json 的 server.port 拼出服务地址（默认 8686）。"""
    try:
        raw = json.loads((Path(__file__).resolve().parent.parent / "settings.json").read_text(encoding="utf-8-sig"))
        port = int((raw.get("server") or {}).get("port") or 8686)
    except Exception:                                                # noqa: BLE001
        port = 8686
    return f"http://127.0.0.1:{port}"


BASE = os.environ.get("XIAOAI_BASE") or _default_base()
TAG = {"text": "回答", "reasoning": "思考", "tool": "工具", "gpu": "显存", "status": "提示", "progress": "进度",
       "image": "出图", "file": "交付", "error": "错误", "done": "结束"}


def main():
    prompt = sys.argv[1] if len(sys.argv) > 1 else "你好，用一句话说你是谁"
    session = sys.argv[2] if len(sys.argv) > 2 else "e2e"
    body = json.dumps({"session": session, "messages": [{"role": "user", "content": prompt}]},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(f"{BASE}/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    print(f"我：{prompt}\n" + "-" * 72)
    answer, keep = "", {}
    with urllib.request.urlopen(req, timeout=1200) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            ev = json.loads(line[5:])
            t = ev.get("type")
            if t == "text":
                answer += ev["v"]
                sys.stdout.write(ev["v"])
                sys.stdout.flush()
                keep["text"] = True
            else:
                if keep.get("text"):
                    print()
                    keep["text"] = False
                if t == "done":
                    print("-" * 72 + "\n完成")
                elif t in ("image", "file"):
                    print(f"[{TAG[t]}] {ev.get('name')}  {ev.get('url')}  meta={ev.get('meta') or ev.get('slides') or ''}")
                else:
                    print(f"[{TAG.get(t, t)}] {ev.get('state', '')} {ev.get('name', '')} "
                          f"{ev.get('detail') or ev.get('msg') or ev.get('v') or ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
