"""Windows 进程/端口小工具（只用标准库）：找监听端口的 PID、强杀进程树、确认退出。"""
from __future__ import annotations

import subprocess
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(args, timeout: float = 20):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          creationflags=NO_WINDOW, encoding="utf-8", errors="replace")


def listening_pids(port: int) -> list[int]:
    """本机正在监听 port 的进程 PID 列表。"""
    try:
        out = _run(["netstat", "-ano", "-p", "TCP"], timeout=10).stdout
    except Exception:                                            # noqa: BLE001
        return []
    pids: list[int] = []
    suffix = f":{int(port)}"
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local, remote, state, pid_s = parts[1], parts[2], parts[3].upper(), parts[4]
        if not local.endswith(suffix) or state != "LISTENING" or not pid_s.isdigit():
            continue
        pid = int(pid_s)
        if pid not in pids:
            pids.append(pid)
    return pids


def pid_alive(pid: int) -> bool:
    try:
        out = _run(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"], timeout=10).stdout
    except Exception:                                            # noqa: BLE001
        return False
    low = out.lower()
    return str(int(pid)) in out and "no tasks" not in low and "没有运行的任务" not in out


def kill_pid_tree(pid: int, wait_s: float = 5.0) -> dict:
    """taskkill /T /F 杀掉进程及子进程，并确认它真的走了。"""
    pid = int(pid)
    if pid <= 0:
        return {"pid": pid, "ok": False, "error": "invalid pid"}
    err = ""
    try:
        r = _run(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=25)
        if r.returncode != 0 and pid_alive(pid):
            err = (r.stderr or r.stdout or "").strip()[:200]
    except Exception as e:                                       # noqa: BLE001
        err = str(e)[:200]
    deadline = time.time() + max(0.5, wait_s)
    while pid_alive(pid) and time.time() < deadline:
        time.sleep(0.25)
    alive = pid_alive(pid)
    return {"pid": pid, "ok": not alive, "error": "" if not alive else (err or "进程仍在运行")}


def kill_port(port: int, wait_s: float = 6.0) -> dict:
    """杀掉监听指定端口的进程树，并确认端口没人再监听。"""
    pids = listening_pids(port)
    results = [kill_pid_tree(p) for p in pids]
    deadline = time.time() + max(0.5, wait_s)
    while listening_pids(port) and time.time() < deadline:
        time.sleep(0.3)
    left = listening_pids(port)
    return {"port": int(port), "killed": [r for r in results if r["ok"]],
            "failed": [r for r in results if not r["ok"]], "remaining": left,
            "ok": not left}
