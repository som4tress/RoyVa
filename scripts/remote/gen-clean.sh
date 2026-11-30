#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Cleans ComfyUI's GENERATED files on the 3090 box: deletes files older than DAYS (default 7; owner 2026-11-30) in the stripe's /mnt/models/comfy-gen/{output,input,temp} (where ComfyUI writes after comfy-up-stripe.sh)
# and, once, the old generated files still on the root disk (~/comfyui/data/{output,input}). Models, custom nodes and user data are never touched.
#   ! bash ~/RoyVa/scripts/remote/gen-clean.sh            DRY RUN: lists how many files and GB it WOULD delete, deletes nothing
#   ! bash ~/RoyVa/scripts/remote/gen-clean.sh apply      deletes
#   ! bash ~/RoyVa/scripts/remote/gen-clean.sh cron       installs a daily 04:15 user crontab line that runs the same cleanup on the box (no sudo)
DAYS="${DAYS:-7}"; MODE="${1:-dry}"
ssh ${BOX_SSH} "DAYS=$DAYS MODE=$MODE bash -s" <<'R'
DIRS="/mnt/models/comfy-gen/output /mnt/models/comfy-gen/input /mnt/models/comfy-gen/temp $HOME/comfyui/data/output $HOME/comfyui/data/input $HOME/comfyui/data/temp"
if [ "$MODE" = cron ]; then
  LINE="15 4 * * * for d in /mnt/models/comfy-gen/output /mnt/models/comfy-gen/input /mnt/models/comfy-gen/temp $HOME/comfyui/data/output $HOME/comfyui/data/input $HOME/comfyui/data/temp; do [ -d \$d ] && find \$d -type f -mtime +$DAYS -delete; done  # comfy-gen cleanup"
  ( crontab -l 2>/dev/null | grep -v "comfy-gen cleanup"; echo "$LINE" ) | crontab - && echo "installed:" && crontab -l | grep "comfy-gen cleanup"; exit 0
fi
tot=0
for d in $DIRS; do
  [ -d "$d" ] || continue
  n=$(find "$d" -type f -mtime +$DAYS | wc -l); b=$(find "$d" -type f -mtime +$DAYS -printf '%s\n' | awk '{s+=$1} END{printf "%.1f", s/1e9}')
  echo "$d: $n files older than $DAYS days, $b GB"
  [ "$MODE" = apply ] && find "$d" -type f -mtime +$DAYS -delete
done
[ "$MODE" = apply ] && { echo "deleted."; df -h / /mnt/models | cat; } || echo "(dry run: nothing deleted)"
R
