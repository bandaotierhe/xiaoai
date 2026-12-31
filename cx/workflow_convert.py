"""把 ComfyUI 界面保存的工作流（nodes/links）转成 /prompt 能吃的 API 格式（{id: {class_type, inputs}}）。

只做纯数据转换，不依赖 ComfyUI 前端。节点输入名/默认控件顺序来自 /object_info/<节点类型>；
新版界面保存的 widgets_values_named 直接可用，老版按 schema 顺序回退匹配。
子图（subgraph）会先展开成平铺节点；缺失节点 / 前端专用节点会明确报错。
"""
from __future__ import annotations

import copy


class WorkflowConvertError(RuntimeError):
    pass


_SKIP_TYPES = {
    "Note", "MarkdownNote", "Reroute", "PrimitiveNode",
    "Fast Groups Muter (rgthree)", "Fast Groups Bypasser (rgthree)",
    "Fast Groups Muter", "Fast Groups Bypasser",
}


def is_api_workflow(obj) -> bool:
    if not isinstance(obj, dict) or not obj:
        return False
    if "nodes" in obj and "links" in obj:
        return False
    vals = list(obj.values())
    if not all(isinstance(v, dict) and "class_type" in v for v in vals):
        return False
    return any(isinstance(v.get("inputs"), dict) for v in vals)


def unwrap_workflow(obj):
    """兼容 `{prompt: {...}}` / `{workflow: {...}}` 包裹与字符串 JSON。"""
    if isinstance(obj, str):
        import json
        obj = json.loads(obj)
    if isinstance(obj, dict):
        for key in ("prompt", "workflow", "api", "output"):
            inner = obj.get(key)
            if isinstance(inner, dict) and is_api_workflow(inner):
                return inner
        if isinstance(obj, dict) and "nodes" in obj and isinstance(obj.get("nodes"), list):
            return obj
    return obj


def _links_map(links_raw) -> dict:
    out = {}
    for item in links_raw or []:
        if isinstance(item, (list, tuple)) and len(item) >= 6:
            lid, oid, oslot, tid, tslot, typ = item[:6]
        elif isinstance(item, dict):
            lid = item.get("id")
            oid = item.get("origin_id")
            oslot = item.get("origin_slot", 0)
            tid = item.get("target_id")
            tslot = item.get("target_slot", 0)
            typ = item.get("type", "")
        else:
            continue
        if lid is None:
            continue
        out[lid] = {"id": lid, "origin_id": oid, "origin_slot": oslot,
                    "target_id": tid, "target_slot": tslot, "type": typ}
    return out


_WIDGET_TYPES = {"INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"}
_DYNAMIC_TYPES = {"COMFY_DYNAMICCOMBO_V3", "COMFY_DYNAMICSLOT_V3", "COMFY_AUTOGROW_V3", "COMFY_DYNAMICGROUP_V3"}
_AE_TYPES = {"Anything Everywhere", "Anything Everywhere3", "Anything Everywhere?", "Prompts Everywhere"}


def _schema_inputs(schema: dict):
    """按 schema 顺序产出 (name, type, config, required)。"""
    inp = (schema.get("input") or {})
    for group in ("required", "optional"):
        fields = inp.get(group) or {}
        if not isinstance(fields, dict):
            continue
        for name, spec in fields.items():
            if isinstance(spec, (list, tuple)) and spec:
                typ = spec[0]
                cfg = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
            else:
                continue
            yield name, typ, cfg, group == "required"


def _is_dynamic(typ) -> bool:
    return isinstance(typ, str) and typ in _DYNAMIC_TYPES


def _is_widget(typ, cfg: dict) -> bool:
    """这个输入在界面上是一个控件（有值可填），而不是纯连线。"""
    if cfg.get("forceInput"):
        return False
    if isinstance(typ, list):
        return True
    return typ in _WIDGET_TYPES


def _dynamic_option(cfg: dict, key):
    """COMFY_DYNAMICCOMBO_V3：按当前选中的 key 找 option 定义。"""
    opts = cfg.get("options") if isinstance(cfg, dict) else None
    if not isinstance(opts, list):
        return None
    for opt in opts:
        if isinstance(opt, dict) and opt.get("key") == key:
            return opt
    return None


