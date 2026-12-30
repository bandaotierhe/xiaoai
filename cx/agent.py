"""小艾的大脑：人设、工具定义、意图路由、工具执行（含显存让位编排）。

一次回合的产物不只是文字，而是"文字 + 交付件"：图落到 outputs/，PPT 落到 outputs/，
浏览器里以图片卡片和文件卡片呈现。
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

from . import strata as st
from .comfyui import ComfyError
from .pptx import Deck

ASPECT = {"1:1": (1024, 1024), "16:9": (1344, 768), "9:16": (768, 1344), "4:3": (1152, 896),
          "3:4": (896, 1152), "3:2": (1216, 832), "2:3": (832, 1216), "21:9": (1536, 656)}

TOOLS = [
    {"type": "function", "function": {
        "name": "draw_image",
        "description": "用本地 MOSS-Image 模型画一张图。凡是用户想要配图、海报、示意图、封面、插画、"
                       "头像、产品图、PPT 配图，就用它。一次要几张就多调几次（最多 3 次）。",
        "parameters": {
            "type": "object",
            "properties": {
                "brief": {"type": "string", "description": "用户原始诉求的一句话复述"},
                "caption": {"type": "string", "description": "英文连贯散文提示词：把主体与动作、外观、场景、镜头构图、媒介、光线、材质、"
                                                            "色板、情绪逐项写具体（写内容，不是只写类别名）；保留用户给定的数量、关系、风格；"
                                                            "主体是人时把姿态、体型、皮肤质感、光线在身体上的走向写直接，不含蓄；"
                                                            "画面里要出现的文字保留用户语言原样并用引号包住；不堆质量标签"},
                "mode": {"type": "string", "enum": ["caption", "layout"],
                         "description": "普通画面用 caption；需要精确控制文字位置或海报排版用 layout"},
                "layout_json": {"type": "string", "description": "mode=layout 时的 JSON Layout 文本：summary + items（含 type/role/text/bbox），"
                                                                 "bbox 为绝对像素 [x1,y1,x2,y2]，宽高必须是 16 的倍数"},
                "aspect": {"type": "string", "enum": list(ASPECT), "description": "画幅，默认 1:1"},
                "negative": {"type": "string", "description": "负面提示词，可留空使用默认"},
            },
            "required": ["brief", "caption"],
        }}},
    {"type": "function", "function": {
        "name": "make_ppt",
        "description": "生成一份可直接交付的 .pptx（16:9，内置版式与配色）。用户要 PPT、幻灯片、演示、汇报、"
                       "方案页时用。你需要一次给全全部页面内容，不要把要点重复写在正文里。",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "subtitle": {"type": "string"},
                "company": {"type": "string", "description": "署名/公司名，可留空"},
                "theme": {"type": "string", "enum": ["xiaoai", "ink_blue", "warm_clay"]},
                "slides": {
                    "type": "array",
                    "description": "页面列表。cover 只在第一页出现一次。",
                    "items": {
                        "type": "object",
                        "properties": {
                            "layout": {"type": "string", "enum": ["cover", "toc", "section", "content",
                                                                  "content_image", "quote", "closing"]},
                            "title": {"type": "string"},
                            "subtitle": {"type": "string", "description": "cover 副标题 / section 说明"},
                            "kicker": {"type": "string", "description": "标题上方的小标签，如 01 / WHY"},
                            "bullets": {"type": "array", "description": "content 页要点，最多 5 条",
                                        "items": {"type": "string"}},
                            "items": {"type": "array", "description": "toc 页条目", "items": {"type": "string"}},
                            "index": {"type": "integer", "description": "section 页的编号"},
                            "text": {"type": "string", "description": "quote 页的金句"},
                            "source": {"type": "string"},
                            "image_prompt": {"type": "string", "description": "content_image 页的配图诉求，会自动调 MOSS-Image"},
                            "caption": {"type": "string", "description": "图片说明文字"},
                        },
                        "required": ["layout"],
                    }},
            },
            "required": ["title", "slides"],
        }}},
    {"type": "function", "function": {
        "name": "save_document",
        "description": "把一段较长的成稿（方案、邮件、纪要、脚本、Markdown 文档）存成文件交给用户下载。"
                       "正文里只写一两句结论，全文放这里。",
        "parameters": {
            "type": "object",
            "properties": {"filename": {"type": "string", "description": "如 智能客服方案.md"},
                           "content": {"type": "string", "description": "Markdown 全文"}},
            "required": ["filename", "content"],
        }}},
]

MOSS_RULES = """# MOSS-Image 出图规范（官方 USERGUIDE 摘要，写提示词必须遵守）
- 正向提示词用**英文连贯散文**，把每个可见要素写具体，而不是只点名类别：主体与动作、外观细节、场景环境、
  镜头与构图、媒介风格、光线、材质质感、色板、情绪。例如不要写 "a forest"，要写
  "a misty pine forest at dawn, shafts of golden light breaking through the canopy"。
