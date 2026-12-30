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
import os
import re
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

from . import discover
from . import webutil as w
from . import winproc as wp


class ToolSupportError(RuntimeError):
    """模型/服务端不吃 tools，需要退回"独立意图分类 + 正则"的路由方式。"""


_NEED_STATE = re.compile(r"needed|missing|未下载|缺少|缺失", re.I)


def _state_unavailable(state) -> bool:
    """启动器给模型档案标的“文件还没备齐 / 不可用”状态（如 'model files needed'）。"""
    return bool(_NEED_STATE.search(str(state or "")))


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
        meta = (row.get("meta") or {})
        status = (row.get("status") or {})
        ctx = (limit.get("context") or row.get("context_length") or row.get("max_model_len")
               or (meta.get("n_ctx") if isinstance(meta, dict) else None))
        return {
            "endpoint": self.base,
            "alive": bool(rows),
            "model": row.get("id") or "—",
            "loaded": status.get("value") == "loaded",
            "context": ctx,
            "vision": "image" in ((row.get("architecture") or {}).get("input_modalities") or []),
            "tools": self.native_tools,
            "vram": vram_mib(),
        }

    # ---------- 模型列表与切换 ----------
    def selected_profile(self) -> str:
        """Strata 启动器当前选中的模型（用户自己双击启动时也是它）。"""
        root = self.strata_root
        if root is None:
            return ""
        if discover.is_portable_strata(root):
            return str(discover.portable_state(root).get("model") or "")
        try:
            return str(json.loads((root / "selected-model.json").read_text(encoding="utf-8")).get("profile") or "")
        except (OSError, json.JSONDecodeError, AttributeError, TypeError):
            return ""

    def model_catalog(self) -> list:
        """本机 Strata 可选模型：启动器的模型档案（切换要用档案 id）+ 不在档案里的已载模型。"""
        root = self.strata_root
        profs: list = []
        if root is not None and discover.is_portable_strata(root):
            profs = [{"id": m["id"], "title": m.get("title") or m["id"], "state": m.get("state", "就绪")}
                     for m in discover.portable_model_configs(root)]
        elif root is not None:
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
        out = [{"id": p["id"], "title": p["title"], "state": p.get("state", ""), "selected": p["id"] == sel,
                "usable": not _state_unavailable(p.get("state", ""))} for p in profs]
        out += list(rows.values())
        if not out and self._model and self._model != "auto":
            out.append({"id": self._model, "title": self._model, "state": "就绪", "selected": False, "usable": True})
        return out

    def _default_catalog_target(self) -> str:
        """没指定模型时挑一个能直接加载的：优先已选中且可用的，其次第一个文件齐的，最后才退回第一项。"""
        rows = self.model_catalog()
        if not rows:
            return ""
        sel = self.selected_profile()
        for r in rows:
            if r.get("selected") and r.get("usable", True):
                return str(r["id"])
        for r in rows:
            if r.get("usable", True):
                return str(r["id"])
        return str(rows[0]["id"])

    def _catalog_row(self, target: str) -> dict | None:
        """按 id / title 在模型目录里找目标项，用于判断它的文件备没备齐。"""
        low = str(target or "").strip().lower()
        if not low:
            return None
        for r in self.model_catalog():
            names = {str(r.get("id") or "").lower(), str(r.get("title") or "").lower()}
            if low in names:
                return r
        return None

    def model_state(self) -> dict:
        """当前加载的是哪个模型（/health 的 model 字段）。"""
        try:
            return w.get_json(f"{self.control}/health", self.headers(), timeout=5).get("model") or ""
        except w.HttpError:
            return ""

    def switch_model(self, target: str, wait_s: int = 240) -> dict:
        """把 Strata 换成 target 模型：没在跑就代管启动；在跑就换模型重启（写回启动器的选择并重启进程）。

        同一时间只允许一次启动/切换：正在启动或切换时再点，立刻给提示而不是排队干等。
        """
        lock = self._switching_lock()
        if not lock.acquire(timeout=5):
            return {"ok": False, "error": "Strata 正在启动或切换模型，请稍等几秒再试"}
        try:
            return self._switch_model_locked(target, wait_s)
        finally:
            lock.release()

    def _switch_model_locked(self, target: str, wait_s: int = 240) -> dict:
        root = self.strata_root
        if root is None:
            return {"ok": False, "error": "找不到 Strata 包根目录（launch.py / portable.py 不在旁边），无法切换"}
        portable = discover.is_portable_strata(root)
        target = str(target or "").strip()
        if not target:
            target = self.selected_profile() or self._default_catalog_target()
        if not target:
            return {"ok": False, "error": "Strata 里没有可用的模型档案（profiles/*.json）"}
        row = self._catalog_row(target)
        if row is not None and not row.get("usable", True):
            return {"ok": False, "error": f"模型「{row.get('title') or target}」的文件还没备齐（{row.get('state') or '不可用'}），"
                                          "请先在 Strata 里把它的模型文件下载/导入完整再切换"}
        if not self.alive():
            return self._start_strata(root, target, wait_s)
        current = self.model_state()
        if current and self._same_model(current, target):
            return {"ok": True, "restarted": False, "note": "当前已是这个模型，不用重启"}
        selected = self._profile_for(root, target)
        if portable and not selected:
            return {"ok": False, "error": f"Strata-T8 里没有找到这个模型的运行配置：{target or '（空）'}"}
        pid = self._server_pid()
        if pid:
            self._terminate(pid)
        self._set_selected(root, selected)
        return self._start_strata(root, selected, wait_s, note="换模型中，Strata 正在重新加载")

    def _same_model(self, current: str, target: str) -> bool:
        return current.strip().lower() in (target.strip().lower(), str(target).rsplit("/", 1)[-1].strip().lower())

    def _bundled_python(self, root: Path) -> str | None:
        """Strata 自带的 runtime python（它的 tools 依赖只在这个解释器里齐）。"""
        for rel in (("runtime", "python", "python.exe"), ("runtime", "python.exe")):
            p = root.joinpath(*rel)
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
        """目标模型名 → 启动器里的选择（经典版是档案 id，Strata-T8 是 strata-*.json 文件名）。
        经典版找不到时把目标原样交给 Strata 的 profile_id() 校验；T8 找不到返回空。"""
        if discover.is_portable_strata(root):
            low = target.strip().lower()
            for m in discover.portable_model_configs(root):
                names = {str(m["id"]).lower(), Path(m["file"]).stem.lower(), str(m["file"]).lower()}
                if low in names:
                    return str(m["file"])
            return ""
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
        """写回启动器的选择，这样用户自己双击启动也是这个模型。"""
        if discover.is_portable_strata(root):
            state_path = root / "portable-settings.json"
            try:
                data = json.loads(state_path.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict):
                    data = {}
                data["portable_config"] = Path(selected).name
                state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except (OSError, ValueError):
                pass
            return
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
        if discover.is_portable_strata(root):
            return self._start_portable(root, selected, wait_s, note)
        selected = str(selected or "").strip() or self.selected_profile() or self._default_catalog_target()
        if not selected:
            return {"ok": False, "error": "Strata 里没有可用的模型档案（profiles/*.json）"}
        python = self._bundled_python(root) or sys.executable
        if Path(python).name.lower().startswith(("pythonw",)):
            python = str(Path(python).with_name("python.exe"))
        args = [python, "-B", str(root / "launch.py"), "--profile", str(selected),
                "--no-download", "--yes", "--setup-timeout", "1800", "--port", self.control.rsplit(":", 1)[-1]]
        # 启动输出写到 logs/xiaoai-strata.log：起不来时能看原因（以前丢进 DEVNULL 什么都看不到）
        logs_dir = getattr(self.st, "logs", None) or (root / "logs")
        log_path = Path(logs_dir) / "xiaoai-strata.log"
        log_file = None
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_file = open(log_path, "ab")                 # noqa: SIM115
        except OSError:
            log_path = None
        try:
            self._strata_proc = subprocess.Popen(args, cwd=str(root), stdin=subprocess.DEVNULL,
                                                 stdout=log_file or subprocess.DEVNULL,
                                                 stderr=log_file or subprocess.DEVNULL,
                                                 creationflags=NO_WINDOW)
        except OSError as e:
            return {"ok": False, "error": f"启动 Strata 失败：{e}"}
        finally:
            if log_file is not None:
                try:
                    log_file.close()
                except OSError:
                    pass
        deadline = time.time() + wait_s
        while time.time() < deadline:
            if self.alive():
                return {"ok": True, "restarted": True, "note": note or "Strata 已启动",
                        "model": self.model_state()}
            rc = self._strata_proc.poll()
            if rc is not None:
                tail = f"，看日志 {log_path}" if log_path else ""
                why = _log_tail(log_path)
                return {"ok": False,
                        "error": f"Strata 启动失败（退出码 {rc}）{('：' + why) if why else ''}{tail}"}
            time.sleep(2)
        return {"ok": False,
                "error": f"等 Strata 启动超时（{wait_s}s）：模型可能还在加载{('，看日志 ' + str(log_path)) if log_path else ''}",
                "pid": getattr(self._strata_proc, "pid", None)}

    def _portable_server_entry(self, root: Path, cfg_path: Path) -> Path | None:
        """Strata-T8 的服务入口：普通版 serve/server.py，新版 shape 运行时用 portable_modern_server.py。"""
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            cfg = {}
        rel = (("tools", "portable_modern_server.py")
               if isinstance(cfg, dict) and cfg.get("t8_runtime") else ("serve", "server.py"))
        entry = root.joinpath(*rel)
        return entry if entry.is_file() else None

    def _start_portable(self, root: Path, selected: str, wait_s: int, note: str = "") -> dict:
        """启动 Strata-T8 便携版的服务进程（等价于它自己 portable.py start 最后拉起的那条命令），不带控制台窗口。"""
        cfg = self._profile_for(root, selected)
        cur = str(discover.portable_state(root).get("config") or "")
        if not cfg:
            cfg = cur
        if not cfg:
            cfgs = discover.portable_model_configs(root)
            cfg = str(cfgs[0]["file"]) if cfgs else ""
        if not cfg:
            return {"ok": False, "error": "Strata-T8 里没有可用的模型配置（strata-*.json）"}
        if cfg != cur:
            self._set_selected(root, cfg)
        port_s = self.control.rsplit(":", 1)[-1]
        port = int(port_s) if port_s.isdigit() else None
        cfg_port = discover.portable_state(root).get("port")
        if port and isinstance(cfg_port, int) and cfg_port != port:
            # 手动从 START-HERE.bat 启动的 T8 用配置端口；别在另一个端口再拉一份（会重复吃显存）
            try:
                info = w.get_json(f"http://127.0.0.1:{cfg_port}/health", self.headers(), timeout=2)
                if isinstance(info, dict) and info.get("service") == "strata":
                    return {"ok": False, "error": f"Strata-T8 已在 {cfg_port} 端口运行；请把小艾里的 Strata 服务地址改成 "
                                                   f"http://127.0.0.1:{cfg_port} 并保存，避免重复加载模型"}
            except w.HttpError:
                pass
        python = self._bundled_python(root) or sys.executable
        env = os.environ.copy()
        for key in ("PYTHONHOME", "PYTHONPATH"):
            env.pop(key, None)
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        cfg_path = root / cfg
        entry = self._portable_server_entry(root, cfg_path)
        if entry is not None:
            # 直接起 T8 的服务进程（与 portable.py start 最终执行的是同一条命令）。
            # 不走 portable.py start：它在驱动/硬件指纹变化时会静默重跑 setup，可能改动用户的
            # strata-*.json（例如把已开的视觉关掉）；小艾只负责启动，不改 Strata 的配置。
            args = [python, "-X", "utf8", "-u", str(entry), "--engine", "strata", "--config", str(cfg_path),
                    "--port", str(port if port is not None else (cfg_port or 8080))]
        else:
            args = [python, "-X", "utf8", "-u", str(root / "portable.py"), "start", "--no-browser"]
            if port is not None:
                args += ["--port", str(port)]
        log_path = root / "logs" / "xiaoai-portable.log"
        log_file = None
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_file = open(log_path, "ab")                 # noqa: SIM115
        except OSError:
            log_path = None
        try:
            self._strata_proc = subprocess.Popen(args, cwd=str(root), env=env, stdin=subprocess.DEVNULL,
                                                 stdout=log_file or subprocess.DEVNULL,
                                                 stderr=log_file or subprocess.DEVNULL,
                                                 creationflags=NO_WINDOW)
        except OSError as e:
            return {"ok": False, "error": f"启动 Strata-T8 失败：{e}"}
        finally:
            if log_file is not None:
                try:
                    log_file.close()
                except OSError:
                    pass
        deadline = time.time() + wait_s
        while time.time() < deadline:
            if self.alive():
                return {"ok": True, "restarted": True, "note": note or "Strata-T8 已启动",
                        "model": self.model_state()}
            rc = self._strata_proc.poll()
            if rc is not None:
                tail = f"，看日志 {log_path}" if log_path else ""
                return {"ok": False, "error": f"Strata-T8 启动失败（退出码 {rc}）{tail}"}
            time.sleep(2)
        tail = f"，看日志 {log_path}" if log_path else ""
        return {"ok": False, "error": f"等 Strata-T8 启动超时（{wait_s}s）：模型可能还在加载{tail}",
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
        tried_sleep = False
        if self.st.get("strata_control.gpu_sleep", True) and self._gpu_sleep_supported():
            tried_sleep = True
            got = self._release_by_sleep(before, confirm_s)
            if got.get("ok"):
                return got
            sleep_err = str(got.get("error") or "GPU 休眠没生效")
        if not self.st.get("strata_control.sleep_fallback_unload", True):
            return {"method": "none", "ok": False, "freed_mib": _freed_mib(before), "vram": vram_mib(),
                    "error": sleep_err or "GPU 休眠不可用（已关闭卸载兜底）"}
        out = self._release_by_unload(before, confirm_s)
        if tried_sleep and sleep_err:
            out["sleep_error"] = sleep_err
            if out.get("ok"):
                out["note"] = f"GPU 休眠没生效（{sleep_err}），已改用卸载兜底"
        return out

    def _gpu_sleep_supported(self) -> bool:
        """Strata 是否支持 /v1/gpu/sleep（经典版可选功能；Strata-T8 没有该端点，直接走卸载）。"""
        try:
            info = w.get_json(f"{self.control}/v1/status", self.headers(), timeout=6)
        except w.HttpError:
            return False
        sleep = info.get("gpu_sleep") if isinstance(info, dict) else None
        return isinstance(sleep, dict) and bool(sleep.get("supported"))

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

    def restore(self, background: bool = True, wait_s: float | None = None) -> dict:
        """把显存拿回来并确认对话模型真的可用。

        - GPU 休眠（/v1/gpu/sleep）：/v1/gpu/wake 只是异步 202，要轮询 /v1/status.gpu_sleep 直到 awake；
        - 被卸载过：走 /v1/load（同步；Strata-T8 会阻塞到加载完）。
        background=False 时阻塞到模型就绪——出图后还要继续下一轮对话，必须等它真醒过来。
        """
        def go():
            info = self.gpu_sleep_status()
            state = str(info.get("state") or "")
            if state == "awake":
                return {"method": "gpu_wake", "ok": True, "error": ""}
            if state in ("asleep", "waking"):
                return self._wake_and_wait(state, wait_s)
            r = self._control("/v1/load", timeout=300)
            if not r.get("ok"):
                return {"method": "load", "ok": False, "error": str(r.get("error") or "")[:200]}
            deadline = time.time() + 60
            while time.time() < deadline:
                if self.is_loaded():
                    return {"method": "load", "ok": True, "error": ""}
                time.sleep(0.5)
            return {"method": "load", "ok": False, "error": "模型加载完但接口还没就绪"}
        if background:
            threading.Thread(target=go, daemon=True).start()
            return {"method": "async_load", "vram": vram_mib()}
        out = go()
        if out.get("ok"):
            time.sleep(float(self.st.get("strata_control.wait_after_wake_s", 2)))
        return {**out, "vram": vram_mib()}

    def _wake_and_wait(self, state: str = "", wait_s: float | None = None) -> dict:
        """POST /v1/gpu/wake（异步 202）后轮询 /v1/status.gpu_sleep，直到 awake 或明确失败。"""
        if state != "waking":
            r = self._control("/v1/gpu/wake", timeout=30)
            if not r.get("ok"):
                return {"method": "gpu_wake", "ok": False, "error": str(r.get("error") or "")[:200]}
        timeout = float(wait_s if wait_s is not None else self.st.get("strata_control.wake_timeout_s", 300))
        deadline = time.time() + max(5.0, timeout)
        while time.time() < deadline:
            info = self.gpu_sleep_status()
            st = str(info.get("state") or "")
            if st == "awake":
                return {"method": "gpu_wake", "ok": True, "error": ""}
            if info.get("restart_required") or st == "recovery":
                why = str(info.get("error_code") or "")
                return {"method": "gpu_wake", "ok": False,
                        "error": "GPU 唤醒失败" + (f"（{_SLEEP_ERRORS.get(why, why)}）" if why else "")}
            time.sleep(0.5)
        return {"method": "gpu_wake", "ok": False, "error": f"等 GPU 唤醒超时（{int(timeout)}s）"}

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


def _log_tail(path, lines: int = 4, width: int = 200) -> str:
    """取日志最后几行里像样的错误说明（给启动失败提示用；读不到返回空串）。"""
    if not path:
        return ""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    keep = [ln.strip() for ln in text.splitlines() if ln.strip()]
    keep = [ln for ln in keep if not ln.startswith("Selected model:")]
    snippet = " / ".join(keep[-lines:]) if keep else ""
    return snippet[:width]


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
