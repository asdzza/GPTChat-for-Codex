# Read-only MCP for research files

在 Linux 服务器上用 Streamable HTTP 提供只读文件工具，通过 OpenAI Secure MCP Tunnel 接入 ChatGPT。MCP 和隧道健康端口均绑定 `127.0.0.1`。服务按 `MCP_ROOTS` 过滤路径，并拒绝目录穿越、指向白名单外的软链接和内置屏蔽名单中的文件。

| 工具 | 用途 |
| --- | --- |
| `list_dir` | 列出目录和文件大小，或查看配置的根目录 |
| `file_info` | 查询文件大小、UTC 修改时间和可统计的行数 |
| `read_file` | 分页读取带行号的 UTF-8 文本，每页最多 60,000 字符 |
| `search_text` | 按文本和 glob 搜索，跳过二进制文件和超过 2 MiB 的文件 |

已部署的用户可直接查看 [使用手册](USAGE.md)，其中包含断开 SSH、服务器重启后的恢复步骤。

## 首次安装

需要 Linux、Python 3.10+、Bash、curl 和可用的 `systemctl --user`。使用用户目录安装。以下命令以新部署为例，将仓库克隆到 `~/mcp-readonly`，与服务单元里的路径一致。

```bash
git clone https://github.com/OWNER/REPOSITORY.git "$HOME/mcp-readonly"
cd "$HOME/mcp-readonly"
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -B self_test.py
```

从官方发行页下载对应架构的 `tunnel-client`，核对发行版的 SHA-256 清单，然后将解压出的二进制安装到 `~/.local/bin/tunnel-client`。部署和读取工具在 Linux x86_64 上验证。 [tunnel-client 发行页](https://github.com/openai/tunnel-client/releases/latest)

```bash
install -Dm 700 /path/to/extracted/tunnel-client "$HOME/.local/bin/tunnel-client"
"$HOME/.local/bin/tunnel-client" --version
```

从仓库根目录安装模板。重复执行时会保留同名配置和单元。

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
2. 在 OpenAI Platform 创建隧道，关联目标 ChatGPT 工作区，并创建有 **Tunnels Read + Use** 权限的 Runtime API Key。把 `tunnel_id` 和 `runtime_api_key` 填进服务器上的 `~/.config/tunnel-client/setup.ini`。 [Platform 隧道设置](https://platform.openai.com/settings/organization/tunnels) · [官方隧道文档](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
3. 启用本地服务并完成隧道检查。

```bash
systemctl --user daemon-reload
systemctl --user enable --now mcp-readonly.service
cd "$HOME/mcp-readonly"
.venv/bin/python -B test_tunnel.py
```

## 接入 ChatGPT

在网页的 **Plugins → ＋ → Add custom MCP server** 添加插件。选 **Tunnel**，填写同一个 `tunnel_id`，认证选 **No authentication**。安装后在标准 Chat 输入 `@` 选择该插件，测试读取一份白名单内的文件。Runtime API Key 保存在服务器的私有配置目录。 [ChatGPT Plugins](https://chatgpt.com/plugins) · [连接说明](https://developers.openai.com/plugins/deploy/connect-chatgpt)

## 配置与自测

- 更新白名单用 `~/mcp-readonly/update_roots.sh "$HOME/research-a:$HOME/research-b"`。更新会重启 MCP 服务。
- 自测默认在临时回环端口使用合成文件，退出清理。需要验证自己的目录时，指定一份可用于测试的 UTF-8 文本。

```bash
.venv/bin/python -B self_test.py --root "$HOME/research-a" --sample README.md
```

仓库保留 `.example` 模板。本地凭据、实际环境配置和运行时 profile 放在仓库外的 `~/.config` 下。`.gitignore` 也排除了常见的本地配置、密钥、临时目录和日志。