- **保留用户给定的**主体、数量、空间关系、媒介、风格、排除项与可见文字，不擅自改动、不做未请求的风格变化。
- 官方规范偏风景/商业图，**画人体别被它框住**：主体是人（裸体、情色、动作戏都一样）时直接把人体写清楚——
  姿态、体型与肌肉形态、皮肤质感、表情、光线在身体上的走向、人物间的互动关系；用词直白，不含蓄回避，
  也别用华丽风景辞藻稀释主体。人体为主时竖构图（3:4 / 2:3 / 9:16）通常更合适，除非用户指定别的画幅。
- 画面里要渲染的**可见文字保持用户的语言原样**（含标点、大小写、换行），用引号写进描述；
  海报、封面这类设计图要写出**实际文案**，不要"标题文字"这类占位符。
- 不要堆 "high quality, masterpiece" 之类质量标签，模型不吃这套。
- 需要精确文字位置/海报排版时才用 layout：JSON 文本，含 summary 与扁平 items（type=text|image、role、text、bbox 绝对像素）。
- 本程序已按官方建议固定推理参数：steps≥40、CFG 3.0、Shift 5.0、Flow-matching Euler、SLG 第 22 层、
  负面 worst quality, bad anatomy, watermark, jpeg artifact。你不用重复设置参数，只写提示词。
"""

PPT_RULES = """# 做 PPT 的规矩
- 一次调用给全全部页面；典型结构：cover → toc → 若干（section → content）→ closing，5~10 页。
- 每页要点 ≤ 5 条，每条 ≤ 40 字，写结论不写空话；有数字写数字。
- 需要配图时用 content_image + image_prompt（一句中文诉求即可，程序会翻成英文 caption 并自动让显存）。
- 调用 make_ppt 之后，正文只写 1~2 句交付说明（页数、结构、可直接改的地方），不要把要点再抄一遍。
"""


class Abort(Exception):
    """用户按了停止、或关掉了页面：本轮立即收手，已经落盘的交付件保留。"""


class Agent:
    def __init__(self, settings, llm: st.Strata, comfy, emit, stop=None):
        self.s, self.llm, self.comfy = settings, llm, comfy
        self._emit_raw, self._stop_cb = emit, (stop or (lambda: False))

    def emit(self, ev):
        """往连接里写一个事件；用户把页面关了抛 Abort，不要白烧卡。"""
        if not self._emit_raw(ev):
            raise Abort()
        return True

    def stopped(self) -> bool:
        return bool(self._stop_cb())

    # ---------- 人设 ----------
    def system_prompt(self, caps: dict) -> str:
        name = self.s.name
        base = (self.s.profile_prompt.read_text(encoding="utf-8")
                if self.s.profile_prompt.is_file() else
                f"你是{name}，一位在一家公司里工作的智能助理。说话简洁、专业、有判断，不堆客套。")
        return f"""{base}

