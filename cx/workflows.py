"""出图工作流管理：内置固定 MOSS-Image + 自定义工作流（workflows/ 目录里的 JSON）。

支持两种来源：
  - API 格式（ComfyUI 菜单「导出 (API)」得到的 {节点id: {class_type, inputs}}），直接使用；
  - ComfyUI 界面工作流（nodes/links），借 /object_info 自动转成 API 格式（子图会先展开）；
  - ComfyUI 官方内置模板（comfyui_workflow_templates_json），可在界面里搜索并一键导入。

自定义工作流的参数注入靠自动识别（正向/负面提示词节点、Empty*Latent 尺寸节点、seed），
也支持占位符：${prompt} ${negative} ${width} ${height} ${seed} ${steps} ${cfg}。
"""
from __future__ import annotations

import copy
import json
import random
import re
from pathlib import Path

from .workflow_convert import WorkflowConvertError, is_api_workflow, ui_to_api, unwrap_workflow

BUILTIN = "builtin"
FILE_PREFIX = "file:"
_BUILTIN_NAME = "内置 MOSS-Image 工作流"


class WorkflowError(RuntimeError):
    pass


def _safe_name(name: str) -> str:
    base = Path(str(name or "workflow.json")).name.strip() or "workflow.json"
    base = re.sub(r'[\\/:*?"<>|]', "_", base)
    if not base.lower().endswith(".json"):
        base += ".json"
    return base[:120]


def _official_template_dirs(comfy) -> tuple[Path | None, Path | None]:
    """定位 ComfyUI 安装的官方模板包（comfyui_workflow_templates_json/templates）。"""
    roots: list[Path] = []
    py = getattr(comfy, "python", None)
    if py:
        p = Path(py)
        roots += [p.parent / "Lib" / "site-packages", p.parent / "lib" / "site-packages",
                  p.parent.parent / "Lib" / "site-packages", p.parent.parent / "lib" / "site-packages"]
    main = getattr(comfy, "main", None)
    if main:
        m = Path(main)
        for base in (m.parent, m.parent.parent, m.parent.parent.parent):
            roots += [base / "python_embeded" / "Lib" / "site-packages",
                      base / "Lib" / "site-packages", base / "lib" / "site-packages",
                      base / ".venv" / "Lib" / "site-packages"]
    seen: set[str] = set()
    for root in roots:
        try:
            key = str(root.resolve()).lower()
        except OSError:
            key = str(root).lower()
        if key in seen:
            continue
        seen.add(key)
        tdir = root / "comfyui_workflow_templates_json" / "templates"
        if tdir.is_dir() and ((tdir / "index.zh.json").is_file() or (tdir / "index.json").is_file()):
            return tdir, root
    return None, None


def _official_index(tdir: Path) -> list:
    for fn in ("index.zh.json", "index.json"):
        p = tdir / fn
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                return []
            return data if isinstance(data, list) else []
    return []


