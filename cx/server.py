"""小艾的本地服务：聊天 SSE、能力状态、文件交付、显存开关。

只监听 127.0.0.1（默认 8686）。要给别人看就把 host 改成 0.0.0.0。
"""
from __future__ import annotations

import base64
import copy
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import discover
from . import webutil as w
from .agent import Agent
from .comfyui import ComfyUI
from .settings import Settings
from .strata import Strata, vram_mib

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

MIME = {".md": "text/markdown; charset=utf-8", ".pptx": "application/vnd.openxmlformats-officedocument"
        "presentationml.presentation", ".webp": "image/webp", ".json": "application/json; charset=utf-8"}
INLINE = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".md", ".txt", ".json", ".html", ".js", ".css"}


class App:
    def __init__(self, settings: Settings):
        self.s = settings
        self.llm = Strata(settings)
        self.comfy = ComfyUI(settings, settings.root, settings.logs)
        self.interrupt = threading.Event()      # 前端「停止」按钮把它置位
        self._stopping = False
        try:
            self.auto_configure()
        except Exception:                                            # noqa: BLE001
            traceback.print_exc()

    def auto_configure(self) -> list[str]:
        """目录没配、或配的目录已失效时，自动扫盘/看正在运行的进程找 Strata 与 ComfyUI 并写回配置。"""
        s = self.s
        need_strata = self.llm.strata_root is None
        need_comfy = not self.comfy.configured()
        if not (need_strata or need_comfy):
            return []
        found = discover.detect_all("all")
        notes, changed = [], False
        if need_strata and found.get("strata"):
            info = found["strata"][0]
            s.set("strata_control.root", info["path"])
            base = info.get("base")
            if not base and info.get("layout") == "portable" and info.get("port"):
                base = f"http://127.0.0.1:{info['port']}"
            if base:
                s.set("strata_control.base", base)
                s.set("llm.base", base.rstrip("/") + "/v1")
            changed = True
            notes.append(f"Strata 目录 {info['path']}")
        if need_comfy and found.get("comfy"):
            info = found["comfy"][0]
            s.set("comfyui.root", info["path"])
            s.set("comfyui.main", info.get("main") or "")
            s.set("comfyui.python", info.get("python") or "")
            if info.get("base"):
                s.set("comfyui.base", info["base"])
            changed = True
            notes.append(f"ComfyUI 目录 {info['path']}")
        if changed:
            try:
                s.save()
            except OSError:
                pass
            self.llm.reconfigure()
            self.comfy.reconfigure()
            print("[cx] 自动检测到：" + "；".join(notes), flush=True)
        return notes

    def setup_info(self) -> dict:
        s = self.s
        si = discover.inspect_strata(s.get("strata_control.root") or "")
        ci = discover.inspect_comfy(s.get("comfyui.root") or "")
        try:
            llm_alive = self.llm.alive()
        except Exception:                                            # noqa: BLE001
            llm_alive = False
        try:
            comfy_alive = self.comfy.alive()
        except Exception:                                            # noqa: BLE001
            comfy_alive = False
        return {
            "ok": bool(si["ok"] and ci["ok"]),
            "strata": {
                "root": str(s.get("strata_control.root") or ""), "base": self.llm.control,
                "valid": si["ok"], "launch": si["launch"], "python": si["python"],
                "layout": si.get("layout", ""), "launcher": si.get("launcher", ""),
                "port": si.get("port", 0),
                "selected": si.get("selected", ""), "profiles": si.get("profiles", 0),
                "alive": llm_alive, "error": "；".join(si.get("errors") or []),
                "note": si.get("note", ""),
            },
            "comfy": {
                "root": str(s.get("comfyui.root") or ""), "base": self.comfy.base,
                "valid": ci["ok"], "main": ci.get("main") or "",
                "python": ci.get("python") or (str(self.comfy.python) if self.comfy.configured() else ""),
                "layout": ci.get("layout") or "", "alive": comfy_alive,
                "error": "；".join(ci.get("errors") or []), "note": ci.get("note", ""),
            },
            "paths": {"workflows": str(self.comfy.workflows.directory),
                      "outputs": str(s.outputs), "logs": str(s.logs)},
            "python": sys.executable, "version": __import__("cx").__version__,
            "server": {"host": s.get("server.host", "127.0.0.1"), "port": s.get("server.port", 8686)},
        }

    def check_setup(self, payload: dict) -> dict:
        si = discover.inspect_strata(payload.get("strata_root") or "")
        ci = discover.inspect_comfy(payload.get("comfy_root") or "")
        sb = _strata_base(si, payload.get("strata_base"))
        cb = _comfy_base(ci, payload.get("comfy_base"))
        alive_s = _ping(sb + "/health")
        alive_c = _ping(cb + "/system_stats")
        return {"ok": bool(si["ok"] and ci["ok"]), "strata": {**si, "base": sb, "alive": alive_s},
                "comfy": {**ci, "base": cb, "alive": alive_c}}

    def apply_setup(self, payload: dict) -> dict:
        s = self.s
        si = discover.inspect_strata(payload.get("strata_root") or "")
        if not si["ok"]:
            return {"ok": False, "error": "Strata 目录不可用：" + ("；".join(si.get("errors") or []) or "无效目录")}
        ci = discover.inspect_comfy(payload.get("comfy_root") or "")
        if not ci["ok"]:
            return {"ok": False, "error": "ComfyUI 目录不可用：" + ("；".join(ci.get("errors") or []) or "无效目录")}
        sb = _strata_base(si, payload.get("strata_base"))
        cb = _comfy_base(ci, payload.get("comfy_base"))
        raw = copy.deepcopy(s.raw)
        raw.setdefault("strata_control", {})["root"] = si["path"]
        raw["strata_control"]["base"] = sb
        raw.setdefault("llm", {})["base"] = sb.rstrip("/") + "/v1"
        cu = raw.setdefault("comfyui", {})
        cu["root"] = ci["path"]
        cu["base"] = cb
        cu["main"] = ci["main"]
        cu["python"] = ci.get("python") or ""
        self.s.__init__(raw, s._path)
        try:
            self.s.save()
        except OSError as e:
            return {"ok": False, "error": f"配置写不进 settings.json：{e}"}
        self.llm.reconfigure()
        self.comfy.reconfigure()
        return {"ok": True, **self.setup_info()}

    def detect_setup(self, what: str) -> dict:
        what = what if what in ("all", "strata", "comfy") else "all"
        return {"ok": True, **discover.detect_all(what)}

    def pick_folder(self, title: str = "选择目录") -> dict:
        """在运行小艾的这台电脑上弹系统文件夹选择框（Windows PowerShell WinForms）。

        用一个隐藏的 TopMost 归属窗体当 owner，让选择框显示在小艾页面/浏览器之上，
        避免后台进程弹框时被前台窗口挡住。
        """
        if os.name != "nt":
            return {"ok": False, "error": "图形选择目录只支持 Windows，请手动填写路径"}
        ps = shutil.which("powershell") or "powershell"
        fd, tmp = tempfile.mkstemp(prefix="xiaoai_dir_", suffix=".txt")
        os.close(fd)
        safe_title = str(title or "选择目录").replace("'", "''")
        script = ";".join([
            "Add-Type -AssemblyName System.Windows.Forms",
            "Add-Type -AssemblyName System.Drawing",
            "$owner = New-Object System.Windows.Forms.Form",
            "$owner.Text = 'xiaoai-browse'",
            "$owner.TopMost = $true",
            "$owner.ShowInTaskbar = $false",
            "$owner.FormBorderStyle = 'None'",
            "$owner.StartPosition = 'Manual'",
            "$b = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds",
            "$owner.Size = New-Object System.Drawing.Size(1, 1)",
            "$owner.Location = New-Object System.Drawing.Point([int]($b.Left + $b.Width / 2), [int]($b.Top + $b.Height / 2))",
            "$owner.Opacity = 0.01",
            "$owner.Show()",
            "$owner.Activate()",
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog",
            f"$d.Description = '{safe_title}'",
            "$d.ShowNewFolderButton = $false",
            "$r = $d.ShowDialog($owner)",
            "$owner.Close()",
            "if ($r -eq [System.Windows.Forms.DialogResult]::OK) {",
            f"  [IO.File]::WriteAllText('{tmp}', $d.SelectedPath, [Text.Encoding]::UTF8)",
            "}",
        ])
        try:
            subprocess.run([ps, "-NoProfile", "-STA", "-Command", script], capture_output=True,
                           timeout=300, creationflags=NO_WINDOW)
            path = Path(tmp).read_text(encoding="utf-8", errors="replace").strip()
        except Exception as e:                                       # noqa: BLE001
            return {"ok": False, "error": f"弹不出选择框：{str(e)[:120]}（请手动粘贴目录路径）"}
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        if not path:
            return {"ok": False, "cancelled": True}
        return {"ok": True, "path": path}

    def status(self) -> dict:
        return {"name": self.s.name, "brand": self.s.get("brand", {}), "strata": self.llm.state(),
                "comfy": self.comfy.state(), "vram": vram_mib(),
                "moss": {"unet": self.s.get("moss.unet"), "clip": self.s.get("moss.clip"),
                         "steps": self.s.get("moss.steps"), "cfg": self.s.get("moss.cfg"),
                         "slg": self.s.get("moss.slg"),
                         "workflow": self.s.get("moss.workflow", "builtin")},
                "server": self.s.get("server", {}), "version": __import__("cx").__version__}


