"""Strata：既是对话模型（OpenAI 兼容 /v1），也是显存的持有者。

小艾对它的诉求：
1. chat_stream()  —— 流式对话 + 工具调用（tool calls）
2. release()/restore() —— 出图前把显存让给 ComfyUI，出完图再拿回来
3. switch_model() —— Strata 没起、或换模型时，由小艾代管启动/重启 Strata 引擎

Strata 提供的控制端点（见 serve/server.py）：
    POST /v1/gpu/sleep | /v1/gpu/wake   显存休眠/唤醒（保留会话，需要用户在启动器里开启该功能）
    POST /v1/unload   | /v1/load        卸载/加载模型（真放显存，上下文由本程序自己保管）
这些端点要求 Content-Type: application/json，且 Origin 不能是外部站点——不带 Origin 即可。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

# 小艾跑在 pythonw（无控制台）下。不加 NO_WINDOW 的话，每次调用控制台程序
# （nvidia-smi / taskkill）Windows 都会新开一个黑窗口；而 vram_mib() 是界面每 8 秒
# 轮询一次的 —— 屏幕上就是每 8 秒闪一下。
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import threading
import time

from . import webutil as w
from . import winproc as wp


class ToolSupportError(RuntimeError):
    """模型/服务端不吃 tools，需要退回"独立意图分类 + 正则"的路由方式。"""


class Strata:
    def __init__(self, st):
        self.st = st
        self.base = ""
        self.control = ""
        self.key = ""
        self._model = "auto"
        self.native_tools = True
        self._switching = None       # 模型切换（进程重启）进行中，同一时间只允许一次
        self._strata_root = None
        self._strata_proc = None     # 小艾代管拉起的 Strata 进程（用户自己启动时为空）
        self._catalog_cache = None
        self.reconfigure()

    def reconfigure(self):
        """从 settings 重新读取地址与安装目录（设置面板保存后调用，不需要重启小艾）。"""
        st = self.st
        self.base = str(st.get("llm.base", "http://127.0.0.1:18080/v1")).rstrip("/")
        self.control = str(st.get("strata_control.base", self.base.rsplit("/v1", 1)[0])).rstrip("/")
        self.key = st.get("llm.api_key", "") or ""
        self._model = st.get("llm.model", "auto")
        self.native_tools = bool(st.get("agent.use_native_tools", True))
        root = str(st.get("strata_control.root", "") or "").strip()
        self._strata_root = Path(root) if root else None
        self._catalog_cache = None

    # ---------- 基础 ----------
    @property
    def strata_root(self) -> Path | None:
        """Strata 包根目录（settings.json 的 strata_control.root）。"""
        if self._strata_root and self._strata_root.is_dir():
            return self._strata_root
        return None

    def headers(self, extra=None):
        h = dict(extra or {})
        if self.key:
            h["Authorization"] = f"Bearer {self.key}"
        return h

    def alive(self) -> bool:
        try:
            info = w.get_json(f"{self.control}/health", self.headers(), timeout=6)
            return isinstance(info, dict) and (info.get("service") == "strata" or "max_context" in info or "model" in info)
        except w.HttpError:
            return False

    def models(self) -> list:
        try:
            return w.get_json(f"{self.base}/models", self.headers(), timeout=10).get("data", [])
        except w.HttpError:
            return []

    def current_model(self) -> str:
        if self._model and self._model != "auto":
            return self._model
        rows = self.models()
        return rows[0]["id"] if rows else "strata"

    def state(self) -> dict:
        """状态面板用：模型、加载状态、上下文、显存。"""
        rows = self.models()
        row = rows[0] if rows else {}
        limit = (row.get("limit") or {})
        status = (row.get("status") or {})
        return {
            "endpoint": self.base,
            "alive": bool(rows),
            "model": row.get("id") or "—",
            "loaded": status.get("value") == "loaded",
            "context": limit.get("context") or row.get("context_length"),
            "vision": "image" in ((row.get("architecture") or {}).get("input_modalities") or []),
            "tools": self.native_tools,
            "vram": vram_mib(),
        }

    # ---------- 模型列表与切换 ----------
    def selected_profile(self) -> str:
        """Strata 启动器当前选中的模型档案 id（用户自己双击启动时也是它）。"""
        try:
            return str(json.loads((self.strata_root / "selected-model.json").read_text(encoding="utf-8")).get("profile") or "")
        except (OSError, json.JSONDecodeError, AttributeError, TypeError):
            return ""

    def model_catalog(self) -> list:
        """本机 Strata 可选模型：启动器的模型档案（切换要用档案 id）+ 不在档案里的已载模型。"""
        root = self.strata_root
        profs: list = []
        if root is not None:
            try:
                sys.path.insert(0, str(root))
                from tools.model_profiles import available_profiles          # noqa: PLC0415
                profs = list(available_profiles(root))
                sys.path.remove(str(root))
            except Exception:                                                # noqa: BLE001
                # 小艾若跑在系统 python 下，Strata 的 tools 依赖（requests 等）不一定在；
                # 退回用 Strata 自带的 runtime python 跑一次 --list-models 再解析。
                profs = self._list_models_subprocess(root)
        titles = {str(p.get("title", "")).strip().lower() for p in profs}
        rows = {}
        for row in self.models():
            mid = str(row.get("id") or "")
            # 档案里已有同名模型的，不再重复列一条（/v1/models 只用来发现档案之外的模型）
            if mid and mid.strip().lower() not in titles:
                rows[mid] = {"id": mid, "title": mid, "state": "已加载" if (row.get("status") or {}).get("value") == "loaded" else "就绪",
                             "selected": False}
        sel = self.selected_profile()
        out = [{"id": p["id"], "title": p["title"], "state": p.get("state", ""), "selected": p["id"] == sel} for p in profs]
        out += list(rows.values())
        if not out and self._model and self._model != "auto":
            out.append({"id": self._model, "title": self._model, "state": "就绪", "selected": False})
        return out

    def model_state(self) -> dict:
        """当前加载的是哪个模型（/health 的 model 字段）。"""
        try:
            return w.get_json(f"{self.control}/health", self.headers(), timeout=5).get("model") or ""
        except w.HttpError:
            return ""

    def switch_model(self, target: str, wait_s: int = 240) -> dict:
        """把 Strata 换成 target 模型：没在跑就代管启动；在跑就换模型重启（写回启动器的选择并重启进程）。"""
        with self._switching_lock():
            root = self.strata_root
            if root is None:
                return {"ok": False, "error": "找不到 Strata 包根目录（launch.py 不在旁边），无法切换"}
            if not self.alive():
                target = (target or "").strip() or self.selected_profile()
                if not target:
                    rows = self.model_catalog()
                    target = rows[0]["id"] if rows else ""
                return self._start_strata(root, target, wait_s)
            current = self.model_state()
            if current and self._same_model(current, target):
                return {"ok": True, "restarted": False, "note": "当前已是这个模型，不用重启"}
            pid = self._server_pid()
            if pid:
                self._terminate(pid)
            selected = self._profile_for(root, target)
            self._set_selected(root, selected)
            return self._start_strata(root, selected, wait_s, note="换模型中，Strata 正在重新加载")

    def _same_model(self, current: str, target: str) -> bool:
        return current.strip().lower() in (target.strip().lower(), str(target).rsplit("/", 1)[-1].strip().lower())

    def _bundled_python(self, root: Path) -> str | None:
        """Strata 自带的 runtime python（它的 tools 依赖只在这个解释器里齐）。"""
        for name in ("python.exe",):
            p = root / "runtime" / name
            if p.is_file():
                return str(p)
        return None

    def _list_models_subprocess(self, root: Path) -> list:
        """`launch.py --list-models` 的输出解析成模型档案列表（带 60s 缓存）。"""
        now = time.time()
        cached = getattr(self, "_catalog_cache", None)
        if cached and now - cached[0] < 60:
            return cached[1]
        import re                                                             # noqa: PLC0415
        py = self._bundled_python(root)
        rows = []
        if py:
            try:
                out = subprocess.run([py, "-B", str(root / "launch.py"), "--list-models"],
                                     capture_output=True, text=True, timeout=40,
                                     creationflags=NO_WINDOW, encoding="utf-8", errors="replace").stdout
                for line in out.splitlines():
                    m = re.match(r"^(\S+): (.+) \[([^\]]+)\]\s*$", line.strip())
                    if m:
                        rows.append({"id": m.group(1), "title": m.group(2), "state": m.group(3)})
            except Exception:                                                  # noqa: BLE001
                pass
        self._catalog_cache = (now, rows)
        return rows

    def _profile_for(self, root: Path, target: str) -> str:
        """目标模型名 → Strata 档案 id。档案的 title 或 id 与目标一致（忽略大小写）即命中；
        找不到时把目标原样交给 Strata 的 profile_id() 校验。"""
        rows = {}
        try:
            sys.path.insert(0, str(root))
            from tools.model_profiles import profiles                          # noqa: PLC0415
            rows = profiles(root)
            sys.path.remove(str(root))
        except Exception:                                                      # noqa: BLE001
            for r in self._list_models_subprocess(root):
                rows[r["id"]] = {"title": r["title"]}
        low = target.strip().lower()
        for pid, info in rows.items():
            if str(info.get("title", "")).strip().lower() == low or pid.strip().lower() == low:
                return pid
        return target

    def _set_selected(self, root: Path, selected: str) -> None:
        """写回 Strata 启动器的选择，这样用户自己双击启动也是这个模型。"""
        try:
            (root / "selected-model.json").write_text(json.dumps({"profile": selected}, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def _server_pid(self) -> int | None:
        """找监听本端口（llm.base 的端口）的进程；Strata 是控制台程序，通常有控制台 PID。"""
        port = self.control.rsplit(":", 1)[-1]
        if not port.isdigit():
            return None
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                                 timeout=8, creationflags=NO_WINDOW).stdout
        except Exception:                                                      # noqa: BLE001
            return None
        pids = set()
        for line in out.splitlines():
            if f":{port} " in line and "LISTENING" in line:
                tail = line.rsplit(None, 1)[-1].strip()
                if tail.isdigit():
                    pids.add(int(tail))
        if not pids:
            return None
        try:
            tasklist = subprocess.run(["tasklist", "/FI", "PID eq {p}", "/FO", "CSV", "/NH"],
                                      capture_output=True, text=True, timeout=8,
                                      creationflags=NO_WINDOW, check=True).stdout
        except Exception:                                                      # noqa: BLE001
            tasklist = ""
        consoles = {int(line.split(",")[1]) for line in tasklist.splitlines() if line.count(",") >= 2}
        for pid in pids:
            if pid in consoles:
                return pid
        return max(pids)

    def _terminate(self, pid: int) -> None:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True,
                       timeout=20, creationflags=NO_WINDOW)
        time.sleep(1.0)

    def _start_strata(self, root: Path, selected: str, wait_s: int, note: str = "") -> dict:
        """启动 Strata（模型文件都已就绪，通常 30~60 秒）并等 /health 应答。"""
        selected = str(selected or "").strip() or self.selected_profile()
        if not selected:
            rows = self.model_catalog()
            selected = rows[0]["id"] if rows else ""
        if not selected:
            return {"ok": False, "error": "Strata 里没有可用的模型档案（profiles/*.json）"}
        python = self._bundled_python(root) or sys.executable
        if Path(python).name.lower().startswith(("pythonw",)):
            python = str(Path(python).with_name("python.exe"))
        args = [python, "-B", str(root / "launch.py"), "--profile", str(selected),
                "--no-download", "--yes", "--setup-timeout", "1800", "--port", self.control.rsplit(":", 1)[-1]]
        self._strata_proc = subprocess.Popen(args, cwd=str(root), stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        deadline = time.time() + wait_s
        while time.time() < deadline:
            if self.alive():
                return {"ok": True, "restarted": True, "note": note or "Strata 已启动",
                        "model": self.model_state()}
            time.sleep(2)
        return {"ok": False, "error": f"等 Strata 启动超时（{wait_s}s）：模型文件可能正在准备，看 Strata 控制台",
                "pid": getattr(self._strata_proc, "pid", None)}

    def _switching_lock(self):
        if self._switching is None:
            self._switching = threading.Lock()
        return self._switching

    # ---------- 进程管理（关闭小艾后台时用） ----------
    def stop(self, force: bool = True) -> dict:
        """停掉 Strata（连同它拉起的引擎子进程）；不在跑就返回没停。最后确认服务与显存释放。"""
        proc, self._strata_proc = self._strata_proc, None
        pids: list[int] = []
        if proc is not None and proc.poll() is None:
            pids.append(proc.pid)
        port_s = self.control.rsplit(":", 1)[-1]
        port = int(port_s) if port_s.isdigit() else None
        if port is not None and self.alive():
            for pid in wp.listening_pids(port):
                if pid not in pids:
                    pids.append(pid)
        killed, failed = [], []
        for pid in pids:
            r = wp.kill_pid_tree(pid)
            (killed if r.get("ok") else failed).append(r)
        if port is not None:
            deadline = time.time() + 6.0
            while wp.listening_pids(port) and time.time() < deadline:
                time.sleep(0.3)
        if self.alive():
            # 杀不掉（比如端口属于别的进程/权限不够）就至少把模型卸载，把显存让出来
            unload = self._control("/v1/unload", timeout=30)
        else:
            unload = {"ok": True}
        return {"ok": not self.alive(), "killed": killed, "failed": failed,
                "port": port, "port_closed": (not wp.listening_pids(port)) if port else None,
                "unloaded": bool(unload.get("ok")), "error": str(unload.get("error") or "")}

    # ---------- 显存编排 ----------
    def is_loaded(self) -> bool:
        return bool(self.state().get("loaded"))

    def gpu_sleep_status(self) -> dict:
        """Strata 的显存休眠状态（/v1/status 的 gpu_sleep 字段）；拿不到返回 {}。"""
        try:
            info = w.get_json(f"{self.control}/v1/status", self.headers(), timeout=6).get("gpu_sleep")
        except w.HttpError:
            return {}
        return info if isinstance(info, dict) else {}

    def release(self, wait_s: int = 3) -> dict:
        """把显存让出去，并且**确认它真的降下来了**。

        先试 GPU 休眠（/v1/gpu/sleep，保留会话、最快）。休眠是异步的，202 只代表“开始睡”，
        要看 /v1/status 的 gpu_sleep 状态：分片/PLE 模型把专家表和专家锁在 RAM 里，没足够
        RAM 存显存快照时引擎会直接退回来（error_code=ram），显存一点都不会降。
        休眠没生效（报错、超时或显存没降）就自动退回 /v1/unload（真卸载权重），
        恢复时按当时用的方式走 /v1/gpu/wake 或 /v1/load；绝不把“没让成”报成成功。
        """
        before = _used_mib()
        confirm_s = float(self.st.get("strata_control.confirm_s", 25))
        try:
            loaded = w.get_json(f"{self.control}/v1/status", self.headers(), timeout=6).get("loaded")
        except w.HttpError:
            loaded = None
        if loaded is False:
            return {"method": "none", "ok": True, "freed_mib": 0, "vram": vram_mib(),
                    "note": "对话模型当前没加载，本来就没占显存"}
        sleep_err = ""
        if self.st.get("strata_control.gpu_sleep", True):
            got = self._release_by_sleep(before, confirm_s)
            if got.get("ok"):
                return got
            sleep_err = str(got.get("error") or "GPU 休眠没生效")
        if not self.st.get("strata_control.sleep_fallback_unload", True):
            return {"method": "none", "ok": False, "freed_mib": _freed_mib(before), "vram": vram_mib(),
                    "error": sleep_err or "GPU 休眠没生效（已关闭卸载兜底）"}
        out = self._release_by_unload(before, confirm_s)
        if sleep_err:
            out["sleep_error"] = sleep_err
            if out.get("ok"):
                out["note"] = f"GPU 休眠没生效（{sleep_err}），已改用卸载兜底"
        return out

    def _release_by_sleep(self, before, confirm_s: float) -> dict:
        """POST /v1/gpu/sleep（异步 202）+ 轮询 /v1/status 的 gpu_sleep，睡着或明确失败才收手。"""
        err = ""
        accepted = False
        for _ in range(2):                       # 偶尔被尾流顶回来，重试一次
            r = self._control("/v1/gpu/sleep", timeout=30)
            if r.get("ok"):
                accepted = True
                break
            err = str(r.get("error") or "")[:200]
            time.sleep(1.0)
        if not accepted:
            return {"method": "gpu_sleep", "ok": False, "freed_mib": _freed_mib(before), "vram": vram_mib(),
                    "error": err or "GPU 休眠端点没应答"}
        deadline = time.time() + confirm_s
        while True:
            info = self.gpu_sleep_status()
            state, code = str(info.get("state") or ""), str(info.get("error_code") or "")
            freed = _freed_mib(before)
            if freed >= 3000 or (before is None and state == "asleep"):
                return {"method": "gpu_sleep", "ok": True, "freed_mib": freed, "vram": vram_mib(), "error": ""}
            if code:                             # 引擎明确报告休眠失败：返回原因，交给卸载兜底
                reason = _SLEEP_ERRORS.get(code, f"GPU 休眠失败（{code}）")
                return {"method": "gpu_sleep", "ok": False, "freed_mib": freed, "vram": vram_mib(),
                        "error": reason}
            if time.time() >= deadline:
                return {"method": "gpu_sleep", "ok": False, "freed_mib": freed, "vram": vram_mib(),
                        "error": f"GPU 休眠 {int(confirm_s)} 秒内没把显存降下来"}
            time.sleep(1.0)

    def _release_by_unload(self, before, confirm_s: float) -> dict:
        """真卸载 /v1/unload（同步）并确认显存下降；分片/PLE 模型休眠没戏时的兜底。"""
        err = ""
        for _ in range(2):
            r = self._control("/v1/unload", timeout=120)
            if r.get("ok"):
                err = ""
                break
            err = str(r.get("error") or "")[:200]
            time.sleep(1.0)
        if err:
            return {"method": "unload", "ok": False, "freed_mib": _freed_mib(before), "vram": vram_mib(),
                    "error": err}
        deadline = time.time() + confirm_s
        while True:
            freed = _freed_mib(before)
            if freed >= 3000 or before is None:
                return {"method": "unload", "ok": True, "freed_mib": freed, "vram": vram_mib(), "error": ""}
            if time.time() >= deadline:
                return {"method": "unload", "ok": False, "freed_mib": freed, "vram": vram_mib(),
                        "error": "卸载后显存还是没降下来（可能有别的程序占着，或显存读数不可用）"}
            time.sleep(1.0)

    def restore(self, background: bool = True) -> dict:
        """把显存拿回来：睡着就走 /v1/gpu/wake，被卸载过就走 /v1/load；默认后台触发。"""
        def go():
            info = self.gpu_sleep_status()
            state = str(info.get("state") or "")
            if state == "asleep" and self._control("/v1/gpu/wake", timeout=30).get("ok"):
                return {"method": "gpu_wake", "ok": True}
            r = self._control("/v1/load", timeout=300)
            return {"method": "load", "ok": bool(r.get("ok")), "error": r.get("error", "")}
        if background:
            threading.Thread(target=go, daemon=True).start()
            return {"method": "async_load", "vram": vram_mib()}
        out = go()
        time.sleep(float(self.st.get("strata_control.wait_after_wake_s", 2)))
        return {**out, "vram": vram_mib()}

    def _control(self, path: str, payload=None, timeout: float = 120):
        try:
            body = w.post_json(f"{self.control}{path}", payload or {}, self.headers(), timeout=timeout)
            return {"ok": True, "body": body}
        except w.HttpError as e:
            return {"ok": False, "error": str(e)[:200]}

    # ---------- 对话 ----------
    def chat_stream(self, messages, tools=None, temperature=None, max_tokens=None):
        """生成事件：{"type":"reasoning","v":str} / {"type":"text","v":str} / {"type":"tool_calls","v":[...]} / {"type":"done","v":usage}"""
        payload = {
            "model": self.current_model(),
            "messages": messages,
            "stream": True,
            "temperature": self.st.get("llm.temperature", 0.6) if temperature is None else temperature,
            "max_tokens": self.st.get("llm.max_tokens", 4096) if max_tokens is None else max_tokens,
        }
        if tools and self.native_tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        url = f"{self.base}/chat/completions"
        try:
            resp = w.open_stream(url, payload, self.headers(), timeout=self.st.get("llm.timeout_s", 600))
        except w.HttpError as e:
            if tools and self.native_tools and e.status in (400, 404, 422) and "tool" in str(e.body).lower():
                self.native_tools = False
                raise ToolSupportError(str(e.body)[:200]) from None
            raise
        with resp:
            yield from self._parse(resp)

    def _parse(self, resp):
        acc = {}                      # index -> {"id","name","args"}
        for obj in w.iter_sse_json(resp):
            choice = (obj.get("choices") or [{}])[0]
            delta = choice.get("delta") or {}
            # 思考过程：OpenAI 兼容生态里字段名不统一，reasoning_content（思考模型常用）、
            # reasoning（OpenRouter 等用）、reasoning_details（Gemini 系）都认。
            think = delta.get("reasoning_content") or delta.get("reasoning") or ""
            if isinstance(think, str) and think:
                yield {"type": "reasoning", "v": think}
            for det in delta.get("reasoning_details") or []:
                if isinstance(det, dict):
                    part = det.get("text") or det.get("thinking") or ""
                    if part:
                        yield {"type": "reasoning", "v": str(part)}
            text = delta.get("content")
            if isinstance(text, str) and text:
                yield {"type": "text", "v": text}
            for tc in delta.get("tool_calls") or []:
                slot = acc.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["args"] += fn["arguments"]
            if choice.get("finish_reason"):
                if acc:
                    calls = []
                    for idx in sorted(acc):
                        slot = acc[idx]
                        try:
                            args = json.loads(slot["args"] or "{}")
                        except json.JSONDecodeError:
                            args = {"_raw": slot["args"]}
                        calls.append({"id": slot["id"] or f"call_{idx}", "name": slot["name"], "arguments": args})
                    yield {"type": "tool_calls", "v": calls}
                yield {"type": "done", "v": obj.get("usage") or {}}


_SLEEP_ERRORS = {
    "ram": "RAM 不够保存显存快照（分片/PLE 模型把大量专家锁在内存里）",
    "vram": "显存不够让出/恢复",
    "busy": "还有请求在跑，休眠被顶回来",
}


def _used_mib():
    """当前已用显存（MiB），读不到返回 None。注意 vram_mib() 的键叫 used/free/total。"""
    v = vram_mib()
    return int(v["used"]) if v.get("available") else None


def _freed_mib(before) -> int:
    """相对 before 降下来的显存（MiB），读不到就 0。"""
    now = _used_mib()
    return 0 if (before is None or now is None) else max(0, before - now)


def vram_mib() -> dict:
    """nvidia-smi 读显存（读不到就返回 unavailable，不影响主流程）。"""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {"available": False}
    try:
        out = subprocess.run(
            [exe, "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=8, creationflags=NO_WINDOW,
        ).stdout.strip().splitlines()[0]
        used, total = [int(x.strip()) for x in out.split(",")[:2]]
        return {"available": True, "used": used, "total": total, "free": total - used}
    except Exception as e:                                    # noqa: BLE001
        return {"available": False, "error": str(e)[:120]}
