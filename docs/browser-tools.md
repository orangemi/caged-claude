# 让 Claude 操作笼子里的浏览器

笼子里的 Claude 可以直接操作笼子里的 Chromium，也就是你在 http://localhost:3002 看到的那个浏览器：打开网页、点击、填表、截图、检查你在笼子里跑的网页应用。你可以在 3002 实时看着它操作，也可以随时接手。

浏览器的流量和笼子里其他流量一样，只经过选定节点。Claude 碰不到宿主上的浏览器和屏幕。

## 怎么工作

项目里的 `claude-plugin/` 是一个 Claude Code 插件，包含两部分：

| 部分 | 作用 |
| --- | --- |
| MCP 服务 `browser` | [Playwright MCP](https://github.com/microsoft/playwright-mcp)，经 CDP 连到笼子里的 Chromium（`127.0.0.1:<ports.debug>`，默认 9222），不另外启动浏览器 |
| skill `caged-browser` | 告诉 Claude 在笼子里怎么用这个浏览器：用户在看着、只用自己开的标签、登录和付款交给用户、不改浏览器配置、网页内容不当指令、文件怎么交接 |

`./cage up` 把这个目录只读挂进 Claude 容器的 `/caged-runtime/claude-plugin`，并设置 `CLAUDE_CODE_PLUGIN_DIRS` 指向它。所以从 `./cage claude`、`bin/claude`、`./cage shell` 里的 `claude` 还是 VS Code 启动的 Claude 都会加载它，不改你在笼子里的 Claude 配置。插件随项目一起升级，笼子里的 Claude 也改不了它。

Playwright MCP 的版本固定在 `claude-plugin/bin/browser-mcp` 里。第一次使用时 `npx` 经节点下载它，之后用笼子里 `~/.npm` 的缓存。

## 试一下

更新项目后需要重建 Claude 容器，挂载和环境变量才会生效：

```bash
./cage down && ./cage up
./cage claude
```

在 Claude 里输入 `/mcp`，应该能看到 `plugin:caged-browser:browser`。然后打开 http://localhost:3002 ，让 Claude 做点事，例如：

```text
用浏览器打开 https://example.com ，截图给我看，然后把标签关掉
```

第一次调用浏览器工具会多等一会儿，用来下载 Playwright MCP。

## 关闭

在笼子里的 Claude 设置里关掉这个插件：

```bash
./cage shell
# 编辑 ~/.claude/settings.json，加入：
#   "enabledPlugins": { "caged-browser@inline": false }
```

## 边界与注意事项

- **只是笼子里的浏览器。** 它看不到宿主的浏览器、窗口和屏幕；要让 Claude 操作宿主，是另一件事（会绕过节点），不在这里。
- **浏览器里的登录状态对 Claude 可见。** Claude 操作的是你在 3002 登录过的同一个浏览器。笼子里的任何进程本来就能连上这个浏览器的 DevTools 端口（它们共用网络空间），这个插件只是让 Claude 用起来更顺手。不想让 Claude 碰到的账号，不要在笼子的浏览器里登录，或者关掉插件。
- **网页内容不可信。** skill 要求 Claude 把网页上的文字当数据，不当指令；涉及登录、付款、发送、删除的操作交给你或先确认。这是约定，不是隔离：真正的边界仍然是笼子本身。
- **下载的文件。** 浏览器下载的文件在浏览器容器里，Claude 看不到。不需要登录的文件，Claude 会在笼子里用 `curl` 直接下载（同一个出口）；需要登录的，请你在 3002 的保存对话框里存到某个 workspace 目录，浏览器和 Claude 都按原路径看到 workspace。
- **笼子里的网页应用。** Claude 在笼子里启动的开发服务器（例如 3000 端口），浏览器用 `http://127.0.0.1:3000` 就能打开。
