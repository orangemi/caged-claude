# 设计：让笼子里的 Claude 使用宿主的浏览器和桌面

状态：**第 5 节（宿主浏览器）已实现**，用法见 [让 Claude 操作浏览器](browser-tools.md)；第 6–7 节（桌面控制、应用接口）仍是设计，待后续实现。讨论见 PR #31 及其 review。

## 1. 目标

笼子里的 Claude 除了操作笼子里的 Chromium，还需要：

1. **操作宿主上用户自己的 Chrome**：用用户已登录的账号；笼子里的浏览器在部分网站上加载或渲染不正常（例如 today.ai 截图全白）。
2. **操作宿主桌面上的应用程序**：截屏、鼠标、键盘，例如 Blender。
3. **优先使用应用自己的接口**：有脚本接口的应用（Blender 的 Python）不靠点界面。

## 2. 原则

- **宿主除 Docker 外不新增依赖。** 核心功能只依赖 Docker。宿主桥本身已经要求宿主有 `python3` 和 `sshd`（可选功能），这里不再增加 Node.js、Python 包或其他运行时。宿主上需要的小程序，像拨号器（`dialer/`）一样在 Docker 里编译好再放到宿主，用户不装工具链。
- **控制层放在笼子里。** 笼子里已经有 Python 和 Node，策略（白名单、确认、日志）和 Playwright 都在笼子里运行；宿主只执行最薄的几个原语。这样宿主上不会运行一个“能执行任意代码的服务”。
- **默认关闭，显式开启。** 每类能力在 `config/app.yaml` 里单独开关；默认只有笼子里的浏览器。
- **用户看得见、能叫停。** 操作发生在用户的屏幕上；每个会话第一次控制前需要用户同意；有一键停止的方式。
- **策略按能力区分。** 浏览器可以限定成“只能浏览”，白名单有意义；鼠标键盘能做任何事，白名单限制不了，只能靠同意、叫停和 skill 约定。

## 3. 边界：这套机制防什么、不防什么

开启宿主桥时，笼子里的任何进程都能 `ssh host`，以用户身份在宿主上执行命令（README 已写明）。宿主浏览器和桌面控制都建立在宿主桥之上，所以：

- **不防**：一个本来就想在宿主上执行命令的程序。它不需要浏览器或桌面工具。
- **防**：Claude 被网页、文档里的内容诱导，经浏览器或桌面工具做出超出任务的事；以及让“浏览器工具只能浏览”这句话真实成立。
- 因此白名单、确认、叫停都放在**笼子里的控制层**即可，不需要宿主上再有一层强制。宿主一侧只要求：不暴露执行任意代码的入口，不悄悄连接（不保存免确认的 token）。

## 4. 总体架构

```mermaid
flowchart TB
    subgraph CAGE["笼子（Claude 容器）"]
        CC["Claude Code"]
        CL["统一控制层<br/>caged-claude 的 MCP 服务（python）<br/>· 按能力开关：browser / desktop / apps<br/>· 工具白名单、参数检查<br/>· 会话同意、叫停、操作日志"]
        PW["Playwright MCP（node）"]
        CHR["笼子里的 Chromium"]
        DC["桌面原语客户端"]
        AC["应用接口客户端"]
        CC -- "MCP (stdio)" --> CL
        CL --> PW
        CL --> DC
        CL --> AC
        PW -- "cage 模式：CDP" --> CHR
    end

    subgraph BRIDGE["宿主桥（ssh host）"]
        FWD["ssh -R 端口转发"]
        EXEC["ssh host 执行命令"]
    end

    subgraph HOST["宿主"]
        GC["用户的 Chrome<br/>+ Playwright 扩展"]
        DX["桌面原语执行器<br/>· Windows：自带 PowerShell<br/>· macOS：screencapture + Go 小程序<br/>· Linux：桌面工具"]
        APP["应用自己的接口<br/>（Blender Python 等）"]
    end

    PW -. "host 模式：打开连接页" .-> EXEC
    EXEC -. "chrome 打开连接页" .-> GC
    GC -- "ws://127.0.0.1:端口" --> FWD
    FWD -- "转发回笼子" --> PW
    DC --> EXEC
    EXEC --> DX
    AC --> EXEC
    EXEC --> APP
```

统一控制层对 Claude 只暴露一个 MCP 服务；每类能力是它的一个后端。PR #31 的插件（`claude-plugin/`）和 skill 继续作为加载与使用规则的载体。

## 5. 宿主浏览器

### 5.1 初版做法与问题（已放弃）

PR #31 的初版在**宿主上**运行 Playwright MCP（`ssh host` 启动 `npx @playwright/mcp --extension`）。实测可用，但：

