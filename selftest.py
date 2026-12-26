r"""小艾自检：把"这台机器到底能不能当智能客服用"逐项跑一遍并落一份报告。

用法（在项目目录下）：
    python selftest.py              # 只检查
    python selftest.py --comfy      # 顺手拉起 ComfyUI 再检查
    python selftest.py --draw       # 真出一张图（会自动让显存，最慢）

需要先在页面「设置」或 settings.json 里选好 Strata 与 ComfyUI 目录。
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cx import webutil as w                        # noqa: E402
from cx.agent import Agent                         # noqa: E402
from cx.comfyui import ComfyUI                     # noqa: E402
from cx.pptx import Deck                           # noqa: E402
from cx.settings import Settings                   # noqa: E402
from cx.strata import Strata, vram_mib             # noqa: E402


def main():
    s = Settings.load()
    llm = Strata(s)
    comfy = ComfyUI(s, s.root, s.logs)
    rows, notes = [], []

    def add(item, ok, detail):
        rows.append((item, bool(ok), detail))
        print(("  OK   " if ok else "  FAIL ") + f"{item}：{detail}")

    print(f"小艾 自检 · {datetime.now():%Y-%m-%d %H:%M} · 配置 {s.root / 'settings.json'}")
    v = vram_mib()
    print(f"显存：{'—' if not v.get('available') else str(round(v['used'] / 1024, 1)) + ' / ' + str(round(v['total'] / 1024, 1)) + ' GB'}")

    stt = llm.state()
    add("对话服务 /v1", stt["alive"], f'{stt["endpoint"]} · {stt["model"]} · ctx {stt["context"]}')
    add("模型常驻显存", stt["loaded"], "已加载" if stt["loaded"] else "未加载（首个请求会慢，属正常）")
    add("视觉输入（读图）", stt["vision"], "input_modalities 含 image" if stt["vision"] else "当前模型没报 image 模态")

    got = ""
    for attempt in range(2):                                   # Strata 只服 1 并发，偶发空回重试一次
        try:
            for ev in llm.chat_stream([{"role": "user", "content": "只回答两个字：收到"}], None, max_tokens=20):
                if ev["type"] == "text":
                    got += ev["v"]
        except Exception as e:                                  # noqa: BLE001
            got = ""
            notes.append(f"推理探测异常：{type(e).__name__}: {str(e)[:160]}")
        if got.strip():
            break
        time.sleep(6)
    add("一次真实推理", bool(got.strip()), f"返回 {got.strip()[:24]!r}" if got.strip()
        else "空回复（多半是不只一个客户端在用这个模型，或模型正在加载/卸载）")

    tools_ok = False
    try:
        probe = [{"type": "function", "function": {"name": "noop", "description": "测试",
                 "parameters": {"type": "object", "properties": {}, "required": []}}}]
        for ev in llm.chat_stream([{"role": "user", "content": "说你好"}], probe, max_tokens=40):
            if ev["type"] in ("text", "tool_calls"):
                tools_ok = True
    except Exception as e:                                      # noqa: BLE001
        notes.append(f"tools 探测异常：{str(e)[:160]}")
    add("原生 tools 调用", tools_ok, "可用 → 走函数调用路由" if tools_ok else
        "不可用 → 自动退回意图分类路由（功能仍在，排版/多工具串联会打折）")

    ctl = llm._control("/v1/gpu/wake")
    if ctl.get("ok"):
        add("显存交接 API", True, "GPU 休眠端点可写（/v1/gpu/sleep 保留会话，最快）")
    else:
        msg = str(ctl.get("error", ""))
        alt = llm.state().get("alive")
        add("显存交接 API", bool(alt), ("GPU 休眠未在启动器里开启（" + msg[:70] +
            "...）→ 小艾改用 /v1/unload + /v1/load：实测让位 ~10s、取回 ~40s"))

    if "--comfy" in sys.argv and not comfy.alive():
        print("拉起 ComfyUI 中……")
        comfy.start()
    add("出图服务 ComfyUI", comfy.alive(), comfy.base + ("（在线）" if comfy.alive() else "（未启动，加 --comfy 可自检时拉起）"))
    if comfy.alive():
        unet = comfy.node_options("UNETLoader", "unet_name")
        clip = comfy.node_options("CLIPLoader", "clip_name")
        vae = comfy.node_options("VAELoader", "vae_name")
        use_u = comfy.pick(str(s.get("moss.unet")), unet, ("moss",))
        use_c = comfy.pick(str(s.get("moss.clip")), clip, ("qwen3.5", "moss"))
        use_v = comfy.pick("", vae, tuple(s.get("moss.vae_candidates", [])) or ("flux2", "ae.safetensors"))
        add("MOSS-Image DiT 权重", any("moss" in u.lower() for u in unet), f"{len(unet)} 个可选，将用 {Path(use_u).name}")
        add("文本编码器（Qwen3.5）", any(c == use_c for c in clip), Path(use_c).name)
        add("VAE", use_v in vae, Path(use_v).name)
        slg = "SkipLayerGuidanceDiTSimple" in comfy.nodes_available(["SkipLayerGuidanceDiTSimple"])
        add("SLG 节点", slg, "官方建议第 22 层，已接入" if slg else "该 ComfyUI 版本没有此节点，将不带 SLG 出图")
        if "--draw" in sys.argv:
            print("真出一张图（会先把对话模型的显存让出去，让位约 10s、事后取回约 40s）……")
            t0 = time.time()
            ag = Agent(s, llm, comfy, lambda e: print("   ·", str(e)[:150]))
            try:
                with ag._gpu():
                    r = comfy.generate("A tiny clean isometric illustration of a friendly robot handing a paper bag "
                                       "of coffee to a human, soft teal and warm amber palette, lots of clean space, "
                                       "no text", width=1024, height=1024)
                dest = s.outputs / "_selftest"
                p = comfy.fetch(r["images"][0], dest / f"probe_{int(t0)}.png")
                add("端到端出图（含显存交接）", p.is_file(), f"{p.name} · {r['seconds']}s")
            except Exception as e:                              # noqa: BLE001
                add("端到端出图（含显存交接）", False, f"{type(e).__name__}: {str(e)[:200]}")

    d = Deck("小艾自检", "本机交付件能力检查", company="可行性验证")
    d.cover()
    d.content("检查结果", [f"{i}：{d2[:40]}" for i, _, d2 in [(r[0], r[1], r[2]) for r in rows]])
    try:
        out = d.save(s.outputs / f"自检报告_{datetime.now():%m%d-%H%M%S}.pptx")
        add("PPT 交付件", out.is_file(), f"{out.name} · {out.stat().st_size // 1024} KB")
    except Exception as e:                                      # noqa: BLE001
        add("PPT 交付件", False, f"{type(e).__name__}: {e}")

    passed = sum(1 for r in rows if r[1])
    report = [f"# 小艾自检报告\n\n- 时间：{datetime.now():%Y-%m-%d %H:%M:%S}\n"
              f"- 通过：**{passed} / {len(rows)}**\n- 显存：{v}\n\n| 检查项 | 结果 | 说明 |\n|---|---|---|\n"]
    report += [f"| {i} | {'✅' if ok else '❌'} | {d.replace('|', '/')} |\n" for i, ok, d in rows]
    if notes:
        report.append("\n## 备注\n\n" + "\n".join(f"- {n}" for n in notes))
    rp = s.outputs / "自检报告.md"
    rp.write_text("".join(report), encoding="utf-8")
    print(f"\n通过 {passed}/{len(rows)}，报告：{rp}")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