class WorkflowStore:
    def __init__(self, st, comfy):
        self.st = st
        self.comfy = comfy

    # ---------- 目录与路径 ----------
    @property
    def directory(self) -> Path:
        raw = str(self.st.get("moss.workflows_dir", self.st.get("comfyui.workflows_dir", "workflows")) or "workflows")
        p = Path(raw)
        return p if p.is_absolute() else (Path(self.st.root) / p)

    def _ensure_dir(self) -> Path:
        d = self.directory
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _path_for_id(self, wid: str) -> Path | None:
        wid = str(wid or "")
        if not wid.startswith(FILE_PREFIX):
            return None
        name = _safe_name(wid[len(FILE_PREFIX):])
        return self.directory / name

    def _id_for_file(self, p: Path) -> str:
        return FILE_PREFIX + p.name

    def _active_id(self) -> str:
        wid = str(self.st.get("moss.workflow", BUILTIN) or BUILTIN).strip()
        if wid and not wid.startswith(FILE_PREFIX) and wid != BUILTIN:
            # 兼容手写 settings.json 只写文件名的情况
            if wid.lower().endswith(".json"):
                return FILE_PREFIX + _safe_name(wid)
            return BUILTIN
        return wid or BUILTIN

    def _set_active(self, wid: str) -> None:
        self.st.set("moss.workflow", wid)
        self.st.save()

    def _comfy_workflows_dir(self) -> Path:
        """ComfyUI 自己保存的工作流目录：从 main.py 所在目录推导（兼容便携包/整合包/仓库版）。"""
        main = getattr(self.comfy, "main", None)
        base = Path(main).parent if main else None
        if base is None:
            root_s = str(self.st.get("comfyui.root", "") or "").strip()
            if root_s:
                r = Path(root_s)
                base = r / "ComfyUI" if (r / "ComfyUI" / "main.py").is_file() else r
        if base is None:
            return Path(self.st.root) / "user" / "default" / "workflows"
        return base / "user" / "default" / "workflows"

    # ---------- 读取与识别 ----------
    @staticmethod
    def _read_json(p: Path):
        return json.loads(Path(p).read_text(encoding="utf-8-sig"))

    @staticmethod
    def _kind(obj) -> str:
        obj = unwrap_workflow(obj)
        if is_api_workflow(obj):
            return "api"
        if isinstance(obj, dict) and isinstance(obj.get("nodes"), list) and "links" in obj:
            return "ui"
        return "invalid"

    @staticmethod
    def _summarize(obj, kind: str) -> str:
        if kind == "api":
            wf = unwrap_workflow(obj)
            classes = [str(v.get("class_type") or "") for v in wf.values() if isinstance(v, dict)]
            saves = [c for c in classes if "save" in c.lower() or "preview" in c.lower()]
            return f"API 工作流 · {len(classes)} 个节点" + (f" · 输出 {saves[0]}" if saves else " · 未发现保存节点")
        if kind == "ui":
            nodes = obj.get("nodes") or []
            subs = ((obj.get("definitions") or {}).get("subgraphs") or [])
            active_subs = [s for s in nodes if any(str(s.get("id")) == str(n.get("type")) for n in nodes)]
            extra = f" · 含 {len(subs)} 个子图（可能无法自动转换）" if subs else " · 自动转换"
            return f"界面工作流 · {len(nodes)} 个节点{extra}"
        return "不是有效的 ComfyUI 工作流 JSON"

    # ---------- 列表 ----------
    def list(self) -> dict:
        self._ensure_dir()
        active = self._active_id()
        entries = [{
            "id": BUILTIN, "name": _BUILTIN_NAME, "kind": "builtin", "source": "内置",
            "summary": "固定版式：UNETLoader + Qwen3.5 文本编码器 + KSampler + SLG（参数取 settings.json 的 moss.*）",
            "active": active == BUILTIN, "deletable": False,
        }]
        for p in sorted(self.directory.glob("*.json"), key=lambda x: x.name.lower()):
            wid = self._id_for_file(p)
            try:
                obj = self._read_json(p)
                kind = self._kind(obj)
                summary = self._summarize(obj, kind)
                err = "" if kind != "invalid" else summary
            except Exception as e:                                   # noqa: BLE001
                kind, summary, err = "invalid", f"读取失败：{e}", str(e)
            entries.append({"id": wid, "name": p.stem, "kind": kind, "source": "本地",
                            "summary": summary, "active": active == wid, "deletable": True,
                            "error": err, "bytes": p.stat().st_size})
        if active != BUILTIN and not any(e["id"] == active and e["kind"] != "invalid" for e in entries):
            active_effective = BUILTIN
        else:
            active_effective = active
        active_name = next((e["name"] for e in entries if e["id"] == active_effective), _BUILTIN_NAME)
        return {"active": active_effective, "configured": active, "active_name": active_name,
                "workflows": entries, "dir": str(self.directory),
                "comfy_alive": bool(self.comfy.alive())}

    def list_comfy(self) -> dict:
        d = self._comfy_workflows_dir()
        rows = []
        if d.is_dir():
            for p in d.glob("*.json"):
                try:
                    stt = p.stat()
                except OSError:
                    continue
                rows.append({"name": p.name, "title": p.stem, "bytes": stt.st_size,
                             "mtime": int(stt.st_mtime)})
        rows.sort(key=lambda r: r["mtime"], reverse=True)
        return {"dir": str(d), "workflows": rows, "comfy_alive": bool(self.comfy.alive())}

    # ---------- 选择 / 上传 / 删除 ----------
    def select(self, wid: str) -> dict:
        wid = str(wid or "").strip()
        data = self.list()
        found = next((e for e in data["workflows"] if e["id"] == wid), None)
        if not found:
            raise WorkflowError("找不到这个工作流（刷新一下列表）")
        if found.get("kind") == "invalid":
            raise WorkflowError("这个 JSON 不是有效的 ComfyUI 工作流：" + str(found.get("summary", "")))
        self._set_active(wid)
        return {"ok": True, "active": wid, "active_name": found["name"]}

    def _convert_ui(self, obj) -> dict:
        if not self.comfy.alive(force_probe=True):
            raise WorkflowError(f"ComfyUI 未运行（{self.comfy.base}），无法读取节点定义自动转换界面工作流；"
                                "请先拉起 ComfyUI 或在 ComfyUI 里导出 API 格式")
        try:
            return ui_to_api(unwrap_workflow(obj), self.comfy.object_info)
        except WorkflowConvertError as e:
            raise WorkflowError(f"界面工作流自动转换失败：{e}。请在 ComfyUI 里用「导出 (API)」保存后上传") from None

    def _write_new(self, src_name: str, api_wf: dict):
        d = self._ensure_dir()
        base = _safe_name(src_name)
        stem, p = Path(base).stem, d / base
        idx = 2
        while p.exists():
            p = d / f"{stem} ({idx}).json"
            idx += 1
        p.write_text(json.dumps(api_wf, ensure_ascii=False, indent=1), encoding="utf-8")
        return p

    def save_uploaded(self, name: str, content) -> dict:
        if isinstance(content, str):
            try:
                obj = json.loads(content.lstrip("\ufeff"))
            except json.JSONDecodeError as e:
                raise WorkflowError(f"JSON 解析失败：{e}") from None
        else:
            obj = content
        kind = self._kind(obj)
        if kind == "invalid":
            raise WorkflowError("不是有效的 ComfyUI 工作流 JSON（既不是 API 格式，也不是界面工作流）")
        if kind == "ui":
            api_wf = self._convert_ui(obj)          # 转换成功就存成 API 格式，生成时不用再转
        else:
            api_wf = unwrap_workflow(obj)
        p = self._write_new(name, api_wf)
        return {"ok": True, "id": self._id_for_file(p), "name": p.stem, "dir": str(p.parent)}

    def import_comfy(self, name: str) -> dict:
        src_dir = self._comfy_workflows_dir()
        clean = Path(str(name or "")).name
        p = (src_dir / clean).resolve()
        if p.parent != src_dir.resolve() or not p.is_file() or p.suffix.lower() != ".json":
            raise WorkflowError("ComfyUI 工作流文件不存在")
        try:
            obj = self._read_json(p)
        except Exception as e:                                       # noqa: BLE001
            raise WorkflowError(f"读取失败：{e}") from None
        kind = self._kind(obj)
        if kind == "invalid":
            raise WorkflowError("这不是有效的 ComfyUI 工作流 JSON")
        api_wf = self._convert_ui(obj) if kind == "ui" else unwrap_workflow(obj)
        out = self._write_new(p.name, api_wf)
        return {"ok": True, "id": self._id_for_file(out), "name": out.stem, "from": p.name}

    def delete(self, wid: str) -> dict:
        p = self._path_for_id(wid)
        if p is None or p.parent.resolve() != self.directory.resolve():
            raise WorkflowError("不能删除内置工作流，或工作流 id 不合法")
        if not p.is_file():
            raise WorkflowError("文件已经不在了")
        p.unlink()
        if self._active_id() == str(wid):
            self._set_active(BUILTIN)
        return {"ok": True, "deleted": p.name}

    # ---------- ComfyUI 官方内置模板 ----------
    def _official_rows(self) -> tuple[Path | None, list[dict]]:
        tdir, _root = _official_template_dirs(self.comfy)
        if tdir is None:
            return None, []
        try:
            if (tdir / "index.zh.json").is_file():
                mt = (tdir / "index.zh.json").stat().st_mtime
            else:
                mt = (tdir / "index.json").stat().st_mtime
        except OSError:
            mt = 0
        cache = getattr(self, "_official_cache", None)
        if cache and cache[0] == str(tdir) and cache[1] == mt:
            return tdir, cache[2]
        rows: list[dict] = []
        for mod in _official_index(tdir):
            if not isinstance(mod, dict):
                continue
            cat = str(mod.get("title") or mod.get("category") or "")
            mtype = str(mod.get("type") or "")
            module = str(mod.get("moduleName") or "")
            for t in mod.get("templates") or []:
                if not isinstance(t, dict):
                    continue
                nm = str(t.get("name") or "").strip()
                if not nm or not (tdir / f"{nm}.json").is_file():
                    continue
                tags = [str(x) for x in (t.get("tags") or []) if x is not None]
                models = [str(x) for x in (t.get("models") or []) if x is not None]
                api = (nm.lower().startswith("api_")
                       or any(x.strip().lower() == "api" for x in tags)
                       or t.get("openSource") is False)
                rows.append({
                    "name": nm, "title": str(t.get("title") or nm),
                    "description": str(t.get("description") or ""),
                    "tags": tags, "models": models,
                    "type": mtype, "category": cat, "module": module,
                    "api": bool(api),
                    "open_source": t.get("openSource"),
                })
        self._official_cache = (str(tdir), mt, rows)
        return tdir, rows

    def official(self, query: str = "", type_: str = "", local_only: bool = True, limit: int = 60) -> dict:
        """列出 ComfyUI 官方内置工作流模板（来自 comfyui_workflow_templates_json 的本地索引）。"""
        tdir, rows = self._official_rows()
        if tdir is None:
            return {"ok": False, "error": "没找到 ComfyUI 官方模板包（comfyui_workflow_templates_json）",
                    "templates": [], "total": 0}
        q = str(query or "").strip().lower()
        tt = str(type_ or "").strip().lower()
        out = []
        for r in rows:
            if tt and str(r.get("type") or "").lower() != tt:
                continue
            if local_only and r.get("api"):
                continue
            if q:
                hay = " ".join([r.get("name", ""), r.get("title", ""), r.get("description", ""),
                                " ".join(r.get("tags") or []), " ".join(r.get("models") or []),
                                r.get("category", "")]).lower()
                if q not in hay:
                    continue
            out.append(r)
        total = len(out)
        limit = max(1, min(int(limit or 60), 200))
        return {"ok": True, "total": total, "templates": out[:limit], "dir": str(tdir),
                "source": "comfyui_workflow_templates_json"}

    def import_official(self, name: str) -> dict:
        """把某个 ComfyUI 官方模板转成 API 工作流存进 workflows/ 并切换为当前使用。"""
        nm = str(name or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", nm) or nm.startswith("."):
            raise WorkflowError("官方模板名不合法")
        tdir, rows = self._official_rows()
        if tdir is None:
            raise WorkflowError("没找到 ComfyUI 官方模板包（comfyui_workflow_templates_json）")
        src = tdir / f"{nm}.json"
        if not src.is_file():
            raise WorkflowError("找不到这个官方模板文件")
        meta = next((r for r in rows if r["name"] == nm), {}) or {}
        try:
            obj = self._read_json(src)
        except Exception as e:                                       # noqa: BLE001
            raise WorkflowError(f"读取官方模板失败：{e}") from None
        kind = self._kind(obj)
        if kind == "invalid":
            raise WorkflowError("这个官方模板文件不是有效的 ComfyUI 工作流")
        if not self.comfy.alive():
            if not self.st.get("comfyui.autostart", True):
                raise WorkflowError("ComfyUI 未运行：导入官方模板需要先启动 ComfyUI（要读节点定义把界面工作流转成 API）")
            r = self.comfy.start()
            if not r.get("alive"):
                raise WorkflowError("ComfyUI 没启动起来，暂时无法转换官方模板")
        try:
            api_wf = self._convert_ui(obj) if kind == "ui" else unwrap_workflow(obj)
        except WorkflowError:
            raise
        except Exception as e:                                       # noqa: BLE001
            raise WorkflowError(f"官方模板转换失败：{str(e)[:300]}") from None
        title = str(meta.get("title") or nm).strip() or nm
        filename = _safe_name("官方-" + title[:70])
        d = self._ensure_dir()
        out = d / filename
        out.write_text(json.dumps(api_wf, ensure_ascii=False, indent=1), encoding="utf-8")
        wid = self._id_for_file(out)
        self._set_active(wid)
        return {"ok": True, "id": wid, "name": out.stem, "from": src.name,
                "title": title, "models": meta.get("models") or [], "api": bool(meta.get("api"))}

    # ---------- 加载并生成可提交的 API 工作流 ----------
    def load_active(self) -> tuple[dict, str] | None:
        """内置返回 None；否则返回 (API 格式 workflow dict, 名称)。"""
        wid = self._active_id()
        if wid == BUILTIN:
            return None
        p = self._path_for_id(wid)
        if p is None or not p.is_file():
            raise WorkflowError("选中的工作流文件不存在，请到「出图工作流」里重新选择")
        try:
            obj = self._read_json(p)
        except Exception as e:                                       # noqa: BLE001
            raise WorkflowError(f"读取工作流失败：{e}") from None
        kind = self._kind(obj)
        if kind == "api":
            return unwrap_workflow(obj), p.stem
        if kind == "ui":
            return self._convert_ui(obj), p.stem
        raise WorkflowError("选中的文件不是有效的 ComfyUI 工作流")

    # ---------- 参数注入 ----------
    def build(self, wf: dict, name: str, prompt: str, *, width: int, height: int,
              negative: str | None = None, seed: int | None = None,
              steps: int | None = None, cfg: float | None = None) -> tuple[dict, dict]:
        wf = copy.deepcopy(wf)
        seed0 = int(seed if seed is not None else random.randrange(1, 2 ** 48))
        st_steps = steps if steps is not None else self.st.get("moss.steps", 40)
        st_cfg = cfg if cfg is not None else self.st.get("moss.cfg", 3.0)
        neg_for_ph = negative if negative is not None else str(self.st.get("moss.negative", "") or "")
        ph = {"prompt": str(prompt), "negative": str(neg_for_ph), "width": str(int(width)),
              "height": str(int(height)), "seed": str(seed0), "steps": str(st_steps), "cfg": str(st_cfg)}
        used = {"prompt": False}

        def sub(s: str) -> str:
            out = s
            for k, v in ph.items():
                token = "${" + k + "}"
                if token in out:
                    if k == "prompt":
                        used["prompt"] = True
                    out = out.replace(token, v)
            return out

        for node in wf.values():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            for k, v in list(inputs.items()):
                if isinstance(v, str) and "${" in v:
                    inputs[k] = sub(v)

        # 正向提示词节点：从 sampler 的 positive 输入向上找带 text/prompt 的编码节点
        pos_targets = _find_text_targets(wf, "positive")
        if pos_targets:
            for nid, key in pos_targets:
                wf[nid]["inputs"][key] = prompt
        elif not used["prompt"]:
            # 兜底：找一个看起来像正向文本编码的节点
            fallback = _fallback_text_target(wf, prefer=("clip", "textencode", "prompt"))
            if not fallback:
                raise WorkflowError(
                    "没能在这个工作流里识别到正向提示词输入节点；可在提示词里用 ${prompt} 占位符，或换一个标准文生图工作流")
            wf[fallback[0]]["inputs"][fallback[1]] = prompt

        if negative is not None:
            # 负向链路的终点如果和正向是同一个文本节点（比如负向只是 ConditioningZeroOut(正向)），
            # 不能把用户传的 negative 写进去覆盖正向提示词，直接跳过。
            pos_ids = {nid for nid, _key in (pos_targets or [])}
            pos_pairs = set(pos_targets or [])
            if not pos_targets and not used["prompt"]:
                fb = _fallback_text_target(wf, prefer=("clip", "textencode", "prompt"))
                if fb:
                    pos_ids.add(fb[0])
                    pos_pairs.add(fb)
            for nid, key in _find_text_targets(wf, "negative"):
                if nid in pos_ids or (nid, key) in pos_pairs:
                    continue
                wf[nid]["inputs"][key] = str(negative)

        # 画幅：覆盖 Empty*Latent* 的 width/height
        for node in wf.values():
            if not isinstance(node, dict):
                continue
            ct = str(node.get("class_type") or "").lower()
            inputs = node.get("inputs") or {}
            if isinstance(inputs, dict) and "width" in inputs and "height" in inputs and (
                    ("latent" in ct and "empty" in ct) or ct in ("emptylatentimage", "emptyflux2latentimage")):
                inputs["width"] = int(width)
                inputs["height"] = int(height)

        # seed 随机化（未显式给 seed 时，每次出图换一个）
        for node in wf.values():
            if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
                continue
            inputs = node["inputs"]
            for key in ("seed", "noise_seed"):
                v = inputs.get(key)
                if isinstance(v, int) and not isinstance(v, bool):
                    inputs[key] = seed0
        # 显式传 steps/cfg 时覆盖 sampler 的对应数值
        if steps is not None or cfg is not None:
            for node in wf.values():
                if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
                    continue
                inputs = node["inputs"]
                if steps is not None and isinstance(inputs.get("steps"), int):
                    inputs["steps"] = int(steps)
                if cfg is not None and isinstance(inputs.get("cfg"), (int, float)) and not isinstance(inputs.get("cfg"), bool):
                    inputs["cfg"] = float(cfg)

        resolved = {"workflow": name, "custom": True, "unet": None, "slg": False,
                    "nodes": len(wf), "seed": seed0}
        return wf, resolved


# ---------- 文本节点识别辅助 ----------
_EXCLUDE_LINK_KEYS = {
    "clip", "vae", "model", "latent_image", "samples", "noise", "sigmas", "sampler", "guider",
    "image", "images", "mask", "audio", "video", "control_net", "upscale_model", "clip_vision",
    "style_model", "gligen", "mask_image", "pixels", "latent", "conditioning_to_stage",
}


def _all_strings(wf: dict) -> list[str]:
    out = []
    for node in wf.values():
        if isinstance(node, dict) and isinstance(node.get("inputs"), dict):
            out.extend(v for v in node["inputs"].values() if isinstance(v, str))
    return out


def _is_prompt_key(key: str) -> bool:
    """这条连线是否可能传递提示词文本（跳过 system_prompt / negative 与结构性连线）。

    conditioning / conditioning_* 这类包装输入要允许穿过（例如 ConditioningKrea2Rebalance、
    ConditioningZeroOut），最终才能走到真正的 CLIPTextEncode / 文本节点。
    """
    k = str(key or "").lower()
    if "system" in k or "negative" in k or k.startswith("neg_"):
        return False
    return k not in _EXCLUDE_LINK_KEYS


def _find_text_targets(wf: dict, field: str) -> list[tuple[str, str]]:
    """从所有节点的 field（positive/negative）连线向上找提示词来源节点。

    兼容常见串法：CLIPTextEncode.text 直接是字符串；或经 PreviewAny / 条件开关
    （ComfySwitchNode、rgthree Any Switch）/ 字符串处理节点（easy promptReplace）
    连到 PrimitiveStringMultiline 的 value 上。
    """
    starts = []
    for nid, node in wf.items():
        if not isinstance(node, dict):
            continue
        v = (node.get("inputs") or {}).get(field)
        if isinstance(v, (list, tuple)) and len(v) == 2 and str(v[0]) in wf:
            starts.append(str(v[0]))
    found: list[tuple[str, str]] = []
    seen: set[tuple[str, bool]] = set()

    def walk(nid: str, depth: int = 0, via_text: bool = False):
        if depth > 30 or nid not in wf:
            return
        key_seen = (nid, via_text)
        if key_seen in seen:
            return
        seen.add(key_seen)
        node = wf[nid]
        inputs = node.get("inputs") if isinstance(node, dict) else None
        if not isinstance(inputs, dict):
            return
        ct = str(node.get("class_type") or "").lower()
        title = str(node.get("title") or ((node.get("_meta") or {}).get("title") or "")).lower()
        if any(tag in title for tag in ("system", "系统", "negative", "负面", "反向提示", "负向提示")):
            return                                 # 系统提示词 / 负向提示词节点不能被当成正向提示词目标
        primitive = any(tag in ct for tag in ("primitive", "string", "text")) and "encode" not in ct
        for key in ("text", "prompt"):
            if isinstance(inputs.get(key), str):
                found.append((nid, key))
                return
        if via_text or primitive:
            for key in ("value", "string", "text", "prompt"):
                if isinstance(inputs.get(key), str):
                    found.append((nid, key))
                    return
        for k, v in inputs.items():
            if str(k).lower() in _EXCLUDE_LINK_KEYS or not _is_prompt_key(k):
                continue
            if isinstance(v, (list, tuple)) and len(v) == 2 and str(v[0]) in wf:
                walk(str(v[0]), depth + 1, via_text=True)

    for s in starts:
        walk(s)
    return found


def _fallback_text_target(wf: dict, prefer=()) -> tuple[str, str] | None:
    for nid, node in wf.items():
        if not isinstance(node, dict):
            continue
        ct = str(node.get("class_type") or "").lower()
        inputs = node.get("inputs") or {}
        for key in ("text", "prompt"):
            if isinstance(inputs.get(key), str) and any(p in ct for p in prefer):
                return nid, key
    return None