def _strata_base(si: dict, raw) -> str:
    """Strata 服务地址。Strata-T8 默认跟随它自己配置的端口（手动启动/界面里看到的就是这个），
    避免小艾在另一个端口再拉起一份模型；手动运行中的 T8 也会自动接上。"""
    portable = si.get("layout") == "portable"
    cfg_port = si.get("port") if portable and isinstance(si.get("port"), int) else None
    default = f"http://127.0.0.1:{cfg_port}" if cfg_port else "http://127.0.0.1:18080"
    sb = _norm_base(raw, default)
    if cfg_port:
        cfg_base = f"http://127.0.0.1:{cfg_port}"
        if (not str(raw or "").strip() or sb == "http://127.0.0.1:18080"
                or (cfg_base != sb and _ping(cfg_base + "/health") and not _ping(sb + "/health"))):
            sb = cfg_base
    return sb


def _comfy_base(ci: dict, raw) -> str:
    """ComfyUI 服务地址；默认端口不通时跟随本机正在运行的 ComfyUI（整合包/启动器可能自己选了端口，如 8288）。"""
    sb = _norm_base(raw, "http://127.0.0.1:8188")
    if _ping(sb + "/system_stats"):
        return sb
    if not ci.get("ok"):
        return sb
    for info in discover.running_comfy():
        base = str(info.get("base") or "").rstrip("/")
        if base and base != sb and _ping(base + "/system_stats"):
            return base
    return sb


