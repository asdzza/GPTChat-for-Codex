# 日常使用与维护

服务由 `mcp-readonly.service` 和 `mcp-tunnel.service` 两个 systemd 用户单元运行。恢复服务时沿用原来的 tunnel ID 和 ChatGPT 插件。密钥、隧道 profile 和目录白名单都保存在服务器上，退出 SSH 或重启机器后仍可使用。 [ChatGPT 连接说明](https://developers.openai.com/plugins/deploy/connect-chatgpt)

## 重新连接 SSH 后

如果 ChatGPT 中的插件能读文件，可以直接使用。如需恢复或确认服务，登录服务器后粘贴以下命令。已运行的单元会继续运行。

```bash
systemctl --user start mcp-readonly.service mcp-tunnel.service
systemctl --user is-active mcp-readonly.service mcp-tunnel.service
curl --noproxy 127.0.0.1,localhost -fsS --retry 8 --retry-connrefused +  --retry-delay 2 http://127.0.0.1:8766/readyz
```

默认 MCP 地址是 `http://127.0.0.1:8767/mcp`，隧道就绪检查位于 `http://127.0.0.1:8766/readyz`。就绪后，在标准 Chat 输入 `@` 选择已安装的插件，读取一个已知路径，以确认 ChatGPT 端的调用。

## 关闭终端与重启服务器

| 情况 | 可以预期的行为 |
| --- | --- |
| 关闭一个 SSH 窗口，仍有其他登录会话 | 用户服务通常继续运行。 |
| 最后一个登录会话退出，且 `Linger=no` | 系统可能停止用户管理器，两个服务也会停止。重新登录后，已启用的单元会随用户管理器启动。 |
| 服务器重启，且 `Linger=no` | 通常要等该用户重新登录，已启用的单元才会启动。 |
| `Linger=yes` | 用户管理器在开机时启动，并可在注销后保留。已启用的单元可以在首次登录前运行。 |

```bash
loginctl show-user "$USER" -p Linger
systemctl --user is-enabled mcp-readonly.service mcp-tunnel.service
```

如果要在完全退出 SSH 后仍能调用插件，或要在服务器刚重启、无人登录时使用，请让服务器管理员按本机策略为该用户启用 linger。隧道还需要网络和配置的出站代理先恢复。代理如果只在交互式终端中运行，退出该终端后隧道可能断开。现有部署可从 `~/.config/mcp-readonly.env` 确认使用的是 `HTTPS_PROXY` 还是 `CONTROL_PLANE_HTTP_PROXY`。 [systemd loginctl 文档](https://freedesktop.org/software/systemd/man/latest/loginctl.html) · [官方隧道网络要求](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)

## 配置和密钥

| 服务器上的文件 | 用途 |
| --- | --- |
| `~/.config/mcp-readonly.env` | 允许目录、回环地址、端口和代理配置，权限 `600` |
| `~/.config/tunnel-client/setup.ini` | tunnel ID 和可选的 Runtime API Key 输入，权限 `600` |
| `~/.config/tunnel-client/runtime.key` | 客户端读取的运行密钥，权限 `600` |
| `~/.config/tunnel-client/research-readonly.yaml` | tunnel ID、本地转发地址和密钥文件引用，权限 `600` |

`~/.config/tunnel-client/` 的权限为 `700`。实际配置、密钥和 profile 保存在服务器的私有目录中。GitHub 仓库使用空白模板。

更换读取目录时，把示例换成存在且可读的目录。脚本会校验白名单并只重启 MCP 服务。

```bash
~/mcp-readonly/update_roots.sh "$HOME/research-a:$HOME/research-b"
```

轮换密钥时，在 `setup.ini` 保留相同的 `tunnel_id`，将新 key 填入 `runtime_api_key`，再运行以下命令。脚本会更新密钥、执行 `doctor`、重启隧道并检查就绪状态。字段留空时复用已有 `runtime.key`。验证 ChatGPT 端调用后，可在 Platform 撤销旧 key。 [隧道管理文档](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)

```bash
~/mcp-readonly/.venv/bin/python -B ~/mcp-readonly/test_tunnel.py
```

## 排查和切换运行方式

```bash
systemctl --user status mcp-readonly.service mcp-tunnel.service --no-pager
journalctl --user -u mcp-readonly.service -u mcp-tunnel.service -n 80 --no-pager
```

| 现象 | 检查项 |
| --- | --- |
| `/readyz` 无法连接或返回错误 | 确认两个服务的状态。MCP 启动失败时检查目录与端口，隧道失败时检查网络、出站代理和运行密钥。 |
| `/readyz` 正常，ChatGPT 调用失败 | 确认 ChatGPT 使用了同一 tunnel ID、目标工作区已关联，并且插件已安装。 |
| 新目录不可见 | 确认白名单更新成功，当前用户可读取目录，也可访问各级父目录。 |
| `systemctl --user` 连不上用户总线 | 从服务器的正常用户登录会话执行。 |

临时停止时执行 `systemctl --user stop mcp-tunnel.service mcp-readonly.service`。需要恢复时用 `start`。

需要改用 tmux 时，先停用两项 systemd 单元以释放端口。tmux 会话是否能跨最后一次注销保留取决于系统会话清理策略，服务器重启后需手动启动。 [systemd-logind 配置文档](https://freedesktop.org/software/systemd/man/latest/logind.conf.d.html)

```bash
systemctl --user disable --now mcp-tunnel.service mcp-readonly.service
~/mcp-readonly/start_tmux.sh start
~/mcp-readonly/start_tmux.sh status
```

用 `~/mcp-readonly/start_tmux.sh attach` 查看窗格，按 `Ctrl+B` 后按 `D` 离开并保留会话。切回 systemd 时，先执行 `~/mcp-readonly/start_tmux.sh stop`，再执行 `systemctl --user enable --now mcp-readonly.service mcp-tunnel.service`。
