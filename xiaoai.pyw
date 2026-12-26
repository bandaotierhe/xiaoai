"""小艾启动入口（双击 bat、开机自启都用它）。"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cx.server import serve                        # noqa: E402

if __name__ == "__main__":
    try:
        serve()
    except OSError as e:
        msg = "启动失败：" + str(e) + " —— 端口可能被占用，改 settings.json 里的 server.port。"
        print(msg, file=sys.stderr)
        raise SystemExit(1)
