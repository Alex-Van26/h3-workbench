#!/bin/bash
# Qwen3-VL-32B 本地提示词引擎（llama.cpp / Metal）
# 用法: ./qwen3vl-server.sh start|stop|status|restart
# 接口: http://127.0.0.1:8080  (OpenAI 兼容 /v1/chat/completions, /v1/models)
#
# 契约（与 Qwen3-VL-32B-本地服务手册.md 一致）：
#   - 模型别名 qwen3-vl-32b（API 的 model 字段）
#   - 总上下文 32768，2 槽并行，每槽 16384
#   - stop 按端口定位进程，不做广域 pkill
# 兼容性补充：
#   - 老版本 llama-server 不认 --alias 时不传该参数，避免起不来
#   - 健康检查兼容无 /health 的构建，回退探测 /v1/models
#   - 所有常量可用 H3_QWEN_* 环境变量覆盖（沙箱内可改日志路径）

LLAMA_DIR="${LLAMA_DIR:-$HOME/Applications/llama.cpp}"
MODEL="${H3_QWEN_MODEL:-$HOME/Models/Qwen3-VL-32B/Qwen3-VL-32B-Instruct-UD-Q4_K_XL.gguf}"
MMPROJ="${H3_QWEN_MMPROJ:-$HOME/Models/Qwen3-VL-32B/mmproj-F16.gguf}"
PORT="${H3_QWEN_PORT:-8080}"
CTX="${H3_QWEN_CTX:-32768}"
PARALLEL="${H3_QWEN_PARALLEL:-2}"
ALIAS="${H3_QWEN_ALIAS:-qwen3-vl-32b}"
LOG="${H3_QWEN_LOG:-$HOME/Library/Logs/qwen3vl-server.log}"
LLAMA_SERVER="$LLAMA_DIR/llama-server"

supports_alias() {
  "$LLAMA_SERVER" --help 2>&1 | grep -q -- '--alias'
}

healthy() {
  curl -s --max-time 2 "http://127.0.0.1:$PORT/health" 2>/dev/null | grep -q ok && return 0
  curl -s --max-time 2 "http://127.0.0.1:$PORT/v1/models" 2>/dev/null | grep -q '"id"' && return 0
  return 1
}

start() {
  if healthy; then
    echo "已在运行: http://127.0.0.1:$PORT"; return 0
  fi
  [ -x "$LLAMA_SERVER" ] || { echo "找不到 $LLAMA_SERVER"; return 1; }
  [ -f "$MODEL" ] || { echo "找不到模型 $MODEL"; return 1; }
  [ -f "$MMPROJ" ] || { echo "找不到 mmproj $MMPROJ"; return 1; }

  local extra=()
  if [ -n "$ALIAS" ] && supports_alias; then
    extra+=(--alias "$ALIAS")
  fi
  nohup "$LLAMA_SERVER" \
    -m "$MODEL" --mmproj "$MMPROJ" \
    -c "$CTX" --parallel "$PARALLEL" \
    -ngl 99 -fa on --jinja \
    --host 127.0.0.1 --port "$PORT" --no-webui \
    "${extra[@]}" \
    > "$LOG" 2>&1 &
  echo "启动中 (pid $!)，日志: $LOG"
  for i in $(seq 1 60); do
    sleep 2
    if healthy; then
      echo "就绪，耗时约 $((i*2))s -> http://127.0.0.1:$PORT/v1 (alias=$ALIAS, slots=$PARALLEL)"
      return 0
    fi
  done
  echo "启动超时，请查看日志: $LOG"; return 1
}

stop() {
  local pid
  pid=$(lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null | head -1)
  if [ -z "$pid" ]; then
    # 回退：只匹配本服务，避免误杀其他 llama.cpp 实例
    pid=$(pgrep -f "llama-server.*Qwen3-VL-32B" 2>/dev/null | head -1)
  fi
  if [ -z "$pid" ]; then echo "未在运行"; return 0; fi
  kill "$pid" 2>/dev/null
  for _ in $(seq 1 15); do
    kill -0 "$pid" 2>/dev/null || { echo "已停止 (pid $pid)"; return 0; }
    sleep 1
  done
  kill -9 "$pid" 2>/dev/null && echo "已强制停止 (pid $pid)"
}

status() {
  if healthy; then
    echo "运行中 → http://127.0.0.1:$PORT/v1"
    curl -s "http://127.0.0.1:$PORT/props" 2>/dev/null | head -c 200; echo
  else
    echo "未运行"
  fi
}

case "$1" in
  start) start ;;
  stop) stop ;;
  status) status ;;
  restart) stop; sleep 2; start ;;
  *) echo "用法: $0 start|stop|status|restart" ;;
esac
