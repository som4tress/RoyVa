#!/usr/bin/env bash
# The song service on THIS machine's AMD GPU (a container with a restart policy: it comes back after a reboot or a crash, nothing to run per video). One-time setup, in this order:
#   ./acestep-local.sh token    (makes the token, writes [music] service_token and service_url into agents/img_video/config.local.toml)
#   ./acestep-local.sh start    (docker run -d --restart unless-stopped; models stay loaded; bound to 127.0.0.1 only)
#   ./acestep-local.sh test     (asks the service for a 20 s instrumental through the agent's own client)
#   ./acestep-local.sh status | stop | logs
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; R="$(cd "$D/../../.." && pwd)"; W="$HOME/acestep-rocm"; PORT="${ACE_PORT:-8199}"; NAME=acestep-song
LOCALCFG="$R/agents/img_video/config.local.toml"
case "${1:-status}" in
  token)
    mkdir -p "$W"; [ -s "$W/service-token" ] || { python3 -c "import secrets; print(secrets.token_urlsafe(24))" > "$W/service-token"; chmod 600 "$W/service-token"; echo "token created"; }
    python3 - "$LOCALCFG" "$(cat "$W/service-token")" "http://127.0.0.1:$PORT" <<'PY'
import re, sys
p, t, url = sys.argv[1:4]
try: s = open(p).read()
except OSError: s = ""
s = re.sub(r'(?m)^(service_token|service_url)\s*=.*\n?', '', s)
block = 'service_token = "%s"\nservice_url = "%s"\n' % (t, url)
if re.search(r'(?m)^\[music\]\s*$', s): s = re.sub(r'(?m)^\[music\]\s*$', '[music]\n' + block.rstrip("\n"), s, count=1)
else: s = s.rstrip("\n") + ('\n\n' if s.strip() else '') + '[music]\n' + block
open(p, "w").write(s); print("service_token and service_url written to", p)
PY
    ;;
  start)
    [ -s "$W/service-token" ] || { echo "run: $0 token"; exit 1; }
    [ -d "$W/checkpoints" ] || { echo "no checkpoints in $W (run.sh download first)"; exit 1; }
    mkdir -p "$W/service-out" "$W/cache" "$W/miopen-config"
    docker rm -f "$NAME" >/dev/null 2>&1
    docker run -d --name "$NAME" --restart unless-stopped \
      --device=/dev/kfd --device=/dev/dri --group-add video --group-add "$(getent group render | cut -d: -f3)" --ipc=host --security-opt seccomp=unconfined \
      -p 127.0.0.1:$PORT:$PORT \
      -e ACE_PORT=$PORT -e ACE_HOST=0.0.0.0 -e ACE_MAX_USED_MIB=0 -e ACE_KEEP_LOADED=1 -e ACE_TOKEN_FILE=/work/service-token -e ACE_ROOT=/opt/ace -e ACE_CHECKPOINTS=/work/checkpoints -e ACE_OUT=/work/service-out \
      -e ACESTEP_ROCM_DTYPE=bfloat16 -e MIOPEN_FIND_MODE=FAST \
      -v "$W:/work" -v "$W/cache:/root/.cache" -v "$W/miopen-config:/root/.config/miopen" -v "$R/scripts/remote/acestep-service:/svc:ro" \
      acestep-rocm python /svc/service.py
    for i in $(seq 1 20); do sleep 1; curl -s -m 3 -H "X-Token: $(cat "$W/service-token")" "http://127.0.0.1:$PORT/health" && { echo; break; }; done ;;
  stop) docker rm -f "$NAME" ;;
  status) docker ps -a --filter name=$NAME --format '{{.Names}}  {{.Status}}  {{.Ports}}'; curl -s -m 3 -H "X-Token: $(cat "$W/service-token" 2>/dev/null)" "http://127.0.0.1:$PORT/health"; echo ;;
  logs) docker logs --tail 30 "$NAME" ;;
  test)
    cd "$R/agents/img_video" && python3 - <<'PY'
import sys, time; sys.path.insert(0, ".")
from pathlib import Path
from img_video import config, songgen
cfg, _ = config.load(); t = time.time()
p = songgen.generate(cfg, "calm romantic instrumental, soft piano and gentle strings, no drums", "", 20, Path("/tmp/acestep_local_test.wav"))
print(f"ok: {p} {p.stat().st_size} bytes in {time.time() - t:.1f} s (the first song also loads the models)")
PY
    ;;
  *) echo "usage: $0 token|start|test|status|stop|logs"; exit 2 ;;
esac
