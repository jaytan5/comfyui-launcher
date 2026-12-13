<div align="center">

<img src="static/launcher-icon.png" alt="Comfy Neon Launcher Icon" width="84" height="84" />

# Comfy / 霓虹赛博启动器

**零侵入、本地优先的 ComfyUI Windows 原生桌面启动器与创作工作台**

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0b0e12?style=flat-square&logo=windows&logoColor=bffd65)](#-快速开始)
[![Runtime](https://img.shields.io/badge/Shell-Edge%20WebView2%20%2F%20pywebview-141a21?style=flat-square&logo=microsoftedge&logoColor=bffd65)](#-系统架构)
[![Python](https://img.shields.io/badge/Python-3.10%2B-141a21?style=flat-square&logo=python&logoColor=bffd65)](#依赖隔离与安装)
[![Local First](https://img.shields.io/badge/Privacy-Local%20First%20·%20Zero%20Patch-1f2d1a?style=flat-square&labelColor=0b0e12&color=bffd65)](#-安全与隔离设计)

[界面总览](#-界面与功能巡礼) · [内置工作台](#1-控制中心与内置工作台) · [手机 Wi-Fi 预览](#3-手机-wi-fi-局域网预览-output) · [系统架构](#-系统架构) · [快速开始](#-快速开始) · [安全设计](#-安全与隔离设计)

<br />

<img src="docs/images/control-center.png" alt="Comfy 霓虹赛博启动器控制中心主界面" width="100%" />

</div>

---

## ✨ 为什么做这个启动器

日常使用 ComfyUI 时，经常需要在命令行黑框、浏览器标签页、资源管理器、GPU 监控与环境排错之间来回切换。**Comfy / 霓虹赛博启动器**将这一整套工作流收敛到一个轻量级的 Windows 原生桌面窗口中，同时坚持两个核心原则：

- **零侵入 ComfyUI**：不修改 ComfyUI 任何核心代码，桌面依赖（`pywebview` / `pythonnet`）全部隔离在 `vendor/desktop`，绝不污染 ComfyUI 的 `site-packages`。
- **本地优先与安全可控**：管理接口仅绑定 `127.0.0.1`，所有写操作均校验本机 `Host`、`Origin` 与随机启动令牌；停服、更新节点、环境修复和退出应用均内置保护机制，避免误操作打断生成或破坏 CUDA 环境。

| 核心能力 | 说明 |
| :--- | :--- |
| 🖥️ **原生桌面窗口** | 基于系统自带 Edge WebView2，默认 `1440×810`（16:9）按显示器 DPI 自动物理像素居中；保留大图右键复制/另存为及 ComfyUI 原生画布菜单 |
| 🎨 **持久化内置工作台** | 切回控制中心或终端时保留已打开的节点画布；推理卡顿时自动进入「正在确认连接」状态，不误刷或遮挡画布 |
| 💻 **双模内置终端** | 实时追踪 `ComfyUI 输出` 日志 + 持久 `PowerShell` 会话（支持中文、多行输入、变量与目录保留、历史命令） |
| 📱 **手机 Wi-Fi 看图** | 内置轻量级只读局域网图库（默认 `:8191`），无需访问码、原文件直读不生缓存、保留 PNG 工作流元数据 |
| 📦 **模型 & 节点维护** | 分类检索/导入/安全重命名本地模型；Git 自定义节点支持远程提交预览、快进更新与一键回退 |
| 📊 **显卡监控 & 环境修复** | `nvidia-smi` 每 2 秒采样显存/负载/温度/功耗曲线；两段式依赖修复锁定 `torch`/`CUDA`/`nvidia-*` 基础组件 |
| 🛡️ **防误关退出保护** | `×` / `Alt+F4` / 系统菜单统一二次确认，按需有序停止工作台、终端子进程树和局域网监听，失败保留窗口可重试 |

---

## 🖼️ 界面与功能巡礼

### 1. 控制中心与内置工作台

左侧采用清晰的三大一级界面导航：**控制中心、工作台、终端**。切换到「工作台」或「终端」时自动收起管理子菜单，把更多屏幕留给节点编排与日志输出。

- **无缝切换不丢画布**：内置工作台持久承载 ComfyUI 节点界面，支持顶部一键返回控制中心、刷新界面或切换屏幕全屏（`Esc` 退出）。
- **抗假死状态机**：当 ComfyUI 正在加载大模型或重度推理导致状态查询短时超时时，顶部状态显示「正在确认连接」并继续保留当前画布；仅在服务真正停止或进程更换时才重新连接。
- **支持多运行环境**：默认沿用原有 Python 与 `--lowvram`，可在设置中按需切换独立的 H3 CUDA 13.0 覆盖环境。

<p align="center">
  <img src="docs/images/workspace-bar.png" alt="内置 ComfyUI 工作台顶栏与队列状态" width="100%" />
  <br />
  <sub>内置 ComfyUI 工作台：保留左侧一级导航与顶部实时队列状态条，支持全屏专注模式</sub>
</p>

---

### 2. 内置双模终端（ComfyUI 日志 + PowerShell）

终端界面提供两个独立标签页，兼顾引擎排错与命令行操作：

- **ComfyUI 输出**：每秒同步实时日志，可直接启停 ComfyUI，支持自动滚动、复制输出、清空当前显示（不删除本地日志文件）及打开日志目录。
- **PowerShell 会话**：初始工作目录自动定位到当前 ComfyUI 根目录，并优先注入对应 Python 路径；支持中文、多行命令（`Shift+Enter` 换行，`Enter` 执行）、`↑`/`↓` 历史命令与状态持久化；关闭终端会干净清理其完整子进程树，不影响 ComfyUI 服务运行。

<p align="center">
  <img src="docs/images/terminal.png" alt="内置 PowerShell 终端与实时输出界面" width="100%" />
</p>

---

### 3. 手机 Wi-Fi 局域网预览 `output`

无需第三方网盘或额外图库程序，启动器内置了只读的局域网图片浏览服务（共用同一后台进程，ComfyUI 停止生成后仍可继续浏览）：

1. 在 **控制中心 → 手机预览** 选择电脑当前 Wi-Fi 对应的 IPv4 地址，点击「开启手机预览」。
2. 手机连接同一局域网，浏览器打开显示的 `http://<局域网IP>:8191/` 即可直接浏览，无需登录或访问码。
3. 支持 `output` 及其子目录中的 `PNG / JPG / WebP / GIF / AVIF` 图片，按修改时间倒序展示，支持文件名搜索、文件夹筛选、大图左右滑动及保存原图。
4. Windows 后台通过原生 `ReadDirectoryChangesW` 监听目录变动，无变化时直接复用内存索引；原文件直读流式传输，**不转码、不写磁盘缩略图缓存、不占用 GPU**，完整保留 PNG 中的 ComfyUI 工作流元数据。

<table>
  <tr>
    <td width="68%" valign="top">
      <img src="docs/images/phone-preview.png" alt="启动器内手机预览管理界面" width="100%" />
      <p align="center"><sub>电脑端管理界面：选择网卡、开关局域网监听与内置预览</sub></p>
    </td>
    <td width="32%" valign="top">
      <img src="docs/images/phone-gallery-mobile.png" alt="手机端浏览器查看 output 图片界面" width="100%" />
      <p align="center"><sub>手机浏览器实机布局：双列浏览、筛选与原图下载</sub></p>
    </td>
  </tr>
</table>

---

### 4. 模型仓库 & 自定义节点维护

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/images/models.png" alt="模型仓库管理页面" width="100%" />
      <p align="center"><b>模型仓库</b><br /><sub>扫描 <code>models/</code> 全部分类，支持搜索筛选、资源管理器定位、原子复制导入（保留源文件防覆盖）及停服安全重命名</sub></p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/images/nodes.png" alt="自定义节点更新与回退页面" width="100%" />
      <p align="center"><b>节点更新与回退</b><br /><sub>支持 Git 节点检查远程更新、审阅待合入提交列表、仅快进（<code>--ff-only</code>）更新与回退至上次版本；存在本地修改或分叉时自动拦截保护</sub></p>
    </td>
  </tr>
</table>

---

### 5. GPU 实时监控 & 双阶段环境修复

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/images/gpu-monitor.png" alt="GPU 实时显存与算力监控页面" width="100%" />
      <p align="center"><b>GPU 实时监控</b><br /><sub>通过 <code>nvidia-smi</code> 每 2 秒采集总显存、实时占用、核心温度、负载率与功耗，绘制最近 60 次采样的动态趋势图</sub></p>
    </td>
    <td width="50%" valign="top">
      <img src="docs/images/environment.png" alt="Python 与 CUDA 运行环境检测页面" width="100%" />
      <p align="center"><b>运行环境诊断与修复</b><br /><sub>检测 Python、PyTorch、CUDA、核心 <code>requirements.txt</code> 与 <code>pip check</code>；自动修复分为「干跑解析方案」与「确认精确安装」两步，严格锁定 GPU 与二进制基础包并提前备份依赖清单</sub></p>
    </td>
  </tr>
</table>

---

### 6. 防误关原生安全退出

点击窗口右上角 **×**、按 **Alt+F4**、选择系统窗口关闭菜单，或点击左下角「关闭启动器」，都会先弹出统一的关闭确认提示：

- **取消**：保留窗口、已打开的工作台画布和终端会话。
- **确定关闭**：按顺序安全终止已验证的 ComfyUI 进程、结束 PowerShell 子进程树、关闭手机预览局域网监听并退出后台。
- **异常处理**：正在执行依赖安装、节点更新或模型导入时，会提示等待完成；若无法安全识别外部服务进程或清理失败，将保留窗口供检查与重试。

<p align="center">
  <img src="docs/images/exit-confirm.png" alt="启动器安全退出确认弹窗" width="82%" />
</p>

---

## 🏗️ 系统架构

启动器采用单进程本地服务 + 独立桌面窗口宿主进程的分层架构，各模块职责解耦、数据落盘集中在 `data/` 目录：

```mermaid
flowchart LR
    Entry["快捷方式 / CLI 入口"] --> Core["launcher.py (:8190)<br/>HTTP 控制平面 & 任务调度"]
    Core -->|"单实例拉起 / 激活"| Host["desktop_host.py<br/>pywebview (Edge WebView2)"]
    Host -->|"高 DPI 物理像素居中"| Win["desktop_window.py<br/>Win32 窗口管理"]
    Host -->|"本地渲染 + 关闭确认"| UI["static/<br/>控制中心 · 工作台 · 终端"]
    UI -->|"持久化 iframe"| Comfy["ComfyUI 服务 (:8189)"]
    Core -->|"进程托管与五重归属校验"| Comfy
    Core -->|"内置线程"| Term["terminal_session.py<br/>持久 PowerShell 会话"]
    Core -->|"内置线程 (:8191)"| Gallery["output_gallery.py<br/>只读图库 & ReadDirectoryChangesW"]
    Gallery -->|"LAN 仅限选定子网"| Phone["手机浏览器<br/>仅浏览与下载原图"]
```

### 网络端口与访问边界

| 服务模块 | 默认监听地址与端口 | 访问范围 | 权限边界 |
| :--- | :--- | :--- | :--- |
| **启动器控制平面** | `127.0.0.1:8190` | 仅本机 | 管理接口，校验 `Host` / `Origin` / 随机 `X-Launcher-Token` |
| **ComfyUI 引擎** | `127.0.0.1:8189` | 仅本机 | 仅通过工作台内嵌或本机访问，启动附加 `--disable-auto-launch` |
| **手机图片预览** | `127.0.0.1:8191`（内置）<br/>`<所选网卡 IPv4>:8191`（开启分享后） | 仅限选定网卡所在的 IPv4 子网 | **纯只读图片流与原图下载**；无生成、无删除、无终端、无管理写接口 |

---

## 🚀 快速开始

### 环境要求

- **操作系统**：Windows 10 / 11（需在当前正常 Windows 用户会话中运行，系统已内置 Edge WebView2 运行时）
- **Python**：3.10+（可直接复用 ComfyUI 自带的 Python 环境，需已安装 `psutil`）
- **可选工具**：`nvidia-smi`（用于显卡监控）、`git`（用于自定义节点检查更新与回退）

### 依赖隔离与安装

桌面窗口组件固定版本记录在 [`requirements-desktop.txt`](requirements-desktop.txt)，**仅安装至 `vendor/desktop/` 目录，不改动 ComfyUI 的全局或虚拟环境依赖**：

```powershell
python -m pip install --target vendor/desktop -r requirements-desktop.txt
```

### 启动方式

#### 1. 桌面快捷方式（推荐）

执行脚本在上一级工作区自动生成带绿色 `C` 图标的「ComfyUI 启动器.lnk」：

```powershell
powershell -ExecutionPolicy Bypass -File .\create_shortcut.ps1
```

双击快捷方式即可打开原生桌面窗口；若启动器已在运行，再次打开会自动唤起已有窗口并保留工作台画布。

#### 2. 命令行运行与调试

```powershell
# 启动原生桌面应用（默认监听 127.0.0.1:8190）
python launcher.py

# 启动后直接定位到指定页面（支持 home / editor / terminal / gallery）
python launcher.py --page gallery

# 仅启动后台服务，不打开桌面窗口（适合浏览器调试）
python launcher.py --no-browser

# 指定自定义管理端口
python launcher.py --port 8190
```

> **提示**：开启手机 Wi-Fi 预览时，请确保 Windows 防火墙允许所选局域网接口接收 `TCP 8191` 入站连接，且路由器未开启「AP 隔离 / 访客网络隔离」。

---

## 🔒 安全与隔离设计

- **进程归属验证**：受托管进程通过 `PID + create_time + cmdline` 精确追踪；外部拉起的 ComfyUI 仅在监听端口、Python 路径、工作目录、入口脚本和 `--port` 全部匹配当前配置时才开放停止按钮。
- **路径穿越与原子写入防护**：模型、节点和图库路径全部经由 `resolve()` + `is_relative_to()` 校验；模型导入先校验磁盘余量，采用独占创建 `.launcher-part` 临时文件写入完成后再原子重命名。
- **保护核心 AI 依赖**：自动修复前校验方案中所有包名，明确禁止自动变更 `torch`、`torchvision`、`torchaudio`、`triton`、`xformers`、`numpy`、`comfy-kitchen`、`comfy-aimdo` 及任意 `nvidia-*` 组件。
- **严格内容安全策略（CSP）**：本机页面限制 `script-src 'self'`、`object-src 'none'` 与 `frame-ancestors 'none'`，仅放行配置的 ComfyUI 地址与本机图库地址嵌入。
- **离线可用**：界面、监控、模型管理与手机预览均无需联网；仅在主动点击节点检查/更新或依赖解析安装时才会访问远程 Git 或包索引。

---

## 📁 项目结构

```text
launcher/
├── launcher.py                # 核心本地 HTTP 服务、进程/模型/节点/GPU/环境管理
├── desktop_host.py            # pywebview / Edge WebView2 桌面窗口宿主与关闭拦截
├── desktop_window.py          # Win32 高 DPI 窗口尺寸计算与居中适配
├── terminal_session.py        # 持久化 PowerShell 命令会话管理
├── output_gallery.py          # 内置只读局域网图库服务与 Windows 目录变更监听
├── requirements-desktop.txt   # 隔离安装到 vendor/desktop/ 的桌面组件版本锁定
├── create_shortcut.ps1        # Windows 桌面快捷方式生成脚本
├── make_icon.py               # 应用图标（.ico / .png）生成脚本
├── static/                    # 零构建原生前端（控制中心、工作台、终端、手机图库）
│   ├── index.html / app.js / style.css
│   ├── gallery/               # 手机浏览前端页面
│   └── vendor/                # 本地 Lucide 图标库及许可文件
├── docs/images/               # README 文档配图资源
├── tests/                     # Python 单元测试与前端状态机测试
└── data/                      # 运行时配置、日志与 WebView 本地数据（Git 已忽略）
```

### 运行时文件（`data/` 目录）

| 文件 / 目录 | 用途 |
| :--- | :--- |
| `data/config.json` | 启动器设置（ComfyUI 目录、Python 路径、端口、启动模式等） |
| `data/gallery-settings.json` | 手机预览开关与所选网卡地址 |
| `data/comfyui.log` / `data/launcher.log` | ComfyUI 引擎输出与启动器服务日志 |
| `data/operations.log` / `data/desktop-host.log` | 操作审计日志与桌面窗口宿主日志 |
| `data/node-backups/` | 节点更新前的提交记录（用于一键回退） |
| `data/repair-plans/` | 环境修复前的 `pip freeze` 清单与解析报告 |
| `data/webview/` | Edge WebView2 持久化本地存储目录 |

---

## 🧪 运行测试

项目内置 Python 与 Node 单元测试，验证路径防护、进程归属、关闭退出链路、局域网子网隔离、PowerShell 会话及工作台防抖状态机：

```powershell
# 运行全部 Python 单元测试（43 项）
python -m unittest discover -s tests -p "test_*.py" -v

# 运行前端状态机与图库轮询单元测试（13 项，需 Node.js 18+）
node --test tests/test_workspace.cjs tests/test_gallery.cjs
```

---

## 📄 开源许可与致谢

- 界面图标采用 [Lucide Icons](https://lucide.dev/)，许可声明详见 [`static/vendor/LUCIDE-LICENSE.txt`](static/vendor/LUCIDE-LICENSE.txt)。
- 面向本地 AI 创作工作流打造，配合 [ComfyUI](https://github.com/comfyanonymous/ComfyUI) 使用。
