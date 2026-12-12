# 把笼子里的 Claude 当作宿主的 `claude` 命令

很多客户端（xopc、Orca、各种 GUI 和脚本）会直接启动 `claude` 可执行文件，通过参数、stdin/stdout 与它交互。`bin/claude` 让这些客户端启动的是笼子里的 Claude Code，而不是宿主上的：Claude 进程、登录凭证和会话数据都留在笼子里，访问 Anthropic 也经节点出去。

## 接入

任选一种：

```bash
# 1. 放在 PATH 最前面（会遮住宿主上的 claude）
export PATH="$HOME/Projects/caged-claude/bin:$PATH"

# 2. 链接到 PATH 中的某个目录
ln -s ~/Projects/caged-claude/bin/claude ~/.local/bin/claude

# 3. 只给某个客户端用：在它的 Claude 路径设置里填这个文件，例如 xopc
export XOPC_CLAUDE_BIN=~/Projects/caged-claude/bin/claude
```

shell 的 `alias` 不够：GUI 客户端直接 spawn 可执行文件，不经过 shell。`bin/claude` 等同于 `./cage claude`，可以被链接，也可以从任何目录调用。

### Windows 客户端（WSL）

Windows 上的客户端看不到 WSL 里的 `bin/claude`，也不能直接启动 `.cmd`、`.bat` 包装脚本（不经 shell 的 spawn 只认 `.exe`）。在 WSL 里运行：

```bash
./cage install-windows-shim            # 默认写到 %USERPROFILE%\.caged-claude\bin
./cage install-windows-shim --dir 'C:\Users\me\bin' --instance work
```

这个命令只负责安装，不启动 Claude：它用 Docker 编译 `windows/` 里的小程序，在目标文件夹写入 `claude.exe` 和同名的 `claude.json`，之后由客户端去启动 `claude.exe`。把客户端的 Claude 路径设成这个 `claude.exe`，或者把文件夹加进 Windows 的 PATH。`claude.exe` 按 `claude.json` 运行 `wsl.exe -d <发行版> --cd <目录> -e <本项目>/bin/claude`，再拼上客户端的参数：

