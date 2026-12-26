"""配置：绝对路径全部在这里解析一次，其余模块只用相对语义。

- 本地配置在 settings.json（不入库，.gitignore 已忽略）；
- 首次运行（或设置面板保存）时从 settings.example.json 拷贝一份出来；
- 缺失的键用模板里的默认值补齐，旧版本 settings.json 直接兼容。
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_PATH = ROOT / "settings.json"
EXAMPLE_PATH = ROOT / "settings.example.json"


def _resolve(p: str) -> Path:
    path = Path(p)
    return path if path.is_absolute() else (ROOT / path).resolve()


def deep_merge(base: dict, override: dict) -> dict:
    """override 覆盖 base；两边都是 dict 时递归合并。"""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def default_raw() -> dict:
    """模板默认配置：优先读 settings.example.json，没有就用仓库内置的最小默认。"""
    if EXAMPLE_PATH.is_file():
        return json.loads(EXAMPLE_PATH.read_text(encoding="utf-8-sig"))
    return {
        "brand": {"name": "小艾", "mark": "艾", "tagline": "本地开源模型驱动的企业智能助理", "accent": "#2FB39A"},
        "llm": {"base": "http://127.0.0.1:18080/v1", "api_key": "", "model": "auto",
                "temperature": 0.6, "max_tokens": 4096, "timeout_s": 600},
        "strata_control": {"base": "http://127.0.0.1:18080", "root": "", "auto_start": True,
                           "start_timeout_s": 300, "gpu_sleep": True, "stop_with_app": True,
                           "sleep_fallback_unload": True, "sleep_before_draw": True,
                           "wake_after_draw": True, "wait_after_sleep_s": 3, "wait_after_wake_s": 2},
        "comfyui": {"base": "http://127.0.0.1:8188", "root": "", "python": "", "main": "",
                    "extra_args": ["--windows-standalone-build", "--disable-auto-launch"],
                    "autostart": True, "stop_with_app": True, "start_timeout_s": 300,
                    "free_vram_after_draw": True, "keep_alive": True},
        "moss": {"workflow": "builtin", "workflows_dir": "workflows", "unet": "", "clip": "",
                 "clip_type": "moss_image", "vae": "auto", "vae_candidates": ["flux2-vae_small.safetensors",
                 "flux2HDRVAEWorksWith_fp32.safetensors", "ae.safetensors"],
                 "steps": 40, "cfg": 3.0, "shift": 5.0, "sampler_name": "euler", "scheduler": "simple",
                 "slg": True, "slg_single_layers": "22", "slg_double_layers": "",
                 "slg_start_percent": 0.0, "slg_end_percent": 0.6, "width": 1024, "height": 1024,
                 "negative": "worst quality, bad anatomy, extra fingers, watermark, text artifact, "
                             "jpeg artifact, lowres", "timeout_s": 900},
        "ppt": {"theme": "xiaoai", "company": "小艾", "footer": "小艾 · 本地开源模型生成", "auto_illustrate": True},
        "agent": {"max_tool_rounds": 4, "use_native_tools": True, "vision": True},
        "paths": {"outputs": "data/outputs", "uploads": "data/uploads", "sessions": "data/sessions", "logs": "logs"},
        "server": {"host": "127.0.0.1", "port": 8686, "open_browser": True},
    }


class Settings:
    def __init__(self, raw: dict, path: Path | None = None):
        self.raw = raw
        self._path = Path(path) if path else SETTINGS_PATH
        self.root = ROOT
        for key, value in (raw.get("paths") or {}).items():
            setattr(self, key, _resolve(value))
            self.mkdir(getattr(self, key))
        self.web = ROOT / "web"
        self.profile_prompt = self._find_profile()

    def _find_profile(self) -> Path:
        """人设文件：profile/<品牌名>.md 优先，带旧文件名兜底。"""
        for candidate in (self.name, "小艾"):
            p = ROOT / "profile" / f"{candidate}.md"
            if p.is_file():
                return p
        return ROOT / "profile" / f"{self.name}.md"

    @staticmethod
    def mkdir(p: Path) -> None:
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        env_path = os.environ.get("XIAOAI_SETTINGS")
        p = Path(path) if path else (Path(env_path) if env_path else SETTINGS_PATH)
        defaults = default_raw()
        created = False
        if p.is_file():
            raw = deep_merge(defaults, json.loads(p.read_text(encoding="utf-8-sig")))
        else:
            raw = defaults
            created = True
        s = cls(raw, p)
        if created:
            try:
                s.save()
            except OSError:
                pass
        return s

    def reload(self) -> None:
        self.__init__(deep_merge(default_raw(), json.loads(self._path.read_text(encoding="utf-8-sig"))), self._path)

    # 常用取值
    def get(self, dotted: str, default=None):
        node = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def set(self, dotted: str, value) -> None:
        """按点号路径改一个值（父级不存在时补 dict），调用方要自己 save()。"""
        parts = dotted.split(".")
        node = self.raw
        for part in parts[:-1]:
            nxt = node.get(part)
            if not isinstance(nxt, dict):
                nxt = {}
                node[part] = nxt
            node = nxt
        node[parts[-1]] = value

    def save(self, path: Path | None = None) -> None:
        p = Path(path) if path else self._path
        p.write_text(json.dumps(self.raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @property
    def name(self) -> str:
        return self.get("brand.name", "小艾")

    def rel(self, p) -> str:
        try:
            return str(Path(p).resolve().relative_to(self.root))
        except (OSError, ValueError):
            return str(p)


settings = Settings.load()
