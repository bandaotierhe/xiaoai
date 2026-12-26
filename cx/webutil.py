"""最小 HTTP 客户端（只用标准库）：JSON 请求 + OpenAI 风格 SSE 流解析。"""
from __future__ import annotations

import json
import urllib.error
import urllib.request


class HttpError(RuntimeError):
    def __init__(self, status, body, url):
        self.status, self.body, self.url = status, body, url
        super().__init__(f"HTTP {status} {url}: {str(body)[:400]}")


def _request(method, url, payload=None, headers=None, timeout=60.0):
    data = None
    hdr = {"Accept": "application/json", **(headers or {})}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdr.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdr, method=method)
    return urllib.request.urlopen(req, timeout=timeout)


def get_json(url, headers=None, timeout=20.0):
    try:
        with _request("GET", url, None, headers, timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", "replace")[:400], url) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise HttpError(0, str(e), url) from None


def post_json(url, payload=None, headers=None, timeout=120.0):
    try:
        with _request("POST", url, payload, headers, timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return json.loads(raw or "{}")
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", "replace")[:400], url) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise HttpError(0, str(e), url) from None


def open_stream(url, payload, headers=None, timeout=900.0):
    """打开一个流式响应，返回可 read() 的对象（调用方负责关闭）。"""
    return _request("POST", url, payload, {"Accept": "text/event-stream", **(headers or {})}, timeout)


def iter_sse_json(resp):
    """把 `data: {...}` 逐条解析成 dict；[DONE] 结束。"""
    buf = b""
    while True:
        chunk = resp.readline()
        if not chunk:
            break
        buf += chunk
        if chunk.strip() in (b"", b"data: [DONE]", b"data:[DONE]"):
            if buf.strip():
                for line in buf.splitlines():
                    obj = _one(line)
                    if obj is not None:
                        yield obj
            buf = b""
            continue


def _one(line: bytes):
    line = line.strip()
    if not line.startswith(b"data:"):
        return None
    body = line[5:].strip()
    if body == b"[DONE]":
        return None
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return None


def download(url, dest, headers=None, timeout=120.0):
    from pathlib import Path

    try:
        with _request("GET", url, None, headers, timeout) as r:
            blob = r.read()
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, e.read().decode("utf-8", "replace")[:200], url) from None
    p = Path(dest)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(blob)
    return p