- 宿主需要 Node.js，违背第 2 节的原则；
- review 指出：Playwright MCP 默认带 `browser_run_code_unsafe`，在 Playwright 进程里执行任意 JavaScript（工具说明自称“RCE-equivalent”），在宿主上就是以用户身份执行任意代码；`browser_file_upload` 能读宿主任意文件；
- 继承的 `PLAYWRIGHT_MCP_EXTENSION_TOKEN` 会跳过逐会话确认；Linux 桌面上 SSH 会话缺少 `DISPLAY` 等变量。

### 5.2 新方案：Playwright 在笼子里，宿主只开连接页和转发端口

Playwright 扩展模式的工作方式：MCP 在本机 `localhost` 起一个 WebSocket 端点，然后用浏览器可执行文件打开扩展的连接页 `chrome-extension://<扩展ID>/connect.html?mcpRelayUrl=ws://localhost:<端口>/...`；用户在连接页点允许后，扩展连回这个端点。

新方案让 Playwright MCP 在笼子里运行，把“打开浏览器”换成一个笼子里的小脚本（通过 `--executable-path` 指定）：

```mermaid
sequenceDiagram
    autonumber
    participant C as Claude（笼子）
    participant P as Playwright MCP（笼子）
    participant S as 打开连接页的脚本（笼子）
    participant B as 宿主桥（ssh host）
    participant G as 用户的 Chrome + 扩展（宿主）
    participant U as 用户

    C->>P: browser_navigate
    P->>P: 在 [::1]:端口 监听，生成连接页 URL
    P->>S: 以“浏览器可执行文件”的身份调用，参数是连接页 URL
    S->>S: 解析端口；把 mcpRelayUrl 改写为 ws://127.0.0.1:端口
    S->>B: ssh -N -R localhost:端口:localhost:端口 host（后台常驻）
    S->>B: ssh host：用 Chrome 打开连接页
    B->>G: chrome.exe / open / google-chrome 连接页 URL
    G->>U: 显示连接确认页
    U->>G: 点“允许”
    G->>B: 连接 ws://127.0.0.1:端口（宿主 localhost）
    B->>P: 经 ssh -R 转发回笼子的 localhost:端口
    P->>G: 在 "Claude" 标签组里打开页面、截图……
    P-->>C: 工具结果
```

打开连接页的方式因宿主而异：

- **WSL**：`/mnt/c/.../chrome.exe`，从 `/mnt/c` 启动，避免 UNC 路径警告；
- **macOS**：`open -a "Google Chrome" <URL>`；
- **Linux 桌面**：先读取宿主桥保存的 `CAGED_DESKTOP_ENV`，再启动 `google-chrome`。

宿主桥的 sshd 已经 `AllowTcpForwarding yes`，所以 `ssh -R` 不需要改宿主配置。

在 WSL 上，Windows 的 Chrome 访问 `localhost` 能到达 WSL，依赖 WSL 的 **mirrored** 网络模式（已确认当前机器是 mirrored）。

带来的变化：

| 方面 | 初版 | 新方案（已实现） |
| --- | --- | --- |
| 宿主依赖 | Node.js | 只有 Chrome + 扩展（加上宿主桥已有的 `sshd`） |
| `browser_run_code_unsafe` 等 | 在宿主上执行 | 在笼子里执行；另由控制层白名单去掉 |
| 文件上传能读到 | 宿主任意文件 | 笼子和 workspace 里的文件；控制层再限定为 workspace |
| 继承的 token | 宿主环境可能带入 | 笼子里显式清除，不读宿主环境 |
| Linux 桌面变量 | 缺失 | 打开连接页时读取 `CAGED_DESKTOP_ENV` |

### 5.3 浏览器工具白名单

两种模式（`cage`、`host`）使用同一套白名单，默认拒绝，升级 Playwright 时新增的工具需要人工审核才加入。放行的工具还要检查参数：任何 `paths` 参数只能指向 workspace 里的文件（上传和拖放都会把本地文件交给网页）；页面地址只接受 `http`、`https` 和 `about:blank`，拒绝 `file:`、`javascript:` 和浏览器自身的页面。

| 保留 | 去掉 |
| --- | --- |
| 导航、后退、`browser_snapshot`、`browser_find`、截图、标签管理、等待 | `browser_run_code_unsafe`（执行任意代码） |
| 点击、悬停、拖拽、输入、按键、填表、选择、处理弹窗、控制台消息 | `browser_evaluate`（在已登录网站执行任意 JS） |
| 上传、拖放文件（只限 workspace 里的路径） | `browser_network_request(s)`（请求头、Cookie 等敏感数据） |
| | `browser_close`、`browser_resize`、`browser_emulate_media`（改变浏览器本身） |

## 6. 桌面控制

### 6.1 工具

`screenshot`、`click`、`double_click`、`drag`、`move`、`scroll`、`type_text`、`key`（组合键）、`list_windows`、`focus_window`。**不提供执行命令的工具。**

