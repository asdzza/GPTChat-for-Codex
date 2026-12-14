# GPTChat for Codex

让 ChatGPT 直接读取 Codex 运行环境里的代码、日志和阶段交接，用 Chat 模式做规划、审查和排错；需要动手时，再把结论交给 Codex 或其他本地 Agent 执行。

[项目介绍](https://asdzza.github.io/projects/gptchat-for-codex/) · [日常使用与维护](USAGE.md)

## 为什么做这个

Codex 擅长在真实环境里执行：改代码、跑测试、处理文件。但遇到需要反复讨论、权衡方案、排查异常的任务时，ChatGPT 的 Chat 模式往往更顺手。

原来的做法是把 Codex 的输出复制到 ChatGPT 网页里继续聊。有三个问题：

- **手工搬运**：来回复制粘贴很费时间；
- **上下文变长**：终端输出和文件内容越贴越多，很快占用大量上下文；
- **信息不完整**：ChatGPT 看不到 Codex 工作目录里的真实文件，只能根据贴过去的部分判断，容易失真。

这个项目给 ChatGPT 开一个**只读的观察窗口**：它不能改文件，也不能执行命令，但可以直接列目录、读文件、搜索文本。这样它可以看着现场和你讨论，再给出下一步指令。

> ChatGPT 负责看和想，Codex 负责动手。

硬要说的话还有一个原因，缓解plus额度不够的问题，依据结果文件分析思考的任务交给chat来完成。

## 它是怎么工作的

```mermaid
flowchart TD
    A["ChatGPT 网页<br/>Chat 模式"]
    B["tunnel-client<br/>服务器本地"]
    C["只读 MCP 服务"]
    D["代码 / 日志<br/>交接文件"]
    E["Codex / Agent"]

    A <-->|"Secure MCP Tunnel"| B
    B <-->|"127.0.0.1:8767"| C
    C -->|"只读，限白名单"| D
    E -->|"读写与执行"| D
```

- ChatGPT 通过 OpenAI **Secure MCP Tunnel** 连接服务器，不需要公网入站端口；
- MCP 服务绑定 `127.0.0.1`，只对 `MCP_ROOTS` 里的目录提供只读工具；
- Codex 照常在工作目录执行，并按约定把阶段结果写进 `docs/HANDOFF_LATEST.md`；
- ChatGPT 读交接和关键文件，给出方案；你把它交回 Codex 执行。

## 提供的工具

| 工具 | 用途 |
| --- | --- |
| `list_dir` | 列出目录和文件大小，或查看配置的根目录 |
| `file_info` | 查询文件大小、UTC 修改时间和可统计的行数 |
| `read_file` | 分页读取带行号的 UTF-8 文本，每页最多 60,000 字符 |
| `search_text` | 按文本和 glob 搜索，跳过二进制文件和超过 2 MiB 的文件 |

## 推荐工作流：阶段交接

把 [AGENTS_HANDOFF_SNIPPET.md](AGENTS_HANDOFF_SNIPPET.md) 的约定加进项目（例如 `AGENTS.md`）。每个阶段结束后，Codex 更新 `docs/HANDOFF_LATEST.md`：

- **本轮改动**：做了什么、执行了哪些验证；
- **核心数值结果与异常**：关键指标、单位、失败项或异常现象；
- **关键产物与原始日志**：精确路径；
- **待决策问题**：需要决定的事项和影响。

ChatGPT 先读这份交接，再按需 `read_file` / `search_text` 深入具体文件。比把整段终端输出贴过去更短，也更完整。

## 安全边界

- **只读**：没有写入、删除或执行命令的工具；
- **白名单**：只允许 `MCP_ROOTS` 中的绝对路径，拒绝目录穿越和指向白名单外的软链接；
- **敏感文件拦截**：`.git`、`.ssh`、`.env`、密钥、`node_modules` 等默认不可见；
- **仅回环**：MCP 与健康检查端口绑定 `127.0.0.1`，通过出站隧道暴露；
- **读取限制**：单文件 2 MiB，分页最多 60,000 字符，只处理 UTF-8 文本。

它不是多租户沙箱。建议使用独立用户或独立服务器，只把确实需要给 ChatGPT 看的目录加入白名单。

## 首次安装

需要 Linux、Python 3.10+、Bash、curl 和可用的 `systemctl --user`。以下命令以新部署为例，将仓库克隆到 `~/mcp-readonly`，与服务单元里的路径一致。

```bash
git clone https://github.com/asdzza/GPTChat-for-Codex.git "$HOME/mcp-readonly"
cd "$HOME/mcp-readonly"
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -B self_test.py
```

从官方发行页下载对应架构的 `tunnel-client`，核对发行版的 SHA-256 清单，然后将解压出的二进制安装到 `~/.local/bin/tunnel-client`。部署和读取工具在 Linux x86_64 上验证。

[tunnel-client 发行页](https://github.com/openai/tunnel-client/releases/latest)

```bash
install -Dm 700 /path/to/extracted/tunnel-client "$HOME/.local/bin/tunnel-client"
"$HOME/.local/bin/tunnel-client" --version
```

从仓库根目录安装配置模板。重复执行时会保留同名配置和单元：

```bash
install -d -m 700 "$HOME/.config/tunnel-client"
install -d "$HOME/.config/systemd/user"
test -e "$HOME/.config/mcp-readonly.env" ||
  install -m 600 mcp-readonly.env.example "$HOME/.config/mcp-readonly.env"
test -e "$HOME/.config/tunnel-client/setup.ini" ||
  install -m 600 tunnel-setup.ini.example "$HOME/.config/tunnel-client/setup.ini"
for unit in mcp-readonly.service mcp-tunnel.service; do
  test -e "$HOME/.config/systemd/user/$unit" ||
    install -m 644 "systemd/$unit" "$HOME/.config/systemd/user/$unit"
done
```

1. 编辑 `~/.config/mcp-readonly.env`，用真实的绝对路径替换 `MCP_ROOTS` 的示例值。多个目录用冒号分隔。默认端口为 MCP `8767` 和健康检查 `8766`。如需出站代理，设置 `CONTROL_PLANE_HTTP_PROXY`，并保留回环地址的 `NO_PROXY`。
2. 在 OpenAI Platform 创建隧道，关联目标 ChatGPT 工作区，并创建有 **Tunnels Read + Use** 权限的 Runtime API Key。把 `tunnel_id` 和 `runtime_api_key` 填进服务器上的 `~/.config/tunnel-client/setup.ini`。
   [Platform 隧道设置](https://platform.openai.com/settings/organization/tunnels) · [官方隧道文档](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
3. 启用本地服务并完成隧道检查：

```bash
systemctl --user daemon-reload
systemctl --user enable --now mcp-readonly.service
cd "$HOME/mcp-readonly"
.venv/bin/python -B test_tunnel.py
```

## 接入 ChatGPT

在网页的 **Plugins → ＋ → Add custom MCP server** 添加插件。选 **Tunnel**，填写同一个 `tunnel_id`，认证选 **No authentication**。安装后在标准 Chat 输入 `@` 选择该插件，测试读取一份白名单内的文件。Runtime API Key 只保存在服务器的私有配置目录。

[ChatGPT Plugins](https://chatgpt.com/plugins) · [连接说明](https://developers.openai.com/plugins/deploy/connect-chatgpt)

## 日常使用与维护

见 [USAGE.md](USAGE.md)，包括：重新连接 SSH、服务器重启、更新白名单、轮换密钥、服务排查和 tmux 备选方式。

## 配置与自测

- 更新白名单用 `~/mcp-readonly/update_roots.sh "$HOME/research-a:$HOME/research-b"`。更新会重启 MCP 服务。
- 自测默认在临时回环端口使用合成文件，退出后清理。需要验证自己的目录时，指定一份可用于测试的 UTF-8 文本：

```bash
.venv/bin/python -B self_test.py --root "$HOME/research-a" --sample README.md
```

仓库保留 `.example` 模板。本地凭据、实际环境配置和运行时 profile 放在仓库外的 `~/.config` 下。`.gitignore` 也排除了常见的本地配置、密钥、临时目录和日志。

## 目录结构

| 路径 | 说明 |
| --- | --- |
| `readonly_mcp.py` | 只读 MCP 服务，提供四个工具 |
| `init_tunnel.sh` | 生成并校验 tunnel profile |
| `update_roots.sh` | 更新目录白名单并重启 MCP |
| `test_tunnel.py` | 隧道连通性检查 |
| `self_test.py` | 本地合成文件自测 |
| `systemd/` | 两个 systemd 用户服务单元 |
| `mcp-readonly.env.example` | 白名单、端口和代理配置模板 |
| `tunnel-setup.ini.example` | tunnel ID 与 API Key 模板 |
| `USAGE.md` | 日常使用与维护手册 |
| `AGENTS_HANDOFF_SNIPPET.md` | 阶段交接约定 |

## 适用范围

适合已经在 Linux 服务器上使用 Codex 或其他编码 Agent、又习惯用 ChatGPT 做方案讨论和结果审查的人。如果你只在本地 IDE 里写代码，或者不希望任何外部模型读取项目文件，这个方案不合适。