def _norm_base(v, default: str) -> str:
    s = str(v or "").strip().rstrip("/")
    if not s:
        s = default
    if not re.match(r"^https?://", s, re.I):
        s = "http://" + s
    if s.rstrip("/").lower().endswith("/v1"):
        s = s.rstrip("/")[:-3].rstrip("/")
    return s


def _ping(url: str, timeout: float = 2.5) -> bool:
    try:
        w.get_json(url, timeout=timeout)
        return True
    except w.HttpError:
        return False


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "XiaoAi"

        def log_message(self, fmt, *args):                       # 静音访问日志，只留错误
            if "%s" in fmt and str(args[0] if args else "").startswith("4"):
                sys.stderr.write("[cx] " + (fmt % args) + "\n")

        # ---- 小工具 ----
        def _send(self, code, body: bytes, ctype="application/json; charset=utf-8", extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            try:
                return json.loads(raw.decode("utf-8", "replace") or "{}")
            except json.JSONDecodeError:
                return {}

        def _sse_open(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.close_connection = True        # 不定长响应，写完即关，客户端靠 EOF 收流

        def _sse(self, obj) -> bool:
            try:
                self.wfile.write(f"data: {json.dumps(obj, ensure_ascii=False, default=str)}\n\n".encode("utf-8"))
                self.wfile.flush()
                return True
            except (BrokenPipeError, OSError):
                return False

        # ---- 路由 ----
        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path in ("/", "/index.html"):
                return self._static(app.s.web / "index.html")
            if path.startswith("/web/"):
                return self._static(app.s.root / path.lstrip("/"))
            if path.startswith("/files/"):
                # rel 是从项目根算的（data/outputs/xxx、data/uploads/xxx），只允许这几个子目录
                rel = urllib.parse.unquote(path[len("/files/"):]).strip("/")
                f = (app.s.root / rel).resolve()
                roots = (app.s.outputs.resolve(), app.s.uploads.resolve())
                if any(str(f).startswith(str(r)) for r in roots) and f.is_file():
                    return self._static(f, download="dl" in self.path)
                return self._json(404, {"error": f"file not found: {rel}"})
            if path == "/api/status":
                return self._json(200, app.status())
            if path == "/api/skills":
                return self._json(200, skills(app))
            if path == "/api/models":
                return self._json(200, {"models": app.llm.model_catalog(), "current": app.llm.model_state(),
                                        "alive": app.llm.alive()})
            if path == "/api/setup":
                return self._json(200, app.setup_info())
            if path == "/api/workflows":
                return self._json(200, app.comfy.workflows.list())
            if path == "/api/workflows/comfy":
                return self._json(200, app.comfy.workflows.list_comfy())
            if path == "/api/workflows/official":
                qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                q = (qs.get("q") or [""])[0]
                typ = (qs.get("type") or ["image"])[0]
                local_only = (qs.get("local_only") or ["1"])[0].lower() not in ("0", "false", "no")
                try:
                    limit = int((qs.get("limit") or ["60"])[0])
                except ValueError:
                    limit = 60
                return self._json(200, app.comfy.workflows.official(q, typ, local_only, limit))
            m = re.fullmatch(r"/api/session/([\w.-]+)/files", path)
            if m:
                return self._json(200, session_files(app, m.group(1)))
            return self._json(404, {"error": f"no route {path}"})

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            body = self._body()
            if path == "/api/chat":
                return self.chat(body)
            if path == "/api/upload":
                return self.upload(body)
            if path == "/api/comfy/start":
                try:
                    return self._json(200, app.comfy.start())
                except Exception as e:                           # noqa: BLE001
                    return self._json(200, {"started": False, "alive": False, "error": str(e)[:300]})
            if path == "/api/comfy/stop":
                return self._json(200, app.comfy.stop())
            if path == "/api/gpu/wake":
                return self._json(200, app.llm.restore(background=True))
            if path == "/api/gpu/sleep":
                return self._json(200, app.llm.release())
            m = re.fullmatch(r"/api/session/([\w.-]+)/open", path)
            if m:
                if self.client_address[0] not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                    return self._json(403, {"ok": False, "error": "只能在运行小艾的这台电脑上打开文件夹"})
                return self._json(200, session_open(app, m.group(1), str(body.get("name") or "")))
            m = re.fullmatch(r"/api/session/([\w.-]+)/file/delete", path)
            if m:
                return self._json(200, session_delete_file(app, m.group(1), str(body.get("name") or "")))
            if path == "/api/model/switch":
                target = str(body.get("model") or "").strip()
                if not target:
                    return self._json(400, {"ok": False, "error": "要切换到哪个模型？"})
                return self._json(200, app.llm.switch_model(target))
            if path == "/api/setup/detect":
                return self._json(200, app.detect_setup(str(body.get("what") or "all")))
            if path == "/api/setup/check":
                return self._json(200, app.check_setup(body))
            if path == "/api/setup/save":
                return self._json(200, app.apply_setup(body))
            if path == "/api/setup/browse":
                if self.client_address[0] not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                    return self._json(403, {"ok": False, "error": "只能在运行小艾的这台电脑上弹出目录选择框"})
                return self._json(200, app.pick_folder(str(body.get("title") or "选择目录")))
            if path == "/api/workflows/official/import":
                try:
                    return self._json(200, app.comfy.workflows.import_official(str(body.get("name") or "")))
                except Exception as e:                           # noqa: BLE001
                    return self._json(200, {"ok": False, "error": str(e)[:500]})
            if path in ("/api/workflows/select", "/api/workflows/upload", "/api/workflows/import",
                        "/api/workflows/delete"):
                return self._workflow_action(path.rsplit("/", 1)[-1], body)
            if path == "/api/workflows/open":
                if self.client_address[0] not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                    return self._json(403, {"ok": False, "error": "只能在运行小艾的这台电脑上打开文件夹"})
                d = app.comfy.workflows._ensure_dir()
                try:
                    os.startfile(str(d))                          # noqa: S606
                    return self._json(200, {"ok": True, "dir": str(d)})
                except OSError as e:
                    return self._json(500, {"ok": False, "error": f"打不开目录：{e}"})
            if path == "/api/vision/ask":
                return self.vision_ask(body)
            if path == "/api/interrupt":
                app.interrupt.set()
                return self._json(200, {"ok": True, "comfy": app.comfy.interrupt()})
            if path == "/api/shutdown":
                return self.shutdown()
            return self._json(404, {"error": f"no route {path}"})

        def _static(self, f: Path, download: bool = False):
            f = Path(f)
            if not f.is_file():
                return self._json(404, {"error": f"missing {f.name}"})
            ctype = MIME.get(f.suffix.lower()) or mimetypes.guess_type(str(f))[0] or "application/octet-stream"
            if f.suffix.lower() in (".html", ".js", ".css", ".md", ".txt"):
                ctype += "; charset=utf-8" if ";" not in ctype else ""
            extra = {}
            if download or f.suffix.lower() not in INLINE:
                extra["Content-Disposition"] = f'attachment; filename="{urllib.parse.quote(f.name)}"'
            self._send(200, f.read_bytes(), ctype, extra)

        # ---- 聊天 ----
        def chat(self, body: dict):
            app.interrupt.clear()                    # 新一轮，把上一轮的停止信号清掉
            history = [m for m in (body.get("messages") or []) if m.get("role") in ("user", "assistant")]
            attachments = body.get("attachments")
            if not isinstance(attachments, list) or not attachments:
                last_u = next((m for m in reversed(history) if m.get("role") == "user"), None)
                attachments = (last_u or {}).get("attachments") or []
            history = history_with_artifacts(history)
            sid = re.sub(r"\W", "", str(body.get("session") or "default"))[:40] or "default"
            caps = {"session_dir": app.s.outputs / sid}
            try:
                caps.update({k: v for k, v in app.llm.state().items() if k in ("model", "context", "vision", "tools")})
                caps["comfy"] = app.comfy.alive()
            except Exception:                                    # noqa: BLE001
                pass
            history = enrich(history, app.s, attachments)
            has_images = any(isinstance(m.get("content"), list) for m in history)
            no_vision = bool(has_images and not caps.get("vision"))
            if no_vision:
                # 模型没接视觉编码器时别让它对着看不见的图编故事：明确告知，并让模型如实说明
                last = history[-1] if history else None
                if isinstance(last, dict) and last.get("role") == "user" and isinstance(last.get("content"), list):
                    last["content"].insert(0, {"type": "text", "text": "[系统提示：当前对话模型没有接入视觉编码器，"
                                                                          "看不到这张图片，请如实说明，不要猜测画面内容]"})
            self._sse_open()
            emit = self._sse
            if no_vision:
                emit({"type": "status", "msg": "当前对话模型没有接入视觉编码（/v1/models 的 input_modalities 不含 image），"
                                               "小艾看不到图片内容；请在 Strata 里开启视觉编码器后重试"})
            self._ensure_llm(emit, caps)              # Strata 没起就先代管拉起（模型文件已就绪时约 30~60s）
            self._guard(history, caps, emit)      # 就在连接线程里跑；写完随 socket 关闭收尾
            return None

        def _ensure_llm(self, emit, caps: dict):
            """对话模型没启动就先拉起它。起不来才报错，起得来就继续这一轮。"""
            if app.llm.alive():
                return
            emit({"type": "status", "name": "strata", "state": "start",
                  "detail": "Strata 对话模型还没启动，正在拉起并加载模型，首次要等一会…"})
            r = app.llm.switch_model("", wait_s=300)
            if not r.get("ok"):
                emit({"type": "error", "v": f"Strata 没启动起来：{r.get('error') or '超时'}"
                        + "。手动启动后重发即可（模型文件都已就绪时，通常一两分钟）"})
                return
            emit({"type": "status", "name": "strata", "state": "done", "detail": "对话模型已就位"})
            try:
                caps.update({k: v for k, v in app.llm.state().items() if k in ("model", "context", "vision", "tools")})
            except Exception:                                        # noqa: BLE001
                pass

        def _guard(self, history, caps, emit):
            try:
                Agent(app.s, app.llm, app.comfy, emit, stop=app.interrupt.is_set).run(history, caps)
            except Exception as e:                               # noqa: BLE001
                msg = f"{type(e).__name__}: {str(e)[:600]}"
                if not app.llm.alive():
                    msg += "\nStrata 对话模型没应答——多半是没启动或正在重启，稍等再发一次"
                emit({"type": "error", "v": msg})
                traceback.print_exc()
            finally:
                try:
                    self.wfile.flush()
                except Exception:                                # noqa: BLE001
                    pass

        def _workflow_action(self, action: str, body: dict):
            wf = app.comfy.workflows
            try:
                if action == "select":
                    return self._json(200, wf.select(str(body.get("id") or "")))
                if action == "upload":
                    return self._json(200, wf.save_uploaded(str(body.get("name") or "workflow.json"),
                                                            str(body.get("content") or "")))
                if action == "import":
                    return self._json(200, wf.import_comfy(str(body.get("name") or "")))
                if action == "delete":
                    return self._json(200, wf.delete(str(body.get("id") or "")))
            except Exception as e:                               # noqa: BLE001
                return self._json(200, {"ok": False, "error": str(e)[:400]})
            return self._json(404, {"ok": False, "error": "未知工作流操作"})

        def shutdown(self):
            """关后台：停 ComfyUI、停/卸载 Strata、确认显存降下来，然后退出小艾自己。"""
            if getattr(app, "_stopping", False):
                return self._json(200, {"ok": True, "note": "正在关闭中…"})
            app._stopping = True
            app.interrupt.set()
            before = vram_mib()
            detail = {}
            try:
                if app.s.get("comfyui.stop_with_app", True):
                    detail["comfyui"] = app.comfy.stop()
                else:
                    detail["comfyui"] = app.comfy.free_vram()
            except Exception as e:                              # noqa: BLE001
                detail["comfyui"] = {"error": str(e)[:200]}
            try:
                if app.s.get("strata_control.stop_with_app", True):
                    detail["strata"] = app.llm.stop()
                else:
                    detail["strata"] = app.llm.release()
            except Exception as e:                              # noqa: BLE001
                detail["strata"] = {"error": str(e)[:200]}
            deadline = time.time() + 6.0
            after = vram_mib()
            freed = 0
            while True:
                after = vram_mib()
                if before.get("available") and after.get("available"):
                    freed = max(0, int(before["used"]) - int(after["used"]))
                if time.time() >= deadline or freed >= 3000 or not before.get("available") or int(after.get("used") or 99999) <= 3000:
                    break
                time.sleep(0.4)
            resp = {"ok": True, "detail": detail, "vram_before": before, "vram_after": after,
                    "freed_mib": freed, "note": "小艾已收工。再用就双击「小艾 启动.bat」。"}

            def die():
                time.sleep(0.8)
                os._exit(0)

            threading.Thread(target=die, daemon=True).start()
            return self._json(200, resp)

        def upload(self, body: dict):
            name = re.sub(r"[\/:*?\"<>|]", "_", str(body.get("name") or "file"))[:120]
            blob = base64.b64decode(str(body.get("data_base64") or ""))
            stamp = time.strftime("%m%d-%H%M%S")
            dest = app.s.uploads / f"{stamp}_{name}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob)
            return self._json(200, {"ok": True, "name": name, "path": str(dest), "bytes": len(blob),
                                    "url": f"/files/{app.s.rel(app.s.uploads)}/{dest.name}".replace("\\", "/"),
                                    "is_image": dest.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif")})

        def vision_ask(self, body: dict):
            """"看图说话"独立入口：把图片交给 Strata 的视觉编码器。"""
            p = Path(str(body.get("path") or ""))
            if not p.is_file():
                return self._json(400, {"error": "图片不存在"})
            b64 = base64.b64encode(p.read_bytes()).decode()
            q = body.get("question") or "详细说说这张图里有什么，并把可复用的画面写法整理成英文提示词。"
            msgs = [{"role": "user", "content": [
                {"type": "text", "text": q},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}]}]
            out = ""
            try:
                for ev in app.llm.chat_stream(msgs, None):
                    if ev["type"] == "text":
                        out += ev["v"]
            except Exception as e:                               # noqa: BLE001
                return self._json(500, {"error": str(e)[:400]})
            return self._json(200, {"ok": True, "text": out})

    return Handler


def history_with_artifacts(history: list) -> list:
    """同一对话的记忆：把此前每轮生成过的图片提示词、交付文件、附件名写成文字注记。

    这样模型在后续轮次里知道之前画过什么（角色/场景/风格/提示词细节），修改或延续同一画面时能保持一致。
    只保留 role/content 两个字段，避免把多余字段传给 OpenAI 兼容接口。
    """
    out: list = []
    for m in history:
        role = m.get("role")
        content = m.get("content")
        if not isinstance(content, str):
            content = "" if content is None else str(content)
        if role == "user":
            atts = [str(a.get("name") or "").strip() for a in (m.get("attachments") or [])
                    if isinstance(a, dict) and str(a.get("name") or "").strip()]
            if atts:
                content = (content + "\n" if content else "") + f"[本轮用户附带了文件：{'、'.join(atts[:8])}]"
        elif role == "assistant":
            notes: list[str] = []
            imgs = m.get("images") if isinstance(m.get("images"), list) else []
            for im in imgs[:6]:
                if not isinstance(im, dict):
                    continue
                prompt = str(im.get("prompt") or "").strip()
                size = str(im.get("size") or "").strip()
                wf = str(im.get("workflow") or "").strip()
                if prompt:
                    head = "、".join(x for x in (size, (f"工作流 {wf}" if wf and wf != "builtin" else "")) if x)
                    notes.append(f"[本轮生成过图片{f'（{head}）' if head else ''}，提示词：{prompt[:1200]}]")
                else:
                    notes.append(f"[本轮生成过图片 {str(im.get('name') or '').strip()}]".rstrip())
            files = m.get("deliverables") if isinstance(m.get("deliverables"), list) else []
            names = [str(f.get("name") or "").strip() for f in files if isinstance(f, dict)]
            names = [n for n in names if n]
            if names:
                notes.append(f"[本轮交付过文件：{'、'.join(names[:8])}]")
            if notes:
                content = (content + "\n" if content else "") + "\n".join(notes)
        out.append({"role": role, "content": content})
    return out


def _attachment_file(s: "Settings", raw) -> Path | None:
    """附件路径必须是 data/uploads 里的真实文件；避免 /api/chat 被用来读本机任意文件。"""
    try:
        p = Path(str(raw or "").strip()).resolve()
        uploads = Path(s.uploads).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    if not p.is_file():
        return None
    if p.parent != uploads and uploads not in p.parents:
        return None
    return p


def enrich(history, s: "Settings", attachments) -> list:
    """附件合并：图片→data URL（走视觉编码器）；文本类→拼进正文。"""
    if not attachments:
        return history
    note, images = [], []
    for a in attachments:
        if not isinstance(a, dict):
            continue
        p = _attachment_file(s, a.get("path"))
        if p is None:
            continue
        if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            mid = mimetypes.guess_type(str(p))[0] or "image/png"
            if mid not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
                mid = "image/png"
            images.append(f"data:{mid};base64,{base64.b64encode(p.read_bytes()).decode()}")
            note.append(f"[附件图片：{p.name}，请结合画面回答]")
        elif p.suffix.lower() in (".md", ".txt", ".csv", ".json", ".py", ".log"):
            note.append("[附件文档 " + p.name + "]\n" + p.read_text(encoding="utf-8", errors="replace")[:12000])
        else:
            note.append(f"[附件：{p.name}，{p.stat().st_size} 字节；这个格式小艾还没接]")
    if not note:
        return history
    out = list(history)
    if out and out[-1].get("role") == "user":
        last = dict(out[-1])
    else:
        last, out = {"role": "user", "content": ""}, out + [{}]
    content = str(last.get("content") or "")
    if images:
        last["content"] = ([{"type": "text", "text": (content + "\n" + "\n".join(note)).strip()}]
                           + [{"type": "image_url", "image_url": {"url": u}} for u in images])
    else:
        last["content"] = (content + "\n\n" + "\n\n".join(note)).strip()
    if out and out[-1].get("role") == "user":
        out[-1] = last
    else:
        out.append(last)
    return out


IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")
DOC_EXT = (".pptx", ".docx", ".xlsx", ".pdf", ".md", ".csv", ".html", ".txt", ".json")


def _session_dir(app: "App", sid: str) -> Path | None:
    """会话输出目录（只允许 outputs 下面直接一级，防 ../ 越界）。"""
    root = app.s.outputs.resolve()
    d = (root / str(sid)).resolve()
    return d if d.parent == root else None


def session_files(app: "App", sid: str) -> dict:
    """列出某会话 outputs 目录里的全部文件（图/PPT/文档/其它）。
    重开旧对话时补显历史产物，右侧「会话文件」抽屉也用它。"""
    d = _session_dir(app, sid)
    rows = []
    if d is not None and d.is_dir():
        for f in d.iterdir():
            if not f.is_file() or f.name.startswith("."):
                continue
            st = f.stat()
            ext = f.suffix.lower()
            rows.append({"name": f.name, "is_image": ext in IMG_EXT, "ext": ext.lstrip("."),
                         "bytes": st.st_size, "mtime": int(st.st_mtime),
                         "url": f"/files/{app.s.rel(f)}".replace("\\", "/")})
    rows.sort(key=lambda r: r["mtime"])
    return {"files": rows, "count": len(rows)}


def session_delete_file(app: "App", sid: str, name: str) -> dict:
    """删除会话目录里的一个文件（只允许该目录下的直接文件，拒绝路径穿越）。"""
    d = _session_dir(app, sid)
    clean = Path(str(name)).name
    if d is None or not clean:
        return {"ok": False, "error": "会话名或文件名不合法"}
    f = (d / clean).resolve()
    if f.parent != d or not f.is_file():
        return {"ok": False, "error": "文件不存在（可能已经删掉了）"}
    try:
        f.unlink()
    except OSError as e:
        return {"ok": False, "error": f"删不掉：{e}"}
    return {"ok": True, "name": clean}


def session_open(app: "App", sid: str, name: str = "") -> dict:
    """在本机资源管理器里打开会话输出目录；带 name 时选中那个文件。"""
    d = _session_dir(app, sid)
    if d is None:
        return {"ok": False, "error": "会话名不合法"}
    target = None
    if name:
        target = (d / Path(str(name)).name).resolve()
        if target.parent != d or not target.is_file():
            target = None
    if not d.is_dir():
        if target is not None:
            return {"ok": False, "error": "文件不存在"}
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            return {"ok": False, "error": f"建不了会话目录：{e}"}
    try:
        if os.name == "nt":
            if target is not None:
                subprocess.Popen(["explorer", f"/select,{target}"])
            else:
                os.startfile(str(d))                             # noqa: S606
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(target or d)])
    except OSError as e:
        return {"ok": False, "error": f"打不开文件管理器：{e}"}
    return {"ok": True, "path": str(target or d)}


def skills(app: "App") -> dict:
    """能力矩阵——可行性验证的直接证据，界面底部那个面板就是它。"""
    s = app.s
    sst, cst = app.llm.state(), app.comfy.state()
    base_dir = app.comfy.main.parent if getattr(app.comfy, "main", None) else None
    unet = (base_dir / str(s.get("moss.unet", ""))) if base_dir else None
    unet_ok = bool(unet and unet.is_file())
    rows = [
        {"skill": "对话 / 长上下文", "ok": bool(sst.get("alive")), "need": "Strata /v1",
         "detail": f'{sst.get("model")} · ctx {sst.get("context")}'},
        {"skill": "模型常驻显存", "ok": bool(sst.get("loaded")), "need": "Strata",
         "detail": "已加载" if sst.get("loaded") else "未加载（首个请求会慢）"},
        {"skill": "原生 tools 调用", "ok": bool(sst.get("tools")), "need": "模型 + 服务端",
         "detail": "不吃 tools 时自动退回意图分类路由"},
        {"skill": "看图（视觉编码）", "ok": bool(sst.get("vision")), "need": "mmproj",
         "detail": "/v1/models 的 input_modalities 含 image"},
        {"skill": "出图服务 ComfyUI", "ok": bool(cst.get("alive")), "need": "ComfyUI",
         "detail": cst.get("endpoint", "") + ("（小艾拉起）" if cst.get("mine") else "")},
        {"skill": "出图权重在位", "ok": unet_ok, "need": "checkpoints/moss",
         "detail": unet.name if unet else "还没配置 ComfyUI 目录"},
        {"skill": "显存交接 API", "ok": bool(sst.get("alive")), "need": "/v1/gpu|load|unload",
         "detail": "让位→出图→取回，自动执行"},
        {"skill": "PPT 交付件", "ok": True, "need": "内置 OOXML", "detail": "零第三方依赖 · 16:9 版式"},
    ]
    return {"rows": rows, "vram": vram_mib(), "passed": sum(1 for r in rows if r["ok"]), "total": len(rows)}


def serve(settings: "Settings | None" = None) -> None:
    s = settings or Settings.load()
    app = App(s)
    host, port = s.get("server.host", "127.0.0.1"), int(s.get("server.port", 8686))
    ThreadingHTTPServer.allow_reuse_address = False    # Windows 上端口撞了要报错，不要悄悄重叠监听
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    url = f"http://{host}:{port}/"
    print(f"小艾 已就位：{url}\n  对话模型 {s.get('llm.base')}   出图 {s.get('comfyui.base')}", flush=True)
    if not app.comfy.configured() or app.llm.strata_root is None:
        print("[cx] 还没配置完整：请在页面的「设置」里选择 Strata / ComfyUI 安装目录（也可编辑 settings.json）", flush=True)
    if s.get("strata_control.auto_start", True) and not app.llm.alive() and app.llm.strata_root is not None:
        # 后台拉起 Strata，不挡住界面就绪；拉起期间用户先发消息也行，chat 里还会再兜底一次
        def boot_strata():
            try:
                r = app.llm.switch_model("", wait_s=int(s.get("strata_control.start_timeout_s", 300)))
                print(f"[cx] Strata 自启动：{'成功' if r.get('ok') else '失败 ' + str(r.get('error'))[:120]}", flush=True)
            except Exception as e:                                               # noqa: BLE001
                print(f"[cx] Strata 自启动异常：{type(e).__name__}: {str(e)[:160]}", flush=True)
        threading.Thread(target=boot_strata, daemon=True).start()
    if s.get("server.open_browser", True):
        import webbrowser
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出。", flush=True)


if __name__ == "__main__":
    serve()
