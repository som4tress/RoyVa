#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# The ACE-Step music service on the 3090 box: a song generated per video (the agent calls it; the local library is only the fallback). One mode per run, in this order:
#   ! bash ~/RoyVa/scripts/remote/acestep-service.sh install   (copies service.py to ~/acestep/service on the box, makes a token; starts nothing)
#   ! bash ~/RoyVa/scripts/remote/acestep-service.sh token     (copies the token into agents/img_video/config.local.toml as [music] service_token)
#   ! bash ~/RoyVa/scripts/remote/acestep-service.sh start     (starts the service; it holds NO GPU memory while idle)
#   ! bash ~/RoyVa/scripts/remote/acestep-service.sh test      (asks for a 20 s instrumental, saves it to ~/RoyVa/runtime/music-audition/service_test.wav, prints the timing; a 409 means ComfyUI holds too much GPU memory)
#   ! bash ~/RoyVa/scripts/remote/acestep-service.sh status | stop
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; PORT="${ACE_PORT:-8199}"; LOCALCFG="$D/../../agents/img_video/config.local.toml"
case "${1:-status}" in
  install) ssh ${BOX_SSH} 'mkdir -p ~/acestep/service' && scp -q "$D/acestep-service/service.py" ${BOX_SSH}:acestep/service/service.py && ssh ${BOX_SSH} "bash -s install" < "$D/acestep-service/remote.sh" ;;
  start|stop|status) ssh ${BOX_SSH} "ACE_PORT=$PORT bash -s $1" < "$D/acestep-service/remote.sh" ;;
  token)
    T=$(ssh ${BOX_SSH} 'cat ~/acestep/service/token') || exit 1; [ -n "$T" ] || { echo "no token on the box: run install first"; exit 1; }
    python3 - "$LOCALCFG" "$T" <<'PY'
import re, sys
p, t = sys.argv[1], sys.argv[2]
try: s = open(p).read()
except OSError: s = ""
s = re.sub(r'(?m)^service_token\s*=.*\n?', '', s)
if re.search(r'(?m)^\[music\]\s*$', s): s = re.sub(r'(?m)^\[music\]\s*$', '[music]\nservice_token = "%s"' % t, s, count=1)
else: s = s.rstrip("\n") + ('\n\n' if s.strip() else '') + '[music]\nservice_token = "%s"\n' % t
open(p, "w").write(s); print("service_token written to", p)
PY
    ;;
  test)
    mkdir -p "$HOME/RoyVa/runtime/music-audition"; T=$(ssh ${BOX_SSH} 'cat ~/acestep/service/token') || exit 1
    echo "asking for a 20 s instrumental (model load about 50 s + generation about 10 s)..."
    t0=$(date +%s); code=$(curl -s -m 400 -o "$HOME/RoyVa/runtime/music-audition/service_test.wav" -w '%{http_code}' -H "X-Token: $T" -H 'Content-Type: application/json' \
      -d '{"caption": "calm romantic instrumental, soft piano and gentle strings, no drums", "lyrics": "", "seconds": 20}' "http://${BOX_HOST}:${PORT}/generate")
    echo "HTTP $code in $(( $(date +%s) - t0 )) s"
    if [ "$code" = 200 ]; then ls -la "$HOME/RoyVa/runtime/music-audition/service_test.wav"; else echo "answer: $(head -c 300 "$HOME/RoyVa/runtime/music-audition/service_test.wav")"; fi ;;
  *) echo "usage: acestep-service.sh install|token|start|test|status|stop"; exit 2 ;;
esac
