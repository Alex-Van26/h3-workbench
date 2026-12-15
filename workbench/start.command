#!/bin/sh
# H3 片场 · P0 只读工作台启动脚本（双击运行，或终端执行）
cd "$(dirname "$0")" || exit 1
echo "H3 片场 P0 · http://127.0.0.1:8199"
echo "关闭此窗口即停止服务（Ctrl+C）"
exec /usr/bin/python3 server.py --port 8199