def _option_sub_inputs(opt: dict):
    """动态选项里的子控件，产出 (name, type, config)。"""
    if not isinstance(opt, dict):
        return
    inputs = opt.get("inputs") or {}
    for group in ("required", "optional"):
        fields = inputs.get(group) or {}
        if not isinstance(fields, dict):
            continue
        for sname, spec in fields.items():
            if not (isinstance(spec, (list, tuple)) and spec):
                continue
            styp = spec[0]
            scfg = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
            if _is_dynamic(styp):
                continue
            if _is_widget(styp, scfg):
                yield sname, styp, scfg


def _all_input_names(schema: dict) -> set:
    return {name for name, _typ, _cfg, _req in _schema_inputs(schema)}


def _named_widgets(node: dict) -> dict | None:
    named = node.get("widgets_values_named")
    if isinstance(named, dict):
        return named
    return None


def _wrap_widget_value(v):
    """列表型控件值（如 LoraManager 的 loras）在 API 格式里要包成 {"__value__": [...]}，
    否则 ComfyUI 会把它当成节点连线 [node_id, slot] 而报 Bad linked input。"""
    v = copy.deepcopy(v)
    if isinstance(v, list):
        return {"__value__": v}
    return v


def _widget_values(node: dict, schema: dict) -> dict:
    """从节点取控件值：优先 widgets_values_named；否则按 schema 顺序对 widgets_values。

    支持新版动态控件（COMFY_DYNAMICCOMBO_V3，如 TextGenerateV2 的 sampling_mode）：
    界面里是 `sampling_mode` + `sampling_mode.temperature` ...，API 格式同样用
    `sampling_mode` 加带前缀的 `sampling_mode.temperature` 等子输入（见 ComfyUI execution.py）。
    """
    specs = list(_schema_inputs(schema))
    out: dict = {}
    named = _named_widgets(node)
    if named is not None:
        for name, typ, cfg, _req in specs:
            if typ == "COMFY_DYNAMICCOMBO_V3":
                if name in named:
                    out[name] = _wrap_widget_value(named[name])
                    opt = _dynamic_option(cfg, named[name])
                    for sname, _st, _sc in _option_sub_inputs(opt):
                        key = f"{name}.{sname}"
                        if key in named:
                            out[key] = _wrap_widget_value(named[key])
                        elif sname in named:
                            out[key] = _wrap_widget_value(named[sname])
                continue
            if _is_dynamic(typ) or cfg.get("forceInput"):
                continue
            if name in named:
                # named 里都是界面控件值（含 AUTOCOMPLETE_TEXT_LORAS / LORAS 这类自定义控件类型）
                out[name] = _wrap_widget_value(named[name])
        return out
    vals = node.get("widgets_values")
    if isinstance(vals, dict):
        for name, typ, cfg, _req in specs:
            if typ == "COMFY_DYNAMICCOMBO_V3":
                if name in vals:
                    out[name] = _wrap_widget_value(vals[name])
                    opt = _dynamic_option(cfg, vals[name])
                    for sname, _st, _sc in _option_sub_inputs(opt):
                        if sname in vals:
                            out[f"{name}.{sname}"] = _wrap_widget_value(vals[sname])
                continue
            if _is_widget(typ, cfg) and name in vals:
                out[name] = _wrap_widget_value(vals[name])
        return out
    if not isinstance(vals, list):
        return out
    idx = 0
    for name, typ, cfg, _req in specs:
        if typ == "COMFY_DYNAMICCOMBO_V3":
            if idx >= len(vals):
                break
            sel = vals[idx]
            idx += 1
            out[name] = _wrap_widget_value(sel)
            opt = _dynamic_option(cfg, sel)
            for sname, _st, _sc in _option_sub_inputs(opt):
                if idx >= len(vals):
                    break
                out[f"{name}.{sname}"] = _wrap_widget_value(vals[idx])
                idx += 1
            continue
        if not _is_widget(typ, cfg):
            continue
        if idx >= len(vals):
            break
        out[name] = _wrap_widget_value(vals[idx])
        idx += 1
        if cfg.get("control_after_generate") and idx < len(vals):
            if isinstance(vals[idx], str) and vals[idx] in ("fixed", "increment", "decrement", "randomize"):
                idx += 1
    return out


_SG_WIDGET_TYPES = {"STRING", "INT", "FLOAT", "BOOLEAN", "COMBO", "COMFY_DYNAMICCOMBO_V3"}


def _sg_node_mode(n: dict) -> int:
    try:
        return int(n.get("mode", 0) or 0)
    except (TypeError, ValueError):
        return 0


