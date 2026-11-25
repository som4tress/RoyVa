#!/usr/bin/env bash
# Runs ON the 3090 box (fed through `ssh ... bash -s <mode>` by acestep-service.sh). Do NOT source _box.sh here.
# Modes: install | start | stop | status. The service is the owner's working ACE-Step code behind one HTTP door (service.py). No sudo, nothing in ComfyUI or its container is touched.
# Every command that could read stdin is given </dev/null, because this script itself arrives on stdin.
MODE="${1:-status}"
A="$HOME/acestep"; REPO="$A/ACE-Step-1.5"; CK="$A/checkpoints"; STRIPE="/mnt/models/acestep"
if [ -f "$STRIPE/.ready" ]; then CK="$STRIPE/checkpoints"; export UV_PROJECT_ENVIRONMENT="$STRIPE/venv"; fi
export PATH="$HOME/.local/bin:$PATH"
S="$A/service"; PORT="${ACE_PORT:-8199}"; MAXUSED="${ACE_MAX_USED_MIB:-9000}"
mkdir -p "$S"
alive() { [ -s "$S/pid" ] && kill -0 "$(cat "$S/pid")" 2>/dev/null; }
health() { curl -s -m 10 -H "X-Token: $(cat "$S/token" 2>/dev/null)" "http://127.0.0.1:$PORT/health" </dev/null; }
case "$MODE" in
  install)
    [ -f "$S/service.py" ] || { echo "STOP: service.py was not copied (run acestep-service.sh install from the owner's machine)"; exit 1; }
    if [ ! -s "$S/token" ]; then python3 -c "import secrets; print(secrets.token_urlsafe(24))" </dev/null > "$S/token"; chmod 600 "$S/token"; echo "token created"; else echo "token already there"; fi
    [ -d "$REPO" ] && [ -d "$CK" ] && echo "ACE-Step install found: $REPO, checkpoints $CK" || echo "WARNING: ACE-Step is not installed here (run acestep.sh install first)"
    echo "installed in $S" ;;
  start)
    [ -d "$REPO" ] && [ -d "$CK" ] || { echo "STOP: ACE-Step is not installed (acestep.sh install)"; exit 1; }
    [ -s "$S/token" ] || { echo "STOP: run install first"; exit 1; }
    if alive; then echo "already running (pid $(cat "$S/pid"))"; health; echo; exit 0; fi
    cd "$REPO" || exit 1
    ACE_PORT="$PORT" ACE_MAX_USED_MIB="$MAXUSED" ACE_TOKEN_FILE="$S/token" ACE_ROOT="$REPO" ACE_CHECKPOINTS="$CK" ACE_OUT="$S/out" \
      nohup setsid uv run python "$S/service.py" </dev/null >> "$S/service.log" 2>&1 &
    echo $! > "$S/pid"; mkdir -p "$S/out"
    for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do sleep 2; h=$(health); [ -n "$h" ] && break; done
    if [ -n "$h" ]; then echo "started (pid $(cat "$S/pid")): $h"; else echo "did not answer in 30 s; last log lines:"; tail -8 "$S/service.log"; fi ;;
  stop)
    if alive; then kill "$(cat "$S/pid")" && echo "stopped"; pkill -P "$(cat "$S/pid")" 2>/dev/null; rm -f "$S/pid"; else echo "not running"; fi ;;
  status)
    if alive; then echo "running (pid $(cat "$S/pid"))"; health; echo; else echo "not running"; fi
    echo "GPU:"; nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader </dev/null
    echo "last log lines:"; tail -5 "$S/service.log" 2>/dev/null ;;
  *) echo "usage: bash -s install|start|stop|status"; exit 2 ;;
esac