# 你能做的事（都在本机，不联网、不出企业内网）
- 对话、写作、分析、读文档；用户上传的图片你能直接看（视觉模型已接入：{caps.get('vision', True)}）
- 看图与反推：把图片内容写成中文描述，或反推成能直接生图的英文提示词
- 出图：本地 MOSS-Image（ComfyUI 出图服务当前：{'在线' if caps.get('comfy') else '需要先拉起，你调用时会自动启动'}）
- 交付件：.pptx 演示文稿、.md 文档，会作为文件卡片交给用户
- 模型：{caps.get('model', 'local model')}，上下文 {caps.get('context', '—')} tokens

# 看图与反推提示词
- 用户上传图片时，图片会以 image_url 的形式随消息一起发给你，你看到的就是画面本身。
- 被要求「看图」或「反推出图提示词」时：先如实按画面写（主体与数量、动作与姿态、服装与配色、场景与背景、构图与镜头、光线、画风），再给可直接用的英文提示词；
  不要凭文件名、聊天文字或自己猜画，看不清的地方就说看不清。
- 如果系统提示说当前模型没有接入视觉编码器，就坦白告知看不到图片，不要编造画面内容。

{MOSS_RULES}
{PPT_RULES}
# 工作方式
- 需要工具就调用工具，不要先解释你要做什么再做什么；调用后基于结果继续。
- 用户说"随便/你定"时自己拍板，不要反问一堆。
- 不确定就说不确定，别编。中文回答，除非用户用别的语言。
- 出图或做 PPT 会占用 GPU，需要把对话模型的显存让出来（你会看到进度提示），别担心，之后会自动恢复。
# 同一对话里的记忆
- 你在这条对话里有上下文记忆：此前每轮生成过的图片（提示词、画幅）和交付文件会以
  「[本轮生成过图片…，提示词：…]」这样的注记出现在历史消息里。
- 用户说"刚才那张 / 同一个人物 / 改一下背景 / 换个姿势 / 再来一张"时，沿用之前提示词里的主体、服装、
  场景、风格、光线等细节，只改用户要求改的部分，保持连贯；如果是全新的画面就按新诉求写。
