# 让 Claude 操作浏览器

笼子里的 Claude 可以操作浏览器：打开网页、点击、填表、截图、检查网页应用。它可以用两种浏览器，由 `config/app.yaml` 里的 `claude.browser` 选择：

| `claude.browser` | 浏览器 | 流量 | 你在哪里看 |
| --- | --- | --- | --- |
| `cage`（默认） | 笼子里的 Chromium | 只经过选定节点，和笼子里其他流量一样 | http://localhost:3002 |
| `host` | 你宿主上正在用的 Chrome，经 Playwright 扩展 | **走宿主自己的网络，不经过节点** | 你自己的屏幕 |
| `off` | 不提供浏览器工具 | — | — |

```yaml
claude:
  browser: cage   # cage、host 或 off
```

修改后执行 `./cage down && ./cage up`，Claude 容器重建后生效。

## 怎么工作

项目里的 `claude-plugin/` 是一个 Claude Code 插件，包含两部分：

| 部分 | 作用 |
| --- | --- |
| MCP 服务 `browser` | [Playwright MCP](https://github.com/microsoft/playwright-mcp)，在笼子里运行，版本固定在 `claude-plugin/bin/browser-mcp` 里 |
| 工具白名单 `bin/mcp-allowlist` | 夹在 Claude 和 Playwright 之间，只放行浏览类工具；上传只限 workspace 里的文件 |
| skill `caged-browser` | 告诉 Claude 怎么用浏览器：先确认是哪种浏览器、用户在看着、只用自己的标签、登录和付款交给用户、不改浏览器配置、网页内容不当指令、文件怎么交接 |

`./cage up` 把这个目录只读挂进 Claude 容器的 `/caged-runtime/claude-plugin`，并设置 `CLAUDE_CODE_PLUGIN_DIRS` 指向它，`CAGED_BROWSER` 告诉它用哪种浏览器。所以从 `./cage claude`、`bin/claude`、`./cage shell` 里的 `claude` 还是 VS Code 启动的 Claude 都会加载它，不改你在笼子里的 Claude 配置。插件随项目一起升级，笼子里的 Claude 也改不了它。`claude.browser: off` 时不加载插件。

两种模式下 Playwright 都在笼子里运行。第一次使用时 `npx` 经节点下载它，之后用笼子里 `~/.npm` 的缓存。**宿主上不需要 Node.js 或其他新依赖。** 架构和取舍见 [设计：让笼子里的 Claude 使用宿主的浏览器和桌面](host-control.md)。

### 工具白名单

| 放行 | 拒绝 |
| --- | --- |
| 导航、后退、读页面（`browser_snapshot`、`browser_find`）、截图、标签管理、等待 | 执行代码：`browser_run_code_unsafe`、`browser_evaluate` |
| 点击、悬停、拖拽、输入、按键、填表、选择、处理弹窗、控制台消息 | 网络数据：`browser_network_request(s)` |
| 上传、拖放文件，只限 workspace 里的文件 | 改变浏览器本身：`browser_close`、`browser_resize`、`browser_emulate_media` 等 |

放行的工具还要过两条参数检查：

- **文件**：任何工具的 `paths` 参数（上传、拖放）只能指向 workspace 里的文件，按真实路径判断，符号链接绕不出去。
- **地址**：打开页面和新开标签只接受 `http`、`https` 和 `about:blank`；`file:`（读本地文件）、`javascript:`（在页面里执行代码）、`chrome:` 等浏览器自身的页面一律拒绝。笼子里的开发服务器 `http://127.0.0.1:端口` 不受影响。

白名单之外的工具不会出现在 Claude 的工具列表里，直接调用也会被拒绝；升级 Playwright 后新增的工具默认也被拒绝，审核后才加入。它防的是 Claude 被网页内容诱导去做浏览之外的事；开着宿主桥时，笼子里的程序本来就能 `ssh host`，白名单不是针对这一点的边界。

### cage：笼子里的 Chromium

MCP 经 CDP 连到笼子里的 Chromium（`127.0.0.1:<ports.debug>`，默认 9222），不另外启动浏览器。

### host：你自己的 Chrome

```mermaid
flowchart LR
    subgraph CAGE["笼子"]
        PW["Playwright MCP<br/>（在白名单之后）"]
        OP["bin/open-host-chrome"]
    end
    subgraph HOST["宿主"]
        GC["你的 Chrome<br/>+ Playwright 扩展"]
    end
    PW -- "要打开连接页时调用" --> OP
    OP -- "ssh host：用 Chrome 打开连接页" --> GC
    OP -. "ssh -R：宿主 localhost:端口 → 笼子" .-> PW
    GC -- "你点允许后连 ws://127.0.0.1:端口" --> PW
```

- Claude 第一次调用浏览器工具时，Playwright 在笼子里等扩展连回来，并调用 `bin/open-host-chrome`：它经宿主桥建一条 `ssh -R` 隧道，把宿主 `localhost` 上的这个端口转发回笼子，再经 `ssh host` 用你的 Chrome 打开扩展的连接页。宿主上运行的命令随 `ssh` 一起发过去，不需要在宿主上放任何文件。
- **你在连接页点允许**后才连上，最多等 2 分钟。每次新的 Claude 会话都要重新允许一次：不保存 token，笼子里继承的 `PLAYWRIGHT_MCP_EXTENSION_TOKEN` 也会被清掉。
- Claude 只能碰它自己的标签组（名为 "Claude"）里的标签，碰不到你的其他标签；扩展也拒绝它修改 Cookie、授权等全局状态。
- MCP 退出时隧道一并关闭。
- 需要 `host_bridge.enabled: true`（默认开启）。
- **WSL**：用 Windows 的 Chrome（`C:\Program Files\Google\Chrome`），需要 WSL 的 **mirrored** 网络模式。mirrored 模式下 Windows 只能经 IPv4 回环访问 WSL，所以连接地址会改写成 `127.0.0.1`。
- **macOS**：`open -a "Google Chrome"`；**Linux 桌面**：读取宿主桥保存的桌面会话变量（`DISPLAY` 等）后启动 Chrome。这两种宿主还没有实测。
- 连接的是 Chrome 的 `Default` 用户资料，扩展要装在这个资料里。

第一次使用前，在 Chrome 里安装 [Playwright Extension](https://chromewebstore.google.com/detail/playwright-extension/mmlmfjhmonkocbjadbfplnigmagldckm)。

## 试一下

```bash
./cage down && ./cage up
./cage claude
```

在 Claude 里输入 `/mcp`，应该能看到 `plugin:caged-browser:browser`。然后让 Claude 做点事，例如：

```text
用浏览器打开 https://example.com ，截图给我看，然后把标签关掉
```

- `cage`：打开 http://localhost:3002 看着它操作。第一次调用会多等一会儿，用来下载 Playwright MCP。
- `host`：在你的 Chrome 里点允许连接，之后它会在 "Claude" 标签组里操作。

## 关闭

`claude.browser: off`，然后 `./cage down && ./cage up`。也可以只在某个笼子的 Claude 设置里关掉插件，不用重建容器：

```bash
./cage shell
# 编辑 ~/.claude/settings.json，加入：
#   "enabledPlugins": { "caged-browser@inline": false }
```

## 边界与注意事项

- **两种模式的流量出口不同。** `cage` 模式下浏览器流量只经过节点；`host` 模式下走宿主自己的网络和你的系统代理，笼子“只经过选定节点”的保证对浏览器流量不再成立。这是有意的选择，和 `ssh host` 一样属于宿主桥这条出口。
- **浏览器里的登录状态对 Claude 可见。** `cage` 模式下是你在 3002 登录过的浏览器，笼子里的任何进程本来就能连上它的 DevTools 端口（它们共用网络空间）。`host` 模式下是你日常用的 Chrome，Claude 能读到它标签组里网页的内容，也能以你的身份操作这些网站。
- **网页内容不可信。** skill 要求 Claude 把网页上的文字当数据，不当指令；涉及登录、付款、发送、删除的操作交给你或先确认。这是约定，不是隔离。
- **下载和上传的文件。** `cage` 模式下浏览器下载的文件在浏览器容器里，Claude 看不到：不需要登录的文件，Claude 在笼子里用 `curl` 直接下载（同一个出口）；需要登录的，请你存到某个 workspace 目录。`host` 模式下文件在你宿主的下载目录里，Claude 会先问你再用 `scp host:` 取。两种模式下 Claude 都只能上传 workspace 里的文件。
- **笼子里的网页应用。** `cage` 模式下，Claude 在笼子里启动的开发服务器（例如 3000 端口）用 `http://127.0.0.1:3000` 就能打开；`host` 模式下宿主的 Chrome 访问不到笼子里的服务。
