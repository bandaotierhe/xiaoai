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


def _read_json_dict(path: Path) -> dict | None:
    """读 JSON 对象；不存在/坏文件/不是对象都返回 None。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def is_portable_strata(p: Path) -> bool:
    """是不是 Strata-T8 便携版目录（portable.py + portable-settings.json）。"""
    try:
        return (p / "portable.py").is_file() and (p / "portable-settings.json").is_file()
    except OSError:
        return False


def portable_model_configs(p: Path) -> list[dict]:
    """Strata-T8 已装模型：根目录下每个可运行的 strata-*.json 一份运行配置。"""
    rows: list[dict] = []
    try:
        cfgs = sorted(p.glob("strata-*.json"))
    except OSError:
        return rows
    for cfg in cfgs:
        if cfg.name.endswith(".shared-settings.json"):
            continue
        data = _read_json_dict(cfg)
        if not data or not isinstance(data.get("args"), list) or not data.get("args"):
            continue
        mid = str(data.get("model_name") or cfg.stem).strip() or cfg.stem
        rows.append({"id": mid, "title": mid, "file": cfg.name, "state": "就绪"})
    return rows


def portable_state(p: Path) -> dict:
    """Strata-T8 当前状态：选中的运行配置（strata-*.json）、模型 id、配置端口。"""
    state = _read_json_dict(p / "portable-settings.json") or {}
    name = str(state.get("portable_config") or "").strip()
    valid = (name.startswith("strata-") and name.endswith(".json") and "/" not in name
             and "\\" not in name and ":" not in name)
    cfgs = portable_model_configs(p)
    if not valid or not (p / name).is_file():
        name = cfgs[0]["file"] if cfgs else ""
    if not name:
        return {"config": "", "model": "", "port": 8080}
    cfg = _read_json_dict(p / name) or {}
    model = str(cfg.get("model_name") or Path(name).stem)
    port = cfg.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        port = 8080
    return {"config": name, "model": model, "port": port}


def inspect_strata(v) -> dict:
    r"""检查一个目录是不是 Strata 安装目录。

    同时兼容两种布局：
    - 经典版：launch.py + profiles/ + selected-model.json（如 D:\Strata）
    - Strata-T8 便携版：portable.py + portable-settings.json + runtime/python/python.exe
    """
    p = _clean_path(v)
    info = {"path": str(p) if p else "", "ok": False, "launch": False, "python": "",
            "selected": "", "profiles": 0, "errors": [], "layout": "", "launcher": ""}
    if p is None:
        info["errors"].append("没有填写目录")
        return info
    if not p.is_dir():
        info["errors"].append("目录不存在")
        return info
    portable = is_portable_strata(p)
    classic = (p / "launch.py").is_file()
    info["layout"] = "portable" if portable else ("classic" if classic else "")
    info["launcher"] = "portable.py" if portable else ("launch.py" if classic else "")
    info["launch"] = bool(portable or classic)
    if not info["launch"]:
        info["errors"].append("目录里没有 launch.py 或 portable.py，不像 Strata 安装目录")
    py_rels = (("runtime", "python", "python.exe"), ("runtime", "python.exe"),
               ("runtime", "python", "python3"), ("runtime", "bin", "python3"))
    for rel in py_rels:
        py = p.joinpath(*rel)
        if py.is_file():
            info["python"] = str(py)
            break
    if portable:
        info["ok"] = bool(info["launch"])
        st = portable_state(p)
        info["selected"] = st["model"]
        info["profiles"] = len(portable_model_configs(p))
        info["config"] = st["config"]
        info["port"] = st["port"]
        if info["ok"] and not info["config"]:
            info["ok"] = False
            info["errors"].append("Strata-T8 目录里没有模型运行配置（strata-*.json），请先用它自己的界面导入模型")
        elif not info["python"]:
            info["note"] = "没找到 Strata-T8 自带的 runtime Python（runtime\\python\\python.exe）"
    else:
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
        if is_portable_strata(p):
            return True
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
            return [l for l in out.splitlines()
                    if "launch.py" in l or "portable.py" in l or "serve/server.py" in l
                    or "portable_modern_server.py" in l or "main.py" in l]
        except Exception:                                            # noqa: BLE001
            return []
    exe = shutil.which("powershell") or "powershell"
    script = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'launch\\.py|portable\\.py|"
              "serve[\\\\/]server\\.py|portable_modern_server\\.py|main\\.py' } | "
              "ForEach-Object { $_.CommandLine }")
    try:
        out = subprocess.run([exe, "-NoProfile", "-Command", script], capture_output=True, text=True,
                             timeout=15, creationflags=NO_WINDOW, encoding="utf-8", errors="replace").stdout
        return [l.strip() for l in out.splitlines() if l.strip()]
    except Exception:                                                # noqa: BLE001
        return []


def _launcher_root(tokens: list[str], idx: int, tok: str) -> Path | None:
    """从 launcher 参数定位 Strata 根目录；相对路径时按解释器位置反推。"""
    as_path = Path(tok)
    if as_path.is_file():
        return as_path.resolve().parent
    for t in tokens[:idx]:
        low = t.lower().replace("\\", "/")
        if not low.endswith(("python.exe", "pythonw.exe", "/python", "/python3")):
            continue
        exe = Path(t)
        if not exe.is_file():
            continue
        rp = exe.resolve()
        if rp.parent.name.lower() == "python" and rp.parent.parent.name.lower() == "runtime":
            return rp.parent.parent.parent
        if rp.parent.name.lower() == "runtime":
            return rp.parent.parent
    return None


def _comfy_main_from_running(tokens: list[str], tok: str) -> Path | None:
    """从进程命令行定位 ComfyUI 的 main.py。

    很多整合包（如 Mie 的 NB 启动器）用相对路径 `main.py` 启动（工作目录是 ComfyUI 目录），
    xiaoai 的当前目录里找不到它，需要按解释器位置反推安装目录。
    """
    try:
        direct = Path(tok)
        if direct.is_file():
            return direct.resolve()
    except OSError:
        pass
    for t in tokens:
        low = t.lower().replace("\\", "/")
        if not low.endswith(("python.exe", "pythonw.exe", "/python", "/python3")):
            continue
        exe = Path(t)
        try:
            if not exe.is_file():
                continue
            base = exe.resolve().parent
        except OSError:
            continue
        cands: list[Path] = []
        if base.name.lower() in ("python_embeded", "venv", ".venv"):
            root = base.parent
            cands += [root / "ComfyUI" / "main.py", root / "main.py"]
        cands += [base / "main.py", base / "ComfyUI" / "main.py",
                  base.parent / "ComfyUI" / "main.py", base.parent / "main.py"]
        for cand in cands:
            try:
                if cand.is_file():
                    return cand.resolve()
            except OSError:
                continue
    return None


def _from_running() -> tuple[list[dict], list[dict]]:
    strata, comfy = [], []
    for line in _process_command_lines():
        tokens = _tokenize_cmdline(line)
        for i, tok in enumerate(tokens):
            low = tok.lower().replace("\\", "/")
            if low.endswith("portable.py"):
                action = tokens[i + 1].lower() if i + 1 < len(tokens) and not tokens[i + 1].startswith("-") else "start"
                if action != "start":                    # settings 等辅助命令不是模型服务
                    continue
                root = _launcher_root(tokens, i, tok)
                if root is None:
                    continue
                info = inspect_strata(root)
                if info["ok"]:
                    port = _port_from_args(tokens, int(info.get("port") or 8080))
                    info.update(running=True, port=port, base=f"http://127.0.0.1:{port}")
                    strata.append(info)
            elif low.endswith("launch.py"):
                root = _launcher_root(tokens, i, tok)
                if root is None:
                    continue
                info = inspect_strata(root)
                if info["ok"]:
                    port = _port_from_args(tokens, 18080)
                    info.update(running=True, port=port, base=f"http://127.0.0.1:{port}")
                    strata.append(info)
            elif low.endswith(("serve/server.py", "portable_modern_server.py")):
                ctx_path = Path(tok)
                if not ctx_path.is_file():
                    continue
                root = ctx_path.resolve().parents[1]
                info = inspect_strata(root)
                if info["ok"]:
                    port = _port_from_args(tokens, int(info.get("port") or (8080 if info.get("layout") == "portable" else 18080)))
                    info.update(running=True, port=port, base=f"http://127.0.0.1:{port}")
                    strata.append(info)
            elif low.endswith("main.py"):
                main = _comfy_main_from_running(tokens, tok)
                if main is None:
                    continue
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


def running_comfy() -> list[dict]:
    """只扫描正在运行的 ComfyUI 进程，返回其有效目录、端口与 base 地址（不扫盘）。"""
    try:
        return _from_running()[1]
    except Exception:                                                # noqa: BLE001
        return []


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