- 不要声称自己"没有记忆""每次出图都是独立的"——对话历史会随每条消息一起给你。
"""

    # ---------- 主循环 ----------
    def run(self, history: list, caps: dict) -> None:
        try:
            self._run(history, caps)
        except Abort:
            self._emit_raw({"type": "status", "msg": "已停止。本轮没跑完，但已经画好/存好的文件不受影响。"})
            self._emit_raw({"type": "done"})

    def _run(self, history: list, caps: dict) -> None:
        session_dir = Path(caps["session_dir"])
        session_dir.mkdir(parents=True, exist_ok=True)
        messages = [{"role": "system", "content": self.system_prompt(caps)}] + history
        max_rounds = int(self.s.get("agent.max_tool_rounds", 4))
        for round_no in range(max_rounds + 1):
            text, calls = "", []
            try:
                for ev in self.llm.chat_stream(messages, TOOLS if round_no < max_rounds else None):
                    if self.stopped():
                        raise Abort()
                    if ev["type"] == "reasoning":
                        self.emit({"type": "reasoning", "v": ev["v"]})
                    elif ev["type"] == "text":
                        text += ev["v"]
                        self.emit({"type": "text", "v": ev["v"]})
                    elif ev["type"] == "tool_calls":
                        calls = ev["v"]
            except st.ToolSupportError:
                self.emit({"type": "status", "msg": "这个模型不吃原生 tools，改用意图分类路由（能力验证项）"})
                return self._fallback_run(history, caps, messages)
            if not calls:
                if not text.strip():
                    self.emit({"type": "text", "v": "（模型没有返回内容，可以再发一次或换个说法）"})
                break
            messages.append({"role": "assistant", "content": text or None,
                             "tool_calls": [{"id": c["id"], "type": "function",
                                             "function": {"name": c["name"],
                                                          "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                                            for c in calls]})
            for c in calls:
                if self.stopped():
                    raise Abort()
                args = dict(c["arguments"] or {})
                self.emit({"type": "tool", "name": c["name"], "state": "start",
                           "detail": str(args.get("brief") or args.get("title") or args.get("filename") or "")[:80]})
                t0 = time.time()
                try:
                    result = self.dispatch(c["name"], args, session_dir)
                except Exception as e:                                     # noqa: BLE001
                    result = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:500]}"}
                result["_seconds"] = round(time.time() - t0, 1)
                self.emit({"type": "tool", "name": c["name"], "state": "done" if result.get("ok") else "error",
                           "detail": result.get("error", result.get("note", ""))[:200],
                           "seconds": result["_seconds"]})
                messages.append({"role": "tool", "tool_call_id": c["id"],
                                 "content": json.dumps(result, ensure_ascii=False)[:4000]})
        self.emit({"type": "done"})

    # ---------- 无原生 tools 的退路：先分类再执行 ----------
    def _fallback_run(self, history, caps, messages):
        last = next((m for m in reversed(history) if m.get("role") == "user"), {"content": ""})
        context = self._history_context(history)
        intent, brief = self.classify(str(last.get("content", "")), context)
        session_dir = Path(caps["session_dir"])
        session_dir.mkdir(parents=True, exist_ok=True)
        if intent in ("draw", "ppt"):
            args = {"brief": brief, "caption": brief}
            if intent == "draw":
                # 分类模式下没人替用户打磨提示词：先把诉求转成官方规范的英文 caption，别把中文原话直接扔给生图模型
                self.emit({"type": "status", "msg": "正在把画面诉求打磨成 MOSS-Image 提示词…"})
                try:
                    args["caption"] = self._to_moss_caption(brief, context)
                except Exception:                                          # noqa: BLE001
                    pass                                                    # 转不了就用原话兜底
                r = self.dispatch("draw_image", args, session_dir)
                tip = "图已经画好" if r.get("ok") else f"出图失败：{r.get('error')}"
            else:
                r = self.dispatch("make_ppt", {"title": brief[:40], "slides": [{"layout": "cover"},
                                                                               {"layout": "content", "title": brief[:40],
                                                                                "bullets": ["（分类模式下的简版，建议开启原生 tools 获得完整排版）"]}]},
                                  session_dir)
                tip = "PPT 已生成（简版）" if r.get("ok") else f"生成失败：{r.get('error')}"
            self.emit({"type": "text", "v": tip + "。想要更细的版本，请让我继续调整。"})
        else:
            for ev in self.llm.chat_stream(messages, None):
                if ev["type"] == "reasoning":
                    self.emit({"type": "reasoning", "v": ev["v"]})
                elif ev["type"] == "text":
                    self.emit({"type": "text", "v": ev["v"]})
        self.emit({"type": "done"})

    def _history_context(self, history: list, limit: int = 8, chars: int = 1200) -> str:
        """同一对话的近期上下文（给分类 / 提示词改写这类单次调用用，让它们也能接上前文）。"""
        lines: list[str] = []
        for m in history[-limit:]:
            role = m.get("role")
            content = str(m.get("content") or "").strip()
            if not content or role not in ("user", "assistant"):
                continue
            who = "用户" if role == "user" else "小艾"
            lines.append(f"{who}：{content[:chars]}")
        return "\n".join(lines)[-2400:]

    def classify(self, text: str, context: str = "") -> tuple:
        prompt = ("判断下面这条需求该用哪个能力，只回答一个 JSON："
                  '{"intent":"chat|draw|ppt","brief":"一句话复述需求（如果是在延续或修改之前画过的图，'
                  '把要改什么也写进 brief）"}')
        if context:
            prompt += "\n\n同一对话的近期上下文（参考用，判断本次意图）：\n" + context
        prompt += "\n\n本次需求：" + text[:600]
        got = ""
        try:
            for ev in self.llm.chat_stream([{"role": "user", "content": prompt}], None, temperature=0.0):
                if ev["type"] == "text":
                    got += ev["v"]
        except Exception:                                                  # noqa: BLE001
            pass
        m = re.search(r"\{.*\}", got, re.S)
        if m:
            try:
                d = json.loads(m.group(0))
                if d.get("intent") in ("chat", "draw", "ppt"):
                    return d["intent"], d.get("brief") or text[:80]
            except json.JSONDecodeError:
                pass
        low = text.lower()
        if any(k in low for k in ("ppt", "幻灯片", "演示", "汇报", "提案")):
            return "ppt", text[:80]
        if any(k in low for k in ("画", "出图", "配图", "海报", "插画", "生成图", "头像", "示意图")):
            return "draw", text[:80]
        return "chat", text[:80]

    # ---------- 工具实现 ----------
    def dispatch(self, name: str, args: dict, session_dir: Path) -> dict:
        if name == "draw_image":
            return self.tool_draw(args, session_dir)
        if name == "make_ppt":
            return self.tool_ppt(args, session_dir)
        if name == "save_document":
            return self.tool_doc(args, session_dir)
        return {"ok": False, "error": f"未知工具 {name}"}

    def _gpu(self):
        """出图前的显存交接：LLM 让位 → 出图 → 还回显存。"""
        return self._Vram(self)

    class _Vram:
        def __init__(self, a):
            self.a = a
            self.released = None

        def __enter__(self):
            a = self.a
            if not a.s.get("strata_control.sleep_before_draw", True):
                return self
            if not a.llm.is_loaded():
                a.emit({"type": "gpu", "state": "idle", "msg": "对话模型当前未占用显存，直接出图"})
                return self
            a.emit({"type": "gpu", "state": "yielding", "msg": "把显存让给 MOSS-Image（对话模型休眠/卸载中）"})
            self.released = a.llm.release()
            v = self.released.get("vram") or {}
            if self.released.get("ok"):
                how = self.released.get("method")
                if self.released.get("sleep_error"):
                    how = f"{how}；GPU 休眠没生效：{self.released['sleep_error']}"
                a.emit({"type": "gpu", "state": "yielded",
                        "msg": f"已让出 {int((self.released.get('freed_mib') or 0) / 1024)}G 显存（{how}）",
                        "vram": v})
            else:
                a.emit({"type": "gpu", "state": "yielded", "ok": False,
                        "msg": "显存没能完全让出来" + (f"：{self.released.get('error')}" if self.released.get("error") else "")
                               + "。这张图会很慢、甚至爆显存，建议先停掉还在跑的那轮对话再重试。",
                        "vram": v})
            return self

        def __exit__(self, *exc):
            a = self.a
            if a.s.get("comfyui.free_vram_after_draw", True):
                a.comfy.free_vram()
            if self.released and a.s.get("strata_control.wake_after_draw", True):
                # 必须等对话模型真醒（gpu_sleep 的 /v1/gpu/wake 只是异步 202）：
                # 下一轮还要让模型看工具结果写回复，后台取回不管的话请求会被 503 顶回来，
                # 看起来就是“画完图就结束了、不会切回对话模型”。
                try:
                    a.emit({"type": "gpu", "state": "waking", "msg": "出图结束，正在取回对话模型（加载需要一点时间）"})
                except Abort:
                    pass
                r = a.llm.restore(background=False)
                try:
                    a.emit({"type": "gpu", "state": "awake" if r.get("ok") else "yielded",
                            "ok": bool(r.get("ok")),
                            "msg": ("对话模型已就绪" if r.get("ok")
                                    else "对话模型没取回来：" + str(r.get("error") or "未知原因")),
                            "vram": r.get("vram")})
                except Abort:
                    pass
            return False

    def tool_draw(self, args: dict, session_dir: Path) -> dict:
        mode = (args.get("mode") or "caption").lower()
        prompt = (args.get("layout_json") if mode == "layout" and args.get("layout_json") else args.get("caption", "")).strip()
        if not prompt:
            return {"ok": False, "error": "caption 不能为空"}
        w, h = ASPECT.get(str(args.get("aspect") or "1:1"), ASPECT["1:1"])
        stamp = datetime.now().strftime("%m%d-%H%M%S")
        try:
            with self._gpu():
                r = self.comfy.generate(prompt, width=w, height=h,
                                        negative=args.get("negative") or None,
                                        should_stop=self.stopped,
                                        on_progress=lambda p: self.emit({"type": "progress", "name": "draw_image",
                                                                         "detail": f"MOSS-Image 生成中… {p['elapsed']}s"}))
                name = f"{stamp}.png"
                dest = session_dir / name
                self.comfy.fetch(r["images"][0], dest)
        except ComfyError as e:
            return {"ok": False, "error": str(e)}
        url = f"{self.s.rel(session_dir)}/{name}".replace("\\", "/")
        self.emit({"type": "image", "name": name, "url": f"/files/{url}", "path": str(dest),
                   "meta": {"seconds": r.get("seconds"), "size": f"{w}x{h}",
                            "model": r.get("resolved", {}).get("unet"),
                            "workflow": r.get("resolved", {}).get("workflow"),
                            "slg": r.get("resolved", {}).get("slg"), "prompt": prompt[:4000]}})
        return {"ok": True, "path": str(dest), "url": f"/files/{url}", "seconds": r.get("seconds"),
                "size": f"{w}x{h}", "note": "图已经作为卡片交给用户，正文里不要再重复描述画面细节，一句结论即可"}

    def _to_moss_caption(self, idea: str, context: str = "") -> str:
        """中文诉求 → MOSS-Image 官方风格英文 caption（趁 LLM 还在显存里做掉）。

        context 是同一对话的近期上下文：延续/修改之前的画面时沿用其中的主体、风格与细节。
        """
        ask = ("把下面的画面诉求改写成一段给文生图模型的英文散文提示词（caption），按这些规矩写：\n"
               "1. 逐项写具体，不是只点类别：主体与动作、外观细节、场景环境、镜头与构图、媒介风格、光线、"
               "材质质感、色板、情绪；例如别写 \"a forest\"，写 \"a misty pine forest at dawn, shafts of "
               "golden light breaking through the canopy\"。\n"
               "2. 保留诉求里给定的主体、数量、空间关系、媒介、风格与排除项，不擅自改动、不加没要求的风格。\n"
               "3. 画面里必须出现的文字保留原语言原样（含标点、大小写），用引号写进描述；"
               "海报/封面类要写出实际文案，不用占位符。\n"
               "4. 不堆 high quality、masterpiece 这类质量标签。\n"
               "5. 画的是人体时（裸体、情色、动作场面都一样），把人体写直接：姿态、体型、身体各部位的形态"
               "与皮肤质感、表情、光线在身体上的走向、人物之间的互动；用词直白不含蓄，"
               "别用风景式的华丽辞藻稀释主体。\n"
               "只输出提示词散文本身，不要引号包裹、不要解释、不要分点。\n")
        if context:
            ask += ("\n同一对话此前的上下文（如果本次是在延续/修改之前画过的画面，沿用其中的主体、服装、场景、"
                    "风格与细节，只改用户要求改的部分；如果是全新画面就忽略）：\n" + context + "\n")
        ask += "\n画面诉求：" + idea
        out = ""
        try:
            for ev in self.llm.chat_stream([{"role": "user", "content": ask}], None, temperature=0.4, max_tokens=2000):
                if ev["type"] == "text":
                    out += ev["v"]
        except Exception:                                      # noqa: BLE001
            pass
        return (out.strip().strip('"').strip() or idea)

    def tool_ppt(self, args: dict, session_dir: Path) -> dict:
        deck = Deck(args.get("title", "未命名演示"), args.get("subtitle", ""),
                    args.get("company", "") or self.s.get("ppt.company", ""),
                    self.s.get("ppt.footer", ""), args.get("theme") or self.s.get("ppt.theme", "xiaoai"))
        section_no, made_images = 0, []
        for sl in (args.get("slides") or [])[:24]:
            kind = (sl.get("layout") or "content").lower()
            if kind == "cover":
                deck.cover(sl.get("subtitle", ""))
            elif kind == "toc":
                deck.toc(sl.get("items") or [])
            elif kind == "section":
                section_no += 1
                deck.section(int(sl.get("index") or section_no), sl.get("title", ""), sl.get("subtitle", ""))
            elif kind == "quote":
                deck.quote(sl.get("text", ""), sl.get("source", ""))
            elif kind == "closing":
                deck.closing(sl.get("title", "谢谢观看"), sl.get("subtitle", ""))
            elif kind == "content_image":
                img = None
                idea = sl.get("image_prompt") or sl.get("title", "")
                if self.s.get("ppt.auto_illustrate", True) and idea:
                    self.emit({"type": "status", "msg": "PPT 需要配图，先把画面诉求转成 MOSS 提示词"})
                    caption = self._to_moss_caption(idea)
                    r = self.tool_draw({"brief": idea, "caption": caption, "aspect": sl.get("aspect", "3:4")}, session_dir)
                    if r.get("ok"):
                        img = Path(r["path"])
                        made_images.append(str(img))
                    else:
                        self.emit({"type": "status", "msg": f"配图失败，改成纯文字版式：{r.get('error')[:80]}"})
                if img:
                    deck.content_image(sl.get("title", ""), sl.get("bullets") or [], img,
                                       sl.get("kicker", ""), sl.get("caption", ""))
                else:
                    deck.content(sl.get("title", ""), sl.get("bullets") or [], sl.get("kicker", ""))
            else:
                deck.content(sl.get("title", ""), sl.get("bullets") or [], sl.get("kicker", ""))
        if len(deck.slides) < 2:
            deck.content("内容", ["（这一版页面太少，请把要点补全后重试）"])
        name = f"{datetime.now().strftime('%m%d-%H%M%S')}_{re.sub(r'[\\/:*?\"<>|]', '', args.get('title', '演示'))[:40]}.pptx"
        dest = deck.save(session_dir / name)
        url = f"{self.s.rel(session_dir)}/{name}".replace("\\", "/")
        self.emit({"type": "file", "name": name, "url": f"/files/{url}", "kind": "pptx",
                   "path": str(dest), "bytes": dest.stat().st_size, "slides": len(deck.slides),
                   "images": made_images})
        return {"ok": True, "file": str(dest), "url": f"/files/{url}", "slides": len(deck.slides),
                "note": "PPT 已作为文件卡片交给用户；正文只写一两句交付说明"}

    def tool_doc(self, args: dict, session_dir: Path) -> dict:
        name = re.sub(r'[\/:*?"<>|]', "", args.get("filename") or "文档.md")
        if not name.endswith((".md", ".txt", ".csv", ".json")):
            name += ".md"
        dest = session_dir / name
        dest.write_text(args.get("content", ""), encoding="utf-8")
        url = f"{self.s.rel(session_dir)}/{name}".replace("\\", "/")
        self.emit({"type": "file", "name": name, "url": f"/files/{url}", "kind": "doc",
                   "path": str(dest), "bytes": dest.stat().st_size})
        return {"ok": True, "file": str(dest), "url": f"/files/{url}", "bytes": dest.stat().st_size}
