#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Removes ACE-Step from the 3090 box (the songs now run on the owner's own machine). Two modes, in this order:
#   ! bash ~/RoyVa/scripts/remote/acestep-remove.sh check    (read-only: what would be removed, its size, whether the music service is still running)
#   ! bash ~/RoyVa/scripts/remote/acestep-remove.sh remove   (stops the music service, then deletes ~/acestep and /mnt/models/acestep; touches nothing else; prints the free space before and after)
# Not touched: ComfyUI, its models, its container, the other folders on the stripe.
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-check}" in
  check|remove) ssh ${BOX_SSH} "bash -s $1" <<'REMOTE'
MODE="$1"; A="$HOME/acestep"; STRIPE="/mnt/models/acestep"
show() { for d in "$A" "$STRIPE"; do if [ -e "$d" ]; then printf '%-28s %s\n' "$d" "$(du -sh "$d" </dev/null 2>/dev/null | cut -f1)"; else echo "(not there) $d"; fi; done; df -h "$HOME" /mnt/models </dev/null 2>/dev/null | awk 'NR==1 || /\//'; }
alive() { [ -s "$A/service/pid" ] && kill -0 "$(cat "$A/service/pid")" 2>/dev/null; }
case "$MODE" in
  check) show; alive && echo "the music service IS running (pid $(cat "$A/service/pid")); remove will stop it" || echo "the music service is not running" ;;
  remove)
    echo "== before"; show
    if alive; then kill "$(cat "$A/service/pid")" </dev/null; sleep 2; pkill -P "$(cat "$A/service/pid")" </dev/null 2>/dev/null; echo "music service stopped"; fi
    [ "$A" = "$HOME/acestep" ] && [ -d "$A" ] && rm -rf -- "$A" && echo "removed $A"
    [ "$STRIPE" = "/mnt/models/acestep" ] && [ -d "$STRIPE" ] && rm -rf -- "$STRIPE" && echo "removed $STRIPE"
    echo "== after"; show ;;
esac
REMOTE
  ;;
  *) echo "usage: acestep-remove.sh check|remove"; exit 2 ;;
esac