class _SubgraphExpander:
    """把 ComfyUI 界面工作流里的子图（subgraph）实例展开成平铺节点。

    新版 ComfyUI 官方模板普遍用一个子图节点把整条流程打包（如 Krea-2、Z-Image、MOSS-Image）。
    /prompt 的 API 格式不认识子图节点，所以先展开：内层节点 id 加实例前缀、内层连线接到外层来源、
    实例上暴露的控件值覆盖到内层对应输入，最后不再保留 definitions.subgraphs。
    """

    def __init__(self, ui: dict):
        self.ui = ui if isinstance(ui, dict) else {}
        defs = (self.ui.get("definitions") or {}).get("subgraphs") or []
        self.sg_defs = {str(s.get("id")): s for s in defs if isinstance(s, dict) and s.get("id")}
        self.flat_nodes: dict[str, dict] = {}
        self.edges: list[dict] = []
        self.overrides: dict[str, dict] = {}

    def _instance_sources(self, inst: dict, sg: dict, resolve_lk) -> dict:
        """子图实例每个输入槽的来源：('link', 平铺节点, 槽) / ('value', 字面量) / None。"""
        sg_inputs = [x for x in (sg.get("inputs") or []) if isinstance(x, dict)]
        by_name = {}
        for ii in inst.get("inputs") or []:
            if isinstance(ii, dict) and ii.get("name") is not None and ii["name"] not in by_name:
                by_name[ii["name"]] = ii
        named = inst.get("widgets_values_named") if isinstance(inst.get("widgets_values_named"), dict) else {}
        wv = inst.get("widgets_values") if isinstance(inst.get("widgets_values"), list) else []
        sources = {}
        widget_idx = 0
        for idx, si in enumerate(sg_inputs):
            name = si.get("name")
            typ = si.get("type")
            ii = by_name.get(name)
            src = resolve_lk(ii["link"]) if (ii is not None and ii.get("link") is not None) else None
            promoted = isinstance(typ, list) or typ in _SG_WIDGET_TYPES
            if ii is not None and not ii.get("widget"):
                promoted = False          # 只作连线的输入（如 shape 7 的可选 STRING 接口）不进控件值
            if promoted:
                have, val = False, None
                if name in named:
                    val, have = named[name], True
                elif widget_idx < len(wv):
                    val, have = wv[widget_idx], True
                widget_idx += 1
                if src is None and have:
                    src = ("value", copy.deepcopy(val))
            sources[idx] = src
        return sources

    def _bypass_map(self, inst: dict, sg: dict, resolve_lk) -> dict:
        """旁路（mode 4）的子图实例：同类型输入直接传给输出。"""
        sources = self._instance_sources(inst, sg, resolve_lk)
        sg_inputs = [x for x in (sg.get("inputs") or []) if isinstance(x, dict)]
        sg_outputs = [x for x in (sg.get("outputs") or []) if isinstance(x, dict)]
        by_type = {}
        for idx, si in enumerate(sg_inputs):
            src = sources.get(idx)
            if src and src[0] == "link":
                by_type.setdefault(str(si.get("type") or ""), src)
        out = {}
        for k, so in enumerate(sg_outputs):
            src = by_type.get(str(so.get("type") or ""))
            if src:
                out[k] = src
        return out

    def expand_graph(self, nodes_list, links_raw, prefix: str, outer_inputs) -> dict:
        nodes = {}
        for n in nodes_list or []:
            if isinstance(n, dict) and n.get("id") is not None:
                nodes[str(n.get("id"))] = n
        links = _links_map(links_raw)
        local_outputs: dict[str, dict] = {}
        resolving: set[str] = set()
        output_map: dict[int, tuple] = {}

        def resolve_lk(link_id, seen=None):
            seen = seen or set()
            if link_id in seen:
                return None
            seen.add(link_id)
            lk = links.get(link_id)
            if not lk:
                return None
            oid = str(lk.get("origin_id"))
            oslot = int(lk.get("origin_slot") or 0)
            if oid == "-10":
                return (outer_inputs or {}).get(oslot) if outer_inputs is not None else None
            if oid == "-20":
                return None
            return ports_of(oid).get(oslot)

        def ports_of(local_id):
            local_id = str(local_id)
            if local_id in local_outputs:
                return local_outputs[local_id]
            if local_id in ("-10", "-20") or local_id in resolving:
                return {}
            resolving.add(local_id)
            n = nodes.get(local_id)
            if n is None:
                local_outputs[local_id] = {}
                resolving.discard(local_id)
                return {}
            typ = str(n.get("type") or "")
            mode = _sg_node_mode(n)
            if typ in self.sg_defs:
                sg = self.sg_defs[typ]
                fid = prefix + local_id
                if mode == 2:
                    out = {}
                elif mode == 4:
                    out = self._bypass_map(n, sg, resolve_lk)
                else:
                    sources = self._instance_sources(n, sg, resolve_lk)
                    out = self.expand_graph(sg.get("nodes") or [], sg.get("links") or [],
                                            fid + "_", sources)
                local_outputs[local_id] = out
            else:
                fid = prefix + local_id
                copy_n = copy.deepcopy(n)
                copy_n["id"] = fid
                self.flat_nodes[fid] = copy_n
                out = {slot: ("link", fid, slot) for slot in range(len(n.get("outputs") or []))}
                local_outputs[local_id] = out
            resolving.discard(local_id)
            return local_outputs[local_id]

        for local_id in list(nodes):
            ports_of(local_id)

        for lid, lk in links.items():
            oid = str(lk.get("origin_id"))
            oslot = int(lk.get("origin_slot") or 0)
            tid = str(lk.get("target_id"))
            tslot = int(lk.get("target_slot") or 0)
            if tid == "-20":
                src = resolve_lk(lid)
                if src is not None and src[0] == "link":
                    output_map[tslot] = src
                continue
            target = nodes.get(tid)
            if target is None:
                continue
            ttype = str(target.get("type") or "")
            if ttype in self.sg_defs:
                continue                              # 子图实例的输入由实例展开按名字取来源
            if oid == "-10":
                src = (outer_inputs or {}).get(oslot)
            else:
                src = resolve_lk(lid)
            if src is None:
                continue
            tfid = prefix + tid
            if tfid not in self.flat_nodes:
                continue
            if src[0] == "link":
                self.edges.append({"origin": src[1], "origin_slot": int(src[2]),
                                   "target": tfid, "target_slot": tslot,
                                   "type": lk.get("type", "")})
            elif src[0] == "value":
                tins = target.get("inputs") or []
                if 0 <= tslot < len(tins) and isinstance(tins[tslot], dict):
                    name = tins[tslot].get("name")
                    if name:
                        self.overrides.setdefault(tfid, {})[name] = copy.deepcopy(src[1])
        return output_map

    def run(self):
        if not self.sg_defs:
            return self.ui.get("nodes"), self.ui.get("links"), {}
        self.expand_graph(self.ui.get("nodes") or [], self.ui.get("links") or [], "", None)
        for node in self.flat_nodes.values():
            for inp in node.get("inputs") or []:
                if isinstance(inp, dict):
                    inp["link"] = None
            for out in node.get("outputs") or []:
                if isinstance(out, dict):
                    out["links"] = []
        links_out = []
        lid = 0
        for e in self.edges:
            tn = self.flat_nodes.get(e["target"])
            on = self.flat_nodes.get(e["origin"])
            if tn is None or on is None:
                continue
            tins = tn.get("inputs") or []
            oouts = on.get("outputs") or []
            ts, os_ = int(e["target_slot"]), int(e["origin_slot"])
            if not (0 <= ts < len(tins)) or not (0 <= os_ < len(oouts)):
                continue
            if not isinstance(tins[ts], dict) or not isinstance(oouts[os_], dict):
                continue
            lid += 1
            tins[ts]["link"] = lid
            ol = oouts[os_].get("links")
            if not isinstance(ol, list):
                ol = []
                oouts[os_]["links"] = ol
            ol.append(lid)
            links_out.append([lid, e["origin"], os_, e["target"], ts, e.get("type") or ""])
        return list(self.flat_nodes.values()), links_out, self.overrides


