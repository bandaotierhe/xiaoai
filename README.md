# 小艾 · 本地智能助手

把本机已经装好的 **Strata**（本地大模型服务）和 **ComfyUI**（本地出图）接成一个开箱即用的智能助手：
浏览器里对话、读图、出图、做 PPT、存文档，全部跑在自己的电脑上，**不联网、不上传**。
（Strata 推荐这个：[Strata_Windows（魔搭社区）](https://modelscope.cn/models/windecay/Strata_Windows)）

> 类似豆包的本地版：打开一个网页就能用，数据留在本机；区别是模型和服务都在你自己的 GPU 上。
> 本项目不改动 Strata 与 ComfyUI 的任何文件，只是把它们编排起来。

---

## 功能

| 能力 | 说明 |
|---|---|
| 本地对话 | 走 Strata 的 OpenAI 兼容 `/v1`；模型名、上下文、视觉、tools 能力自动识别；流式输出 + 思考过程折叠 |
| 对话记忆 | 同一对话保留上下文：此前每轮生成过的图片提示词、画幅与交付文件会带回模型，改图/续画沿用同一主体与风格 |
| 本地出图 | ComfyUI + MOSS-Image 默认工作流；也可上传/导入自定义工作流（见下） |
| 看图 | 模型带 mmproj 视觉时，拖入或直接粘贴（Ctrl+V）图片/文件进来问，可反推提示词 |
| 交付件 | 一句话生成 `.pptx`（内置 16:9 版式、零第三方依赖）或 `.md`/文档文件，卡片直接下载 |
| 显存交接 | 单卡显存不够时，出图前把对话模型让位（GPU 休眠或卸载），画完释放 ComfyUI 权重再取回 |
| 模型切换 | 下拉选择 Strata 的模型档案，自动重启引擎并加载 |
| 会话文件 | 右侧可展开的「会话文件」抽屉：缩略图、定位、在资源管理器打开、删除 |
| 出图工作流 | 内置默认 MOSS-Image；可上传 API/界面工作流（自动转换）、从 ComfyUI 用户工作流导入；内置 **ComfyUI 官方模板** 浏览器（含子图自动展开），点「使用」直接切换 |
| 首次运行 | 自动检测 Strata/ComfyUI 目录；找不到时在界面「设置」里浏览选择即可 |
| 资源状态 | 左下角实时显示对话模型 / 出图服务在线状态与显存占用 |

## 前置条件

1. **Windows 10/11**（启动脚本是 `.bat`；其他系统可以手动 `python xiaoai.pyw`）
2. **Python 3.10+**（任意官方 Python 即可，小艾只用标准库，零第三方依赖）
   - 没装 Python 也行：设置好 Strata 目录后，「小艾 启动.bat」会回退使用 Strata 自带的 `runtime\python.exe`（Strata-T8 便携版是 `runtime\python\python.exe`）
3. **已装好的 Strata**：经典版（目录里有 `launch.py`，如 `D:\Strata`）或 **Strata-T8 便携版**（目录里有 `portable.py` 和 `portable-settings.json`，如 `D:\Strata-T8`）均可
4. **已装好的 ComfyUI**：官方版 / 便携包 / 整合包都行（目录里有 `main.py`）
   - 默认工作流按 MOSS-Image 配置（UNETLoader + Qwen3.5 文本编码器 + KSampler + SLG）；如果你的 ComfyUI 没有 MOSS 权重，可用自定义工作流换成自己的模型，或在 `settings.json` 的 `moss.*` 里改权重/参数

## 快速开始

1. 下载或克隆本仓库到任意目录
2. 双击 **`小艾 启动.bat`**（后台运行，自动打开 `http://127.0.0.1:8686/`）
   - `小艾 前台运行.bat`：带控制台窗口，看报错用
   - `小艾 自检.bat`：逐项检查本机环境
3. 首次运行会自动扫描磁盘（及正在运行的进程）寻找 Strata 和 ComfyUI：
   - 找到了：直接可用
   - 没找到：自动弹出「**设置**」，点「浏览…」或「自动检测」选择目录 → 「保存并应用」
4. 开始聊：
   - 「帮我写一份……方案，配一页示意图」
   - 「画一张 16:9 的海报：……」
   - 「把……做成 6 页 PPT」
   - 拖一张图进来问「这张图里有什么」

首次启动会根据 `settings.example.json` 自动生成 `settings.json`（本机配置，已在 `.gitignore` 中忽略）。

## 配置

所有配置都在 `settings.json`；界面左下角「**设置**」可以改最常用的几项（Strata 目录/地址、ComfyUI 目录/地址），保存后立即生效，无需重启。

| 键 | 说明 |
|---|---|
| `server.host` / `server.port` | 默认 `127.0.0.1:8686`；改成 `0.0.0.0` 可给局域网同事/手机连（打开目录、弹目录框这类本机操作仍只允许 127.0.0.1） |
| `server.open_browser` | 启动后是否自动打开浏览器 |
| `strata_control.root` | Strata 安装目录：经典版含 `launch.py`，Strata-T8 便携版含 `portable.py` + `portable-settings.json`；界面「设置」里选择 |
| `strata_control.base` | Strata 服务地址，经典版默认 `http://127.0.0.1:18080`；Strata-T8 会跟随其配置端口（通常是 `8080`）；`llm.base` 会同步为 `<base>/v1` |
| `strata_control.auto_start` | 小艾启动时 Strata 没在跑是否自动拉起 |
| `strata_control.gpu_sleep` | 出图前优先用 `/v1/gpu/sleep` 让位 |
| `strata_control.sleep_fallback_unload` | GPU 休眠失败时自动退回 `/v1/unload`（默认开） |
| `strata_control.sleep_before_draw` / `wake_after_draw` | 出图前让位 / 画完取回 |
| `strata_control.stop_with_app` | 点「关闭小艾后台」时停掉 Strata 进程（关了只卸载模型） |
| `comfyui.root` | ComfyUI 安装目录（整合包根目录或含 `main.py` 的目录） |
| `comfyui.base` | ComfyUI 服务地址，默认 `http://127.0.0.1:8188` |
| `comfyui.python` / `comfyui.main` | 留空自动推导（`python_embeded\python.exe`、`ComfyUI\main.py`、venv 等）；特殊安装可手填 |
| `comfyui.extra_args` | 启动 ComfyUI 时附加的参数 |
| `comfyui.autostart` | ComfyUI 没起来时由小艾拉起（已经在跑就直接复用） |
| `comfyui.stop_with_app` | 点「关闭小艾后台」时停掉配置端口上的 ComfyUI（关了只 `/free` 释放显存） |
| `comfyui.free_vram_after_draw` | 画完让 ComfyUI 释放权重，把显存还给对话模型 |
| `moss.workflow` | 当前出图工作流：`builtin` 或 `file:<文件名>.json`（界面里切换） |
| `moss.workflows_dir` | 自定义工作流目录，默认项目下 `workflows/` |
| `moss.unet` / `moss.clip` / `moss.vae` | MOSS 权重（留空按文件名关键字在 ComfyUI 里自动探测） |
| `moss.steps` / `cfg` / `slg` 等 | 内置工作流的采样参数（40 步、CFG 3.0、SLG 第 22 层等） |
| `ppt.*` | PPT 主题（`xiaoai` / `ink_blue` / `warm_clay`）、落款、页脚、自动配图 |

## 出图工作流（自定义）

默认用内置的固定 MOSS-Image 工作流；在左下角「**出图工作流**」面板里可以换：

- **上传 JSON**：
  - ComfyUI 菜单「导出 (API)」得到的 API 格式，直接可用；
  - 界面保存的 `nodes/links` 工作流也可以直接上传，后端会按 `/object_info` 自动转成 API 格式保存到 `workflows/`
    （含子图 subgraph 或缺失节点的会提示改用 API 导出）
- **从 ComfyUI 导入**：下拉列出 ComfyUI 用户工作流目录（`<ComfyUI>/user/default/workflows/*.json`），一键导入并转换
- **切换/删除**：「使用」写入 `moss.workflow`，下一张图生效
- **参数注入**：
  - 自动从 sampler 的 `positive` / `negative` 连线向上找文本编码节点写入提示词（负面仅在用户明确指定时覆盖）
  - 自动覆盖 `Empty*Latent*` 的宽高；seed 每次随机
  - 占位符：`${prompt}` `${negative}` `${width}` `${height}` `${seed}` `${steps}` `${cfg}`

## 显存交接（单卡怎么共存）

```
出图前：Strata /v1/gpu/sleep （优先，保留会话） → 没生效则 /v1/unload（确认显存真的降了）
出图后：ComfyUI /free（释放权重） → Strata /v1/load 或 /v1/gpu/wake（后台取回）
```

- 分片 / PLE 模型（如 Qwen4 5.1 两分片、Qwen3.8 Flash Next 41 分片）把专家表锁在 RAM 里，
  RAM 不足存显存快照时 GPU 休眠会返回 `error_code=ram`；小艾会立刻识别并改走 `/v1/unload`（约 3 秒释放），取回走 `/v1/load`（约 40 秒）。
- 点左下角「**关闭小艾后台**」：打断当前生成 → 停 ComfyUI → 停 Strata → 确认显存下降 → 退出小艾，并在页面上显示停掉的 PID 与释放的显存。

## 目录结构

```
xiaoai.pyw                 启动入口
小艾 启动.bat / 前台运行.bat / 自检.bat
settings.example.json      配置模板（首次运行拷成 settings.json）
settings.json              本机配置（不入库）
cx/settings.py             配置加载（默认值合并）
cx/discover.py             自动检测 Strata / ComfyUI 目录
cx/server.py               HTTP + SSE + 设置/文件/工作流接口
cx/agent.py                大脑：人设、原生 tools 路由、工具执行
cx/strata.py               Strata 客户端：对话、显存交接、模型切换、启停
cx/comfyui.py              ComfyUI 客户端：启停、权重探测、出图、工作流准备
cx/workflows.py            自定义工作流存储/导入/参数注入
cx/workflow_convert.py     ComfyUI 界面工作流 → API 格式
cx/winproc.py              端口/进程树查询与强杀
cx/pptx.py                 零依赖 OOXML 排版器
cx/webutil.py              最小 HTTP/SSE 客户端
web/                       前端（零框架）
workflows/                 自定义出图工作流（JSON）
profile/小艾.md            人设
data/outputs/<会话>/        所有交付件；data/uploads/ 附件
logs/                      运行日志
tests/e2e.py               端到端验收客户端
selftest.py                自检并写报告
```

## 数据与隐私

- 对话、读图、出图、排版全部在本机；小艾本身不发起任何外网请求
- 对话记录存在浏览器的 localStorage；交付件在 `data/outputs/<会话>/`
- `settings.json`、`data/`、`logs/`、`workflows/*.json` 已在 `.gitignore` 中，不会提交到 Git

## 常见问题

- **自动检测找不到目录**：在「设置」点「浏览…」直接选目录；Strata 经典版目录要含 `launch.py`，Strata-T8 便携版要含 `portable.py`，ComfyUI 目录要含 `main.py`
- **端口被占用**：改 `settings.json` 的 `server.port`；服务地址不是默认的 18080/8188 时在「设置」里改地址
- **Strata 没启动**：聊天时小艾会自动拉起（`strata_control.auto_start`），首次加载模型需要等一会
- **ComfyUI 起不来**：看 `logs/comfyui.log`；也可以自己手动启动 ComfyUI，小艾发现端口在线会直接用
- **出图提示找不到权重/节点**：默认工作流需要 MOSS-Image 权重与 `SkipLayerGuidanceDiTSimple` 等节点；缺了就在「出图工作流」里换成你自己的工作流
- **自定义工作流没识别到提示词节点**：在文本节点里写 `${prompt}` 占位符，或上传 API 格式工作流

## 已知边界

- 等待时间：出图约 40 秒级；模型让位约 3 秒、取回约 40 秒（换回 GPU 休眠可更快，取决于 RAM）
- 单卡串行：Strata 一次只服务一个请求，多人用需要排队或多卡
- 画质受本地模型和显存限制；长串中文渲染仍可能崩字
- 不联网、无 RAG：问实时信息只能回答不知道
- 默认面向 Windows + NVIDIA 单卡场景；Linux/macOS 未做启动脚本适配（但 `python xiaoai.pyw` 本身只依赖标准库）
