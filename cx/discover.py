"""发现本机的 Strata 与 ComfyUI 安装（首次运行自动配置 / 设置面板「自动检测 / 浏览」用）。

只用标准库；扫描范围限制在磁盘根目录往下两层 + 正在运行的进程命令行，避免全盘遍历。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import string
import subprocess
import sys
from pathlib import Path

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_SKIP_TOP = {
    "windows", "$recycle.bin", "system volume information", "programdata", "recovery",
    "perflogs", "users", "node_modules", "$windows.~bt", "msocache", "intel", "amd",
    "nvidia", "config.msi", "documents and settings", "onedrivetemp", "program files",
    "program files (x86)", "windowsapps", "qqpcmgr_recyclebin", "$winreagent", "boot",
    "efi", "temp", "tmp",
}


def _clean_path(v) -> Path | None:
    s = str(v or "").strip().strip('"').strip("'")
    if not s:
        return None
    try:
        return Path(s).expanduser()
    except (OSError, ValueError):
        return None


def inspect_strata(v) -> dict:
    """检查一个目录是不是 Strata 安装目录（看 launch.py / runtime / profiles）。"""
    p = _clean_path(v)
    info = {"path": str(p) if p else "", "ok": False, "launch": False, "python": "",
            "selected": "", "profiles": 0, "errors": []}
    if p is None:
        info["errors"].append("没有填写目录")
        return info
    if not p.is_dir():
        info["errors"].append("目录不存在")
        return info
    launch = p / "launch.py"
    info["launch"] = launch.is_file()
    if not info["launch"]:
        info["errors"].append("目录里没有 launch.py，不像 Strata 安装目录")
    for py in (p / "runtime" / "python.exe", p / "runtime" / "bin" / "python3"):
        if py.is_file():
            info["python"] = str(py)
            break
    try:
        sel = json.loads((p / "selected-model.json").read_text(encoding="utf-8"))
        info["selected"] = str(sel.get("profile") or "")
    except (OSError, ValueError, AttributeError):
        pass
    pdir = p / "profiles"
    if pdir.is_dir():
        info["profiles"] = len(list(pdir.glob("*.json")))
    info["ok"] = bool(info["launch"])
    if info["ok"] and not info["selected"] and info["profiles"]:
        info["note"] = "未选模型档案，启动时自动用第一个"
    return info


def _comfy_python_candidates(p: Path, main: Path) -> list[Path]:
    cands = [
        p / "python_embeded" / "python.exe",
        p / "python_embeded" / "pythonw.exe",
        main.parent.parent / "python_embeded" / "python.exe",
        p / "venv" / "Scripts" / "python.exe",
        p / ".venv" / "Scripts" / "python.exe",
        main.parent / "venv" / "Scripts" / "python.exe",
        main.parent / ".venv" / "Scripts" / "python.exe",
    ]
    if os.name != "nt":
        cands += [p / "venv" / "bin" / "python", p / ".venv" / "bin" / "python",
                  p / "python_embeded" / "bin" / "python3"]
    return cands


def inspect_comfy(v) -> dict:
    """检查一个目录是不是 ComfyUI（官方版 / 便携包 / Mie 整合包均可）。"""
    p = _clean_path(v)
    info = {"path": str(p) if p else "", "ok": False, "main": "", "python": "",
            "layout": "", "errors": []}
    if p is None:
        info["errors"].append("没有填写目录")
        return info
    if not p.is_dir():
        info["errors"].append("目录不存在")
        return info
    mains: list[Path] = []
    for main in (p / "ComfyUI" / "main.py", p / "main.py"):
        if main.is_file() and ((main.parent / "comfy").is_dir() or (main.parent / "folder_paths.py").is_file()
                               or (main.parent / "server.py").is_file()):
            mains.append(main)
    if not mains:
        info["errors"].append("目录里找不到 ComfyUI 的 main.py（应选 ComfyUI 根目录或含 ComfyUI/ 的整合包目录）")
        return info
    main = mains[0]
    py = ""
    for cand in _comfy_python_candidates(p, main):
        if cand.is_file():
            py = str(cand)
            break
    layout = "portable" if "python_embeded" in py else ("venv" if py else "repo")
    info.update(ok=True, main=str(main), python=py, layout=layout)
    if not py:
        info["note"] = "没找到 ComfyUI 专用 Python，启动时用当前 Python（可能需要手动设置 comfyui.python）"
    return info


def looks_like_strata(p: Path) -> bool:
    try:
        return (p / "launch.py").is_file() and ((p / "profiles").is_dir() or (p / "serve").is_dir()
                                                 or (p / "strata.json").is_file())
    except OSError:
        return False


def looks_like_comfy(p: Path) -> bool:
    try:
        for main in (p / "ComfyUI" / "main.py", p / "main.py"):
            if main.is_file() and ((main.parent / "comfy").is_dir() or (main.parent / "folder_paths.py").is_file()
                                   or (main.parent / "server.py").is_file()):
                return True
    except OSError:
        pass
    return False


def _tokenize_cmdline(line: str) -> list[str]:
    return [a or b for a, b in re.findall(r'"([^"]*)"|(\S+)', line or "")]


def _port_from_args(tokens: list[str], default: int | None) -> int | None:
    for i, t in enumerate(tokens):
        tl = t.lower()
        if tl in ("--port", "-p") and i + 1 < len(tokens) and tokens[i + 1].isdigit():
            return int(tokens[i + 1])
        if tl.startswith("--port=") and t.split("=", 1)[1].isdigit():
            return int(t.split("=", 1)[1])
    return default


def _process_command_lines() -> list[str]:
    if os.name != "nt":
        try:
            out = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True, timeout=8).stdout
            return [l for l in out.splitlines() if "launch.py" in l or "main.py" in l]
        except Exception:                                            # noqa: BLE001
            return []
    exe = shutil.which("powershell") or "powershell"
    script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'launch\\.py|main\\.py' } | "
              "ForEach-Object { $_.CommandLine }")
    try:
        out = subprocess.run([exe, "-NoProfile", "-Command", script], capture_output=True, text=True,
                             timeout=15, creationflags=NO_WINDOW, encoding="utf-8", errors="replace").stdout
        return [l.strip() for l in out.splitlines() if l.strip()]
    except Exception:                                                # noqa: BLE001
        return []


def _from_running() -> tuple[list[dict], list[dict]]:
    strata, comfy = [], []
    for line in _process_command_lines():
        tokens = _tokenize_cmdline(line)
        for tok in tokens:
            low = tok.lower().replace("\\", "/")
            if low.endswith("launch.py") and Path(tok).is_file():
                p = Path(tok).resolve().parent
                info = inspect_strata(p)
                if info["ok"]:
                    port = _port_from_args(tokens, 18080)
                    info.update(running=True, port=port, base=f"http://127.0.0.1:{port}")
                    strata.append(info)
            elif low.endswith("main.py") and Path(tok).is_file():
                main = Path(tok).resolve()
                if not ((main.parent / "comfy").is_dir() or (main.parent / "folder_paths.py").is_file()
                        or (main.parent / "server.py").is_file()):
                    continue
                if main.parent.parent.name.lower() == "comfyui" or main.parent.name.lower() == "comfyui":
                    # 选 ComfyUI 根目录（root/ComfyUI/main.py -> root；root/main.py -> root）
                    root = main.parent.parent if main.parent.name.lower() == "comfyui" else main.parent
                else:
                    root = main.parent
                info = inspect_comfy(root)
                if info["ok"]:
                    py_tok = tokens[0] if tokens else ""
                    if py_tok and Path(py_tok).is_file():
                        info["python"] = str(Path(py_tok).resolve())
                    port = _port_from_args(tokens, 8188)
                    info.update(running=True, port=port, base=f"http://127.0.0.1:{port}")
                    comfy.append(info)
    return strata, comfy


def _drive_roots() -> list[Path]:
    roots: list[Path] = []
    if os.name == "nt":
        for ch in string.ascii_uppercase:
            r = Path(f"{ch}:/")
            try:
                if r.is_dir():
                    roots.append(r)
            except OSError:
                pass
    else:
        roots.append(Path("/"))
    return roots


_DEEP_HINTS = (
    "strata", "comfy", "ai", "llm", "model", "sd", "stable", "portable", "tool", "soft",
    "app", "program", "python", "llama", "install",
)


def _scan_disk(what: str) -> list[Path]:
    """扫盘找候选目录：每个盘只往下两层，先扫项目所在的盘，单盘有预算上限。
    what = "all" 时一次扫完 Strata 与 ComfyUI。"""
    project_drive = Path(__file__).resolve().parent.parent.parent
    roots = [project_drive] + [r for r in _drive_roots() if r != project_drive]
    found: list[Path] = []
    seen: set[str] = set()

    def want(kind: str) -> bool:
        return what in ("all", kind)

    def visit(p: Path, depth: int, budget: list[int]):
        key = os.path.normcase(str(p))
        if key in seen or budget[0] <= 0:
            return
        seen.add(key)
        budget[0] -= 1
        try:
            hit = False
            if want("strata") and looks_like_strata(p):
                found.append(p)
                hit = True
            if want("comfy") and not hit and looks_like_comfy(p):
                found.append(p)
                hit = True
            if hit or depth >= 2:
                return
            entries = [c for c in p.iterdir() if c.is_dir()]
        except OSError:
            return
        for c in entries:
            low = c.name.lower()
            if depth == 0 and low in _SKIP_TOP and "strata" not in low and "comfy" not in low:
                continue
            if c.name.startswith(".") or c.name.startswith("$") or c.name.startswith("__"):
                continue
            if depth >= 1:
                # 第二层只往名字像开发/AI 目录的文件夹里看，避免扫全盘
                parent_hint = any(h in p.name.lower() for h in _DEEP_HINTS)
                if not parent_hint and not any(h in low for h in _DEEP_HINTS):
                    continue
            visit(c, depth + 1, budget)

    for r in roots:
        if not r.is_dir():
            continue
        visit(r, 0, [6000])
    return found


def detect_all(what: str = "all") -> dict:
    """返回 {"strata": [info...], "comfy": [info...]}；正在运行的排在前面。"""
    want_strata = what in ("all", "strata")
    want_comfy = what in ("all", "comfy")
    strata: list[dict] = []
    comfy: list[dict] = []
    seen_s: set[str] = set()
    seen_c: set[str] = set()

    def add_s(info: dict):
        key = os.path.normcase(info.get("path") or "")
        if key and key not in seen_s:
            seen_s.add(key)
            strata.append(info)

    def add_c(info: dict):
        key = os.path.normcase(info.get("path") or "")
        if key and key not in seen_c:
            seen_c.add(key)
            comfy.append(info)

    if want_strata or want_comfy:
        run_s, run_c = _from_running()
        if want_strata:
            for i in run_s:
                add_s(i)
        if want_comfy:
            for i in run_c:
                add_c(i)
    for p in _scan_disk(what):
        if want_strata and looks_like_strata(p):
            add_s(inspect_strata(p))
        if want_comfy and looks_like_comfy(p):
            add_c(inspect_comfy(p))
    return {"strata": strata, "comfy": comfy, "python": sys.executable}