def ui_to_api(ui: dict, get_info) -> dict:
    """ui: 含 nodes/links 的界面工作流 dict；get_info(class_type) -> object_info 节点 schema dict。"""
    if not isinstance(ui, dict) or not isinstance(ui.get("nodes"), list):
        raise WorkflowConvertError("不是 ComfyUI 界面工作流（缺少 nodes）")
    expander = _SubgraphExpander(ui)
    nodes_raw, links_raw, overrides = expander.run()
    nodes = {str(n.get("id")): n for n in nodes_raw or [] if isinstance(n, dict) and n.get("id") is not None}
    links = _links_map(links_raw)
    sub_ids: set[str] = set()

    def node_mode(n: dict) -> int:
        try:
            return int(n.get("mode", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def resolve_link(link_id, seen=None):
        """返回 ('link', origin_id, origin_slot) / ('value', 字面量) / None（断了）。"""
        seen = seen or set()
        if link_id in seen:
            return None
        seen.add(link_id)
        lk = links.get(link_id)
        if not lk:
            return None
        oid = str(lk["origin_id"])
        origin = nodes.get(oid)
        if not origin:
            return None
        typ = str(origin.get("type") or "")
        mode = node_mode(origin)
        if mode == 2:                                  # 静音：输出断开
            return None
        if typ in _SKIP_TYPES:
            if typ == "Reroute" or typ.startswith("Reroute"):
                for inp in origin.get("inputs") or []:
                    if isinstance(inp, dict) and inp.get("link") is not None:
                        return resolve_link(inp["link"], seen)
                return None
            if typ == "PrimitiveNode":
                vals = origin.get("widgets_values")
                if isinstance(vals, list) and vals:
                    return ("value", copy.deepcopy(vals[0]))
                named = origin.get("widgets_values_named")
                if isinstance(named, dict) and named:
                    return ("value", copy.deepcopy(next(iter(named.values()))))
                return None
            return None
        if mode == 4:                                  # 旁路：把同名/同类型输入直接传给输出
            out_slot = int(lk.get("origin_slot") or 0)
            outs = origin.get("outputs") or []
            out_type = None
            if 0 <= out_slot < len(outs) and isinstance(outs[out_slot], dict):
                out_type = outs[out_slot].get("type")
            cands = [i for i in (origin.get("inputs") or []) if isinstance(i, dict) and i.get("link") is not None]
            if out_type:
                by_type = [i for i in cands if i.get("type") == out_type]
                if by_type:
                    cands = by_type
            if cands:
                return resolve_link(cands[0]["link"], seen)
            return None
        return ("link", oid, int(lk.get("origin_slot") or 0))

    def is_ae(n: dict) -> bool:
        """cg-use-everywhere 的广播节点（前端虚拟节点，提交前要把连线展开到同类型未连接输入上）。"""
        typ = str(n.get("type") or "")
        props = n.get("properties") or {}
        return typ in _AE_TYPES or props.get("cnr_id") == "cg-use-everywhere"

    # Anything Everywhere：收集它广播出去的值（按类型）
    broadcasts: list[tuple[str, object]] = []
    for nid, n in nodes.items():
        if not is_ae(n) or node_mode(n) != 0:
            continue
        for inp in n.get("inputs") or []:
            if not isinstance(inp, dict) or inp.get("link") is None:
                continue
            typ = inp.get("type") or ""
            got = resolve_link(inp["link"])
            if got is None:
                continue
            if typ in ("", "*"):
                lk = links.get(inp["link"]) or {}
                origin = nodes.get(str(lk.get("origin_id")))
                outs = (origin or {}).get("outputs") or []
                slot = int(lk.get("origin_slot") or 0)
                if 0 <= slot < len(outs) and isinstance(outs[slot], dict):
                    typ = str(outs[slot].get("type") or "")
            if not typ or typ == "*":
                continue
            val = got[1] if got[0] == "value" else [str(got[1]), int(got[2])]
            broadcasts.append((typ, val))

    api: dict = {}
    schemas: dict = {}
    for nid, n in nodes.items():
        typ = str(n.get("type") or "")
        mode = node_mode(n)
        if typ in _SKIP_TYPES or is_ae(n):
            continue
        if mode != 0:                                  # 只提交激活节点（旁路/静音的节点及其连线已按上面处理）
            continue
        if not typ:
            continue
        if typ in sub_ids:
            continue
        schema = get_info(typ)
        if not isinstance(schema, dict) or not schema:
            raise WorkflowConvertError(f"节点「{typ}」在 ComfyUI 里查不到（缺自定义节点，或版本不兼容）")
        schemas[nid] = schema
        specs = list(_schema_inputs(schema))
        allowed = {name for name, _t, _c, _r in specs}
        autogrow = {name for name, t, _c, _r in specs if t == "COMFY_AUTOGROW_V3"}
        # 像 rgthree 的 Any Switch 这类动态输入节点，/object_info 里不列具体输入名，界面上的输入原样传
        flexible = not (schema.get("input") or {}).get("required") and not (schema.get("input") or {}).get("optional")
        inputs = _widget_values(n, schema)
        for inp in n.get("inputs") or []:
            if not isinstance(inp, dict):
                continue
            name = inp.get("name")
            if not name:
                continue
            if name not in allowed:
                base = name.split(".", 1)[0] if "." in name else ""
                if base and base in autogrow:
                    pass                               # 动态增长的子输入（images.image1 等）原样传
                elif flexible:
                    pass
                else:
                    continue
            link = inp.get("link")
            if link is None:
                continue
            got = resolve_link(link)
            if got is None:
                inputs.pop(name, None)
            elif got[0] == "value":
                inputs[name] = got[1]
            else:
                inputs[name] = [str(got[1]), int(got[2])]
        for oname, oval in (overrides.get(nid) or {}).items():
            base = oname.split(".", 1)[0] if "." in str(oname) else ""
            if oname in allowed or flexible or (base and base in autogrow):
                inputs[oname] = _wrap_widget_value(oval) if isinstance(oval, list) else copy.deepcopy(oval)
        node_out = {"class_type": typ, "inputs": inputs}
        title = n.get("title")
        if title:
            node_out["_meta"] = {"title": str(title)[:120]}
        api[nid] = node_out

    # 把 Anything Everywhere 的广播补到同类型、未连接的输入上。
    # 只补“界面节点上真实存在的输入槽位”：像 FantasticLoraLoaderMulti 的 model_2..model_5
    # 这类只在 /object_info 里存在、界面不显示的隐藏输入不能接广播，否则可能自己连回上游成环。
    injected: set[tuple[str, str]] = set()
    if broadcasts:
        for nid, node_out in api.items():
            n = nodes.get(nid) or {}
            inputs = node_out["inputs"]
            schema = schemas.get(nid) or {}
            allowed = _all_input_names(schema)
            inp_def = schema.get("input") or {}
            flexible = not inp_def.get("required") and not inp_def.get("optional")
            for inp in n.get("inputs") or []:
                if not isinstance(inp, dict):
                    continue
                name = inp.get("name")
                if not name or name in inputs:
                    continue
                if inp.get("link") is not None or inp.get("widget"):
                    continue                    # 已连接或控件输入不接广播
                if name not in allowed and not flexible:
                    continue
                typ = str(inp.get("type") or "")
                if not typ or typ in ("*", "COMBO") or _is_dynamic(typ):
                    continue
                for btype, bval in broadcasts:
                    if btype == typ:
                        inputs[name] = copy.deepcopy(bval)
                        injected.add((nid, name))
                        break
        # 广播注入如果成环，就把成环的注入边丢掉（ComfyUI 会报 Dependency cycle）
        while injected:
            cyc = _find_cycle(api)
            if not cyc:
                break
            removed = False
            for i in range(len(cyc) - 1):
                a, b = cyc[i], cyc[i + 1]
                for name, v in list(api[a]["inputs"].items()):
                    if (a, name) in injected and isinstance(v, (list, tuple)) and len(v) == 2                             and str(v[0]) == b:
                        api[a]["inputs"].pop(name, None)
                        injected.discard((a, name))
                        removed = True
            if not removed:
                break

    if not api:
        raise WorkflowConvertError("工作流里没有可执行的节点（可能全被静音或旁路了）")
    return api


def _find_cycle(api: dict) -> list[str] | None:
    """返回 API 工作流里第一条依赖环（首尾相同的节点 id 列表）；没有环返回 None。"""
    state: dict[str, int] = {}

    def visit(nid: str, path: list[str]):
        state[nid] = 1
        path.append(nid)
        inputs = (api.get(nid) or {}).get("inputs") or {}
        for v in inputs.values():
            if isinstance(v, (list, tuple)) and len(v) == 2 and str(v[0]) in api:
                m = str(v[0])
                if state.get(m) == 1:
                    if m in path:
                        return path[path.index(m):] + [m]
                    return [nid, m]
                if state.get(m, 0) == 0:
                    got = visit(m, path)
                    if got:
                        return got
        path.pop()
        state[nid] = 2
        return None

    for nid in api:
        if state.get(nid, 0) == 0:
            got = visit(nid, [])
            if got:
                return got
    return None
