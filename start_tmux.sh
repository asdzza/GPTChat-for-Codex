#!/usr/bin/env bash
set -euo pipefail
umask 077

here=$(cd -- "$(dirname -- "$0")" && pwd -P)
session=research-readonly
window="$session:services"
mux=(tmux -L mcp-readonly -f /dev/null)
printf -v mcp_command 'exec %q _mcp' "$here/start_tmux.sh"
printf -v tunnel_command 'exec %q _tunnel' "$here/start_tmux.sh"

if [[ $# == 1 && ( $1 == _mcp || $1 == _tunnel ) ]]; then
    set -a
    source "$HOME/.config/mcp-readonly.env"
    set +a
    export no_proxy="$NO_PROXY"
    if [[ $1 == _mcp ]]; then
        exec "$here/.venv/bin/python" -B "$here/readonly_mcp.py"
    fi
    profiles="$HOME/.config/tunnel-client"
    if [[ ! -s $profiles/research-readonly.yaml || ! -s $profiles/runtime.key ]]; then
        printf 'Run init_tunnel.sh, then start_tmux.sh restart-tunnel.\n'
        exec sleep infinity
    fi
    exec "$HOME/.local/bin/tunnel-client" run --profile research-readonly \
        --profile-dir "$profiles" \
        --mcp.startup-wait-timeout=15s --allow-remote-ui=false
fi

case "$#" in
    0) action=start ;;
    1) action=$1 ;;
    *) action=help ;;
esac
case "$action" in
    start)
        if systemctl --user is-active --quiet mcp-readonly.service ||
           systemctl --user is-active --quiet mcp-tunnel.service; then
            printf 'Stop the user units before starting the tmux backup.\n' >&2
            exit 1
        fi
        if ! "${mux[@]}" has-session -t "=$session" 2>/dev/null; then
            "${mux[@]}" new-session -d -s "$session" -n services "$mcp_command"
            "${mux[@]}" set-option -w -t "$window" remain-on-exit on
            "${mux[@]}" split-window -d -t "$window" "$tunnel_command"
        fi
        ;;
    status)
        exec "${mux[@]}" list-panes -t "$window" -F 'pane=#{pane_index} dead=#{pane_dead}'
        ;;
    attach)
        exec "${mux[@]}" attach-session -t "=$session"
        ;;
    stop)
        exec "${mux[@]}" kill-session -t "=$session"
        ;;
    restart-mcp)
        exec "${mux[@]}" respawn-pane -k -t "$window.0" "$mcp_command"
        ;;
    restart-tunnel)
        exec "${mux[@]}" respawn-pane -k -t "$window.1" "$tunnel_command"
        ;;
    *)
        printf 'Usage: %s [start|status|attach|stop|restart-mcp|restart-tunnel]\n' "$0" >&2
        exit 2
        ;;
esac