### 6.2 宿主一侧的执行器

| 宿主 | 截屏 | 鼠标键盘 | 需要安装 |
| --- | --- | --- | --- |
| WSL / Windows | PowerShell + .NET（`CopyFromScreen`） | PowerShell 调 Win32 `SendInput` | 无（Windows 自带） |
| macOS | `screencapture` | Go 小程序（CGEvent），Docker 里编译 | 无；需要用户授予“辅助功能”和“屏幕录制”权限 |
| Linux 桌面 | `grim` / `import` | `ydotool` / `xdotool` | 视发行版，可能需要用户自备 |

- **常驻进程**：从 WSL 每次新起 `powershell.exe` 约 0.5–1 秒；执行器作为一个常驻进程经 `ssh host` 启动，按行读取指令，每个动作才够快。
- **高分屏与多显示器**：截图缩小到长边约 1500 像素再交给 Claude；Claude 给出的坐标由控制层按比例换算回真实坐标；多显示器按虚拟桌面坐标处理。
- **点击前确认窗口**：动作前检查目标窗口在前台，不在就先切换或报错。

### 6.3 安全措施

鼠标键盘没有可划定的边界（能打字就能打开终端），所以不依赖白名单：

- `config/app.yaml` 里单独开启，默认关闭；
- 每个会话第一次控制前，在宿主上弹框请用户允许；
- 一键叫停：例如鼠标移到屏幕左上角，执行器立即退出；
- 控制层记录每个动作；skill 要求发送、删除、付款等先问用户。

## 7. 应用自己的接口（优先于鼠标键盘）

以 Blender 为例：

- **批处理**：`ssh host` 运行 `blender --background --python 脚本.py`（WSL 上是 Windows 的 `blender.exe`），建模、渲染、导出用脚本完成；
- **操作正在运行的 Blender**：Blender 插件在本机开端口接收 Python 指令（社区已有 blender-mcp 类方案），可沿用 5.2 的 `ssh -R` 方式从笼子连过去；
- 截屏只用来核对效果。

其他有命令行、脚本或插件机制的应用同理；鼠标键盘作为兜底。

## 8. 配置草案

```yaml
claude:
  browser: cage      # cage（默认）、host 或 off
  desktop: off       # off（默认）或 host：允许控制宿主桌面
```

`host` 类能力要求 `host_bridge.enabled: true`，否则启动时报错。

## 9. 待验证事项

1. ~~**`ssh -R` 链路**~~ **已验证（WSL，2026-12-12）**：Playwright MCP 0.0.87 在笼子里以 `--extension` 运行，`--executable-path` 指向笼子里的脚本；脚本建立 `ssh -N -R localhost:<端口>:localhost:<端口> host`，再经 `ssh host` 用 Windows 的 Chrome 打开连接页。用户点允许后约 5 秒连上，导航、截图、关闭标签均正常，宿主上没有运行 Node。实验中发现两处必须处理的细节：
   - **只能走 IPv4**：mirrored 模式下 Windows 访问 WSL 的 `127.0.0.1`、`localhost` 可通，访问 `[::1]` 不通；而 Playwright 生成的连接地址是 `ws://[::1]:<端口>`。脚本在打开连接页前把地址改写为 `ws://127.0.0.1:<端口>`。
   - **笼子这端连 `localhost`**：Playwright 在笼子里只监听 `[::1]`，转发目标写 `127.0.0.1` 会被拒绝；目标写 `localhost`，由 ssh 依次尝试。
   - 隧道由脚本以后台进程启动，Playwright 不等待它；正式实现需要在 MCP 退出时一并关闭隧道。
2. **macOS**：宿主桥在 Mac 上是回环 TCP，`ssh -R` 绑定 Mac 的 `localhost`，Chrome 连接应可行，未验证。
3. **Linux 桌面**：从 SSH 会话拉起 Chrome 时使用 `CAGED_DESKTOP_ENV`，未验证。
4. **PowerShell 常驻执行器**的延迟、高分屏坐标换算、多显示器。
5. Playwright 的连接等待时间（`--cdp-timeout`）是否覆盖“打开连接页 + 用户点允许”。

## 10. 实施拆分

1. ~~**PR #31**：按 5.2 改造 `host` 模式（去掉宿主 Node 依赖），加入 5.3 的白名单，处理 review 的三条意见。~~ 已完成；白名单目前由 `claude-plugin/bin/mcp-allowlist` 承担，统一控制层实现时并入。
2. **统一控制层**：笼子里的 MCP 服务，先接入浏览器能力，承载白名单、参数检查和日志。
3. **桌面控制**：WSL/Windows 执行器先行，macOS 随后；默认关闭。
4. **应用接口**：按需求逐个接入（如 Blender）。
