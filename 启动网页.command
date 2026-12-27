#!/bin/bash
# 双击启动投稿前审核系统。数据在 ~/preflight_data，关闭这个窗口即停止。
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
ENV="$HOME/.config/preflight/env"
ARGS=(--data "$HOME/preflight_data" --port 8899)
if [ ! -f "$ENV" ]; then echo "没有找到 $ENV，本次只做程序检查，不使用 AI。"
elif command -v claude >/dev/null; then ARGS+=(--agent deepseek --env-file "$ENV")      # Claude Code 做框架，模型用 DeepSeek
else echo "没有找到 claude 命令，改用不带对话的 AI 审读。安装 Claude Code 后可使用“问 AI”。"; ARGS+=(--llm deepseek --env-file "$ENV"); fi
(sleep 3; open "http://127.0.0.1:8899") &
exec .venv/bin/preflight serve "${ARGS[@]}"
