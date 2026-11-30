#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Removes the huggingface cache on the 3090 box (~/.cache/huggingface, 29 GB: only the ACE-Step 1.5 music model, left over from when the song service ran on the box; it runs on the dev machine now, see HANDOFF).
# Refuses if a process on the box has anything under that folder open or a container mounts it. DRY RUN by default; "apply" deletes. The model can be downloaded again from huggingface if it is ever needed.
#   ! bash ~/RoyVa/scripts/remote/box-clean-hf.sh
#   ! bash ~/RoyVa/scripts/remote/box-clean-hf.sh apply
ssh ${BOX_SSH} "MODE=${1:-dry} bash -s" <<'R'
H="$HOME/.cache/huggingface"; [ -d "$H" ] || { echo "nothing to do: $H does not exist"; exit 0; }
echo "== what is there =="; du -sh "$H"/* 2>/dev/null; ls "$H/hub" 2>/dev/null
echo; echo "== is anything using it? =="
open=$(lsof +D "$H" 2>/dev/null | wc -l); procs=$(pgrep -af "ace.?step|acestep" | grep -v pgrep | wc -l)
mounts=$(docker ps -a --format '{{.Names}}' | while read -r c; do docker inspect -f '{{range .Mounts}}{{.Source}} {{end}}' "$c" | grep -q "\.cache" && echo "$c"; done | wc -l)
echo "open files: $open   ace-step processes: $procs   containers mounting ~/.cache: $mounts"
[ "$open" = 0 ] && [ "$procs" = 0 ] && [ "$mounts" = 0 ] || { echo "REFUSING: something uses it."; exit 1; }
if [ "$MODE" = apply ]; then rm -rf "$H"; echo "deleted."; df -h / | cat; else echo "(dry run: nothing deleted)"; fi
R
