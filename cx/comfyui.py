"""ComfyUI（官方版 / 便携包 / Mie 整合包均可）：小艾的画图手。

不搬文件、不改文件：
  启动  <ComfyUI 的 python> -s <ComfyUI>/main.py <extra_args>
  出图  自己拼一份最小 MOSS-Image 的 API 版 workflow，POST /prompt，轮询 /history，GET /view 取图
安装目录 / Python / main.py 从 settings.json 的 comfyui.* 读取；留空时按目录结构自动推导。
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote, urlencode

from . import discover
from . import webutil as w
from . import winproc as wp


class ComfyError(RuntimeError):
    pass


class ComfyUI:
    def __init__(self, st, root: Path, log_dir: Path):
        self.st = st
        self.client_id = uuid.uuid4().hex
        self.log_dir = log_dir
        self.base = ""
        self.pkg = None
        self.python = None
        self.main = None
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._node_cache: dict = {}
        self._object_info_cache: dict = {}
        self._base_probe_at = 0.0
        self.reconfigure()
        from .workflows import WorkflowStore                 # noqa: PLC0415
        self.workflows = WorkflowStore(st, self)

    def reconfigure(self):
        """从 settings 重新读取地址与 ComfyUI 目录/解释器/main.py（保存设置后调用）。"""
        st = self.st
        self.base = str(st.get("comfyui.base", "http://127.0.0.1:8188") or "http://127.0.0.1:8188").rstrip("/")
        self._base_probe_at = 0.0
        self._resolve_paths()
        if hasattr(self, "_node_cache"):
            self._node_cache.clear()
            self._object_info_cache.clear()

    def _resolve_paths(self):
        st = self.st
        root_s = str(st.get("comfyui.root", "") or "").strip()
        pkg = Path(root_s) if root_s else None
        main = None
        main_s = str(st.get("comfyui.main", "") or "").strip()
        if main_s:
            main = Path(main_s)
        elif pkg is not None:
            for cand in (pkg / "ComfyUI" / "main.py", pkg / "main.py"):
                if cand.is_file():
                    main = cand
                    break
        if main is not None and not main.is_file():
            main = None
        py = None
        py_s = str(st.get("comfyui.python", "") or "").strip()
        if py_s:
            py = Path(py_s)
        else:
            cands: list[Path] = []
            if pkg is not None:
                cands += [pkg / "python_embeded" / "python.exe", pkg / "venv" / "Scripts" / "python.exe",
                          pkg / ".venv" / "Scripts" / "python.exe", pkg / "venv" / "bin" / "python",
                          pkg / ".venv" / "bin" / "python"]
            if main is not None:
                cands += [main.parent.parent / "python_embeded" / "python.exe",
                          main.parent / "venv" / "Scripts" / "python.exe",
                          main.parent / ".venv" / "Scripts" / "python.exe"]
            for cand in cands:
                if cand.is_file():
                    py = cand
                    break
        if py is None:
            py = Path(sys.executable)            # 仓库版 ComfyUI：用跑小艾的同一个 Python（需已装 ComfyUI 依赖）
        self.pkg, self.main, self.python = pkg, main, py

    def configured(self) -> bool:
        return bool(self.main is not None and self.main.is_file())

    # ---------- 探活与进程 ----------
    @staticmethod
    def _probe_alive(base: str) -> bool:
        try:
            info = w.get_json(f"{base}/system_stats", timeout=4)
            return isinstance(info, dict) and ("system" in info or "devices" in info)
        except w.HttpError:
            return False

    def alive(self, force_probe: bool = False) -> bool:
        """ComfyUI 是否在线。

        配置的地址不通时，顺手检查本机正在运行的 ComfyUI 进程（如整合包启动器自己选了 8288），
        自动切到它的端口并写回 settings.json，避免用户自己开着的 ComfyUI 被当成未运行。
        """
        if self._probe_alive(self.base):
            return True
        now = time.time()
        if not force_probe and now - self._base_probe_at < 15:
            return False
        self._base_probe_at = now
        for info in discover.running_comfy():
            base = str(info.get("base") or "").rstrip("/")
            if not base or base == self.base:
                continue
            if self._probe_alive(base):
                print(f"[cx] 发现运行中的 ComfyUI：{base}（原配置 {self.base}），已自动切换", flush=True)
                self.base = base
                try:
                    self.st.set("comfyui.base", base)
                    self.st.save()
                except OSError:
                    pass
                return True
        return False

    def state(self) -> dict:
        ok = self.alive()
        return {
            "endpoint": self.base,
            "alive": ok,
            "mine": bool(self._proc and self._proc.poll() is None),
            "pkg": str(self.pkg) if self.pkg else "",
            "main": str(self.main) if self.main else "",
            "python": str(self.python) if self.python else "",
            "configured": self.configured(),
            "queue": self.queue_size() if ok else 0,
            "vram": self.free_vram_info(),
        }

    def start(self, timeout_s: float | None = None) -> dict:
        if self.alive(force_probe=True):
            return {"started": False, "alive": True, "note": "已有 ComfyUI 在跑，直接复用"}
        with self._lock:
            if self._proc and self._proc.poll() is None:
                return {"started": True, "alive": True, "note": "正在启动中"}
            if not self.configured():
                raise ComfyError("还没配置 ComfyUI 目录：打开左下角「设置」选择 ComfyUI 安装目录（含 main.py）")
            if not self.python.is_file():
                raise ComfyError(f"找不到 ComfyUI 的 Python：{self.python}（在设置里或 settings.json 的 comfyui.python 指定）")
            log = self.log_dir / "comfyui.log"
            args = [str(self.python), "-s", str(self.main), *map(str, self.st.get("comfyui.extra_args", []))]
            env = {**os.environ, "PYTHONUNBUFFERED": "1"}
            self._proc = subprocess.Popen(                     # noqa: S603
                args, cwd=str(self.main.parent), stdout=open(log, "ab", buffering=0), stderr=subprocess.STDOUT,
                env=env, stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | NO_WINDOW,
            )
        ok = self.wait_ready(float(timeout_s or self.st.get("comfyui.start_timeout_s", 300)))
        return {"started": True, "alive": ok, "pid": self._proc.pid, "log": str(log)}

    def wait_ready(self, timeout_s: float = 300) -> bool:
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            if self.alive():
                return True
            if self._proc and self._proc.poll() is not None:
                return False
            time.sleep(2)
        return False

    @property
    def port(self) -> int | None:
        tail = self.base.rsplit(":", 1)[-1].split("/", 1)[0]
        return int(tail) if tail.isdigit() else None

    def stop(self, force: bool = True) -> dict:
        """停掉 ComfyUI：杀小艾拉起的进程树，或配置端口上的 ComfyUI；杀不掉就 /free 释放显存。
        没配置过目录且端口上不是 ComfyUI 时不会乱杀端口进程。"""
        with self._lock:
            p = self._proc
            self._proc = None
        pids: list[int] = []
        if p is not None and p.poll() is None:
            pids.append(p.pid)
        port = self.port
        if self.alive() and port is not None:
            for pid in wp.listening_pids(port):
                if pid not in pids:
                    pids.append(pid)
        if not pids:
            return {"stopped": False, "note": "ComfyUI 没有在跑", "killed": [], "failed": [], "port": port}
        killed, failed = [], []
        for pid in pids:
            r = wp.kill_pid_tree(pid)
            (killed if r.get("ok") else failed).append(r)
        if port is not None:
            deadline = time.time() + 6.0
            while wp.listening_pids(port) and time.time() < deadline:
                time.sleep(0.3)
        port_closed = not (wp.listening_pids(port) if port is not None else [])
        freed = {}
        if not port_closed and self.alive():
            freed = self.free_vram()                      # 强杀不动时至少把权重从显存吐出来
        return {"stopped": port_closed, "killed": killed, "failed": failed, "port": port,
                "port_closed": port_closed, "free_vram": freed}

    def free_vram_info(self) -> dict:
        """让 ComfyUI 释放已加载的权重（不关进程）——出图后把显存还给 LLM。"""
        if not self.alive():
            return {}
        return {"alive": True}

    def free_vram(self) -> dict:
        if not self.alive():
            return {"freed": False, "note": "ComfyUI 未运行"}
        try:
            w.post_json(f"{self.base}/free", {"unload_models": True, "free_memory": True}, timeout=60)
            return {"freed": True}
        except w.HttpError as e:
            return {"freed": False, "error": str(e)[:160]}

    def queue_size(self) -> int:
        try:
            q = w.get_json(f"{self.base}/queue", timeout=6)
            return len(q.get("queue_running", [])) + len(q.get("queue_pending", []))
        except w.HttpError:
            return -1

    # ---------- 模型清单（容错解析） ----------
    def node_options(self, node: str, field: str) -> list:
        try:
            info = w.get_json(f"{self.base}/object_info/{node}", timeout=25)
        except w.HttpError:
            return []
        found: list = []

        def walk(x):
            if found:
                return
            if isinstance(x, list):
                if x and all(isinstance(i, str) for i in x):
                    if field in (x or []):
                        return
                    found.extend(x)
                    return
                for i in x:
                    walk(i)
            elif isinstance(x, dict):
                for k, v in x.items():
                    if k == field and isinstance(v, dict) and isinstance(v.get("type"), (list, str)):
                        t = v["type"]
                        found.extend(t if isinstance(t, list) else [t])
                        return
                    walk(v)

        walk(info)
        return found

    def nodes_available(self, names) -> list:
        out = []
        for n in names:
            if n not in self._node_cache:
                try:
                    self._node_cache[n] = bool(w.get_json(f"{self.base}/object_info/{quote(n, safe='')}", timeout=15))
                except w.HttpError:
                    self._node_cache[n] = False
            if self._node_cache[n]:
                out.append(n)
        return out

    def object_info(self, node_class: str) -> dict:
        """取某节点类型的 object_info（schema），带缓存；失败返回 {}。"""
        c = self._object_info_cache
        if node_class not in c:
            try:
                info = w.get_json(f"{self.base}/object_info/{quote(str(node_class), safe='')}", timeout=20)
                c[node_class] = info.get(node_class) or (info if "input" in info else {}) or {}
            except w.HttpError:
                c[node_class] = {}
        return c[node_class]

    @staticmethod
    def pick(preferred: str, options: list, hints=()) -> str:
        if not options:
            return preferred
        norm = {o.replace("\\", "/"): o for o in options}
        if preferred in norm:
            return norm[preferred]
        base = Path(preferred).name
        for o in options:
            if Path(o.replace("\\", "/")).name == base:
                return o
        for hint in hints:
            for o in options:
                if hint.lower() in o.lower():
                    return o
        return options[0]

    # ---------- workflow ----------
    def build_workflow(self, prompt: str, *, width: int, height: int, seed: int | None = None,
                       negative: str | None = None, steps: int | None = None, cfg: float | None = None,
                       prefix: str = "xiaoai/moss") -> dict:
        m = self.st.get("moss", {})
        unets = self.node_options("UNETLoader", "unet_name")
        clips = self.node_options("CLIPLoader", "clip_name")
        vaes = self.node_options("VAELoader", "vae_name")
        unet = self.pick(str(m.get("unet", "")), unets, ("moss",))
        clip = self.pick(str(m.get("clip", "")), clips, ("qwen3.5", "moss"))
        vae = str(m.get("vae") or "")
        if vae in ("", "auto"):
            vae = self.pick("", vaes, tuple(m.get("vae_candidates", [])) or ("flux2", "ae.safetensors"))
        slg_ok = bool(m.get("slg", True)) and "SkipLayerGuidanceDiTSimple" in self.nodes_available(
            ["SkipLayerGuidanceDiTSimple"])

        wf = {
            "1": {"class_type": "UNETLoader", "_meta": {"title": "MOSS-Image DiT"},
                  "inputs": {"unet_name": unet, "weight_dtype": "default"}},
            "2": {"class_type": "CLIPLoader", "_meta": {"title": "Qwen3.5 文本编码器"},
                  "inputs": {"clip_name": clip, "type": str(m.get("clip_type", "moss_image")), "device": "default"}},
            "3": {"class_type": "VAELoader", "_meta": {"title": "VAE"}, "inputs": {"vae_name": vae}},
            "4": {"class_type": "CLIPTextEncode", "_meta": {"title": "正向提示词"},
                  "inputs": {"text": prompt, "clip": ["2", 0]}},
            "5": {"class_type": "CLIPTextEncode", "_meta": {"title": "负面提示词"},
                  "inputs": {"text": negative if negative is not None else str(m.get("negative", "")), "clip": ["2", 0]}},
            "6": {"class_type": "EmptyFlux2LatentImage", "_meta": {"title": "Latent 画布"},
                  "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
            "20": {"class_type": "ModelSamplingAuraFlow", "_meta": {"title": "Shift"},
                   "inputs": {"model": ["1", 0], "shift": float(m.get("shift", 5.0))}},
            "30": {"class_type": "KSampler", "_meta": {"title": "采样"},
                   "inputs": {"model": ["20", 0], "positive": ["4", 0], "negative": ["5", 0],
                              "latent_image": ["6", 0], "seed": int(seed if seed is not None else random.randrange(1, 2**52)),
                              "steps": int(steps or m.get("steps", 40)), "cfg": float(cfg or m.get("cfg", 3.0)),
                              "sampler_name": str(m.get("sampler_name", "euler")),
                              "scheduler": str(m.get("scheduler", "simple")), "denoise": 1.0}},
            "31": {"class_type": "VAEDecode", "inputs": {"samples": ["30", 0], "vae": ["3", 0]}},
            "32": {"class_type": "SaveImage", "inputs": {"images": ["31", 0], "filename_prefix": prefix}},
        }
        if slg_ok:
            wf["7"] = {"class_type": "SkipLayerGuidanceDiTSimple", "_meta": {"title": "SLG 跳负分支"},
                       "inputs": {"model": ["1", 0], "double_layers": str(m.get("slg_double_layers", "")),
                                  "single_layers": str(m.get("slg_single_layers", "22")),
                                  "start_percent": float(m.get("slg_start_percent", 0.0)),
                                  "end_percent": float(m.get("slg_end_percent", 0.6))}}
            wf["20"]["inputs"]["model"] = ["7", 0]
        return {"wf": wf, "resolved": {"unet": unet, "clip": clip, "vae": vae, "slg": slg_ok}}

    # ---------- 出图 ----------
    def prepare_workflow(self, prompt: str, **kw) -> dict:
        """按当前选中的工作流准备 API workflow：内置固定 MOSS 工作流，或 workflows/ 里的自定义工作流。"""
        try:
            got = self.workflows.load_active()
        except Exception as e:                                       # noqa: BLE001
            raise ComfyError(str(e)) from None
        if got is None:
            return self.build_workflow(prompt, **kw)
        wf, name = got
        try:
            wf2, resolved = self.workflows.build(
                wf, name, prompt,
                width=int(kw.get("width") or 1024), height=int(kw.get("height") or 1024),
                negative=kw.get("negative"), seed=kw.get("seed"),
                steps=kw.get("steps"), cfg=kw.get("cfg"))
        except Exception as e:                                       # noqa: BLE001
            raise ComfyError(str(e)) from None
        return {"wf": wf2, "resolved": resolved}

    def interrupt(self) -> dict:
        """叫停 ComfyUI 正在跑的这张图（步骤边界生效，不是掉电）。"""
        try:
            w.post_json(f"{self.base}/interrupt", {}, timeout=10)
            return {"ok": True}
        except Exception as e:                                       # noqa: BLE001
            return {"ok": False, "error": str(e)[:120]}

    def generate(self, prompt: str, on_progress=None, should_stop=None, **kw) -> dict:
        if not self.alive():
            if not self.st.get("comfyui.autostart", True):
                raise ComfyError("ComfyUI 未运行（自动启动已关闭）")
            r = self.start()
            if not r.get("alive"):
                raise ComfyError(f"ComfyUI 启动失败，日志见 {r.get('log')}")
        built = self.prepare_workflow(prompt, **kw)
        wf = built["wf"]
        try:
            r = w.post_json(f"{self.base}/prompt", {"prompt": wf, "client_id": self.client_id}, timeout=60)
        except w.HttpError as e:
            raise ComfyError(f"提交工作流被拒绝：{e.body if hasattr(e, 'body') else e}") from None
        pid = r.get("node_errors") and None or r.get("prompt_id")
        if not pid:
            raise ComfyError(f"ComfyUI 返回错误：{json.dumps(r, ensure_ascii=False)[:600]}")
        timeout = float(self.st.get("moss.timeout_s", 900))
        t0, last, t_stop = time.time(), "", None
        while time.time() - t0 < timeout:
            hist = self._history(pid)
            if hist and pid in hist:
                entry = hist[pid]
                if entry.get("status", {}).get("status_str") == "error":
                    raise ComfyError(f"ComfyUI 执行失败：{json.dumps(entry.get('status'), ensure_ascii=False)[:500]}")
                imgs = _collect_images(entry.get("outputs", {}))
                if imgs:
                    return {"images": imgs, "workflow": wf, "resolved": built["resolved"],
                            "seconds": round(time.time() - t0, 1), "prompt_id": pid}
            pos = self.queue_size()
            if should_stop and t_stop is None and should_stop():
                self.interrupt()
                t_stop = time.time()
            if t_stop and time.time() - t_stop > 12:
                raise ComfyError("已中断出图（如果 ComfyUI 还在跑，再按一次停止）")
            line = f"queue={pos} elapsed={int(time.time() - t0)}s"
            if on_progress and line != last:
                last = line
                on_progress({"phase": "generating", "queue": pos, "elapsed": int(time.time() - t0)})
            time.sleep(1.5)
        raise ComfyError(f"出图超时（{int(timeout)}s），prompt_id={pid}")

    def _history(self, pid: str) -> dict:
        try:
            return w.get_json(f"{self.base}/history/{pid}", timeout=15)
        except w.HttpError:
            return {}

    def fetch(self, img: dict, dest: Path) -> Path:
        q = urlencode({"filename": img["filename"], "subfolder": img.get("subfolder", ""), "type": img.get("type", "output")})
        return w.download(f"{self.base}/view?{q}", dest)


def _collect_images(outputs: dict) -> list:
    """收集本次执行产出的图片；优先取正式保存的（type=output），预览临时图（temp）排后面。"""
    out = []
    for node in outputs.values():
        for img in node.get("images", []) or []:
            out.append(img)
    out.sort(key=lambda im: 0 if str((im or {}).get("type") or "output") == "output" else 1)
    return out