- 当前目录按 WSL 的路径传入：`C:\a` 是 `/mnt/c/a`，`\\wsl.localhost\<发行版>\home\me\Projects\app` 是 `/home/me/Projects/app`。客户端的项目放在 WSL 的 workspace 里（用 `\\wsl.localhost\...` 路径打开），Claude 就在该项目里工作。Windows 文件夹（`C:\...`）不在任何 workspace 里，会和 `bin/claude` 一样报错，除非有 workspace 覆盖它，见 [客户端的检查调用](#客户端的检查调用)。
- stdin、stdout、stderr 原样透传，退出码一致。参数经 Windows 命令行传给 `wsl.exe -e`，带空格、引号、换行的参数也保持原样。
- 客户端结束 `claude.exe`（Windows 上通常是强制结束）时，`wsl.exe` 和笼子里的 claude 一并结束：`claude.exe` 把自己放进一个关闭即结束全部进程的 Job Object。
- 客户端设置的环境变量不会进入 WSL，`CLAUDE_CONFIG_DIR` 之类的设置项留空即可；笼子本来也使用自己的 `/home/claude/.claude`。
- 需要排查时，在 `claude.json` 里加 `"logFile": "C:\\Users\\me\\claude.log"`，每次调用的目录和参数都会记下来。重新运行 `./cage install-windows-shim` 会覆盖 `claude.json`。
- 发行版取自 `WSL_DISTRO_NAME`，没有时用默认发行版；`--distro` 可指定。移动了本项目目录后需要重新运行。

### 客户端的检查调用

客户端（xopc、Orca、T3 等）除了在项目目录里对话，还会在自己选的目录里启动 claude 做检查。例如 xopc 的检测连接、模型列表和用量在系统临时目录里运行（macOS 的 `/var/folders/...`，Windows 的 `%TEMP%`），`--version` 在它自己的数据目录里运行。这些目录不在 workspace 里，`bin/claude` 照常报错：对话不受影响，但客户端会显示检查失败，模型列表可能退回它内置的默认值。

需要这些检查通过，就只把客户端用到的目录加进 `workspace`，不要加整个用户目录。xopc 只需要 `%TEMP%`：WSL 上是 `/mnt/c/Users/<you>/AppData/Local/Temp`（`config.example/app.yaml` 里有示例）；它在数据目录里跑的 `--version` 失败只会少显示版本号。代价是笼子里的 Claude 能读写临时目录里其他程序的临时文件。其他客户端用了哪些目录，可在 `claude.json` 里设置 `logFile` 查看。

## 和直接运行 claude 一样的地方

| 行为 | 做法 |
| --- | --- |
| 当前目录 | 在调用方的目录里运行。workspace 按原路径挂载，所以路径、Git 和 Claude 的项目标识都不变；经符号链接进入 workspace 的目录也认得 |
| 环境变量 | 调用方的 `CLAUDE_*`、`ANTHROPIC_*`、`MCP_*`、`OTEL_*`、`DISABLE_*` 原样传入；`CLAUDE_CONFIG_DIR` 和 `CLAUDE_CODE_PLUGIN_DIRS` 除外，笼子使用自己的 `/home/claude/.claude` 和自己的插件。客户端自己的变量用 `CAGED_PASS_ENV` 列出，空格或冒号分隔，例如 `CAGED_PASS_ENV=XOPC_SESSION`。`HOME`、`PATH`、`USER`、`SHELL`、`TERM`、`TMPDIR` 等描述宿主的变量，以及 `LD_*`、`PYTHON*`、`DOCKER_*`、`CAGED_*`，即使列出也不传入，它们会弄坏笼子或 launcher |
| 参数 | 原样传给 Claude。只有放在最前面的 `--instance`、`--app-settings` 由 `./cage` 读取，紧跟在这两个选项后的 `--` 结束它们；其余的 `--`（包括打头的）原样交给 Claude |
| stdin/stdout | 不是终端时不分配 TTY，`--input-format stream-json` 这类管道协议按字节透传 |
| 信号 | 发给它的 SIGTERM、SIGINT、SIGHUP 会送到笼子里的 claude，有没有终端都一样（有的客户端在伪终端里启动 claude）。`docker exec` 本身不转发信号，不处理的话取消任务后 claude 会留在笼子里继续运行 |
| 退出码 | 与 claude 的退出码一致；被信号结束时为 128 + 信号编号 |

终端里交互使用时，Ctrl+C 等按键仍作为输入经终端到达 Claude。

## 仍然不同的地方

- **目录必须在 workspace 里。** 不在时直接报错，有没有终端都一样，避免 Claude 在另一个项目里工作。唯一的例外是在本项目目录里手动运行 `./cage claude`：此时在容器的默认目录启动（配置了 workspace 时是第一个）。不要为了消除报错就把本项目目录加进 `workspace`，那会把 `config/` 里的节点凭证和 `state/` 交给笼子里的 Claude。
- **宿主上的文件和服务。** 笼子只看得到 workspace。客户端如果把 `--mcp-config`、`--settings` 或图片写在宿主的临时目录（macOS 的 `/var/folders/...`），或者让 hooks、MCP 去调用宿主上的程序、宿主 `127.0.0.1` 的端口和 unix socket，这些在笼子里都不可用。这是隔离本身的边界。
- **会话记录在笼子里。** 会话保存在笼子的 `/home/claude/.claude`，对应宿主的 `state/<实例>/claude`，而不是宿主的 `~/.claude`。直接读取 `~/.claude/projects` 来列出会话的客户端看不到它们。
- **启动更慢。** 每次调用都要经过 launcher 容器，大约多 0.7 秒。
- **SIGKILL 无法转发。** 客户端用 SIGKILL 结束它时，笼子里的 claude 只会看到 stdin 关闭。
