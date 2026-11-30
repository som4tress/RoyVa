#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# READ-ONLY: what takes the space on the box's ROOT disk, biggest first (the generated files are only ~28 GB; ~/comfyui is 275 GB and ~/.cache 62 GB). Deletes nothing.
# Run:  ! bash ~/RoyVa/scripts/remote/box-space.sh
ssh ${BOX_SSH} "bash -s" <<'R'
echo "== ~/comfyui, biggest first =="; du -sh "$HOME"/comfyui/* "$HOME"/comfyui/data/* 2>/dev/null | sort -h | tail -12
echo; echo "== ~/comfyui/data/models (the OLD model copies on the root disk, if any), biggest first =="; du -sh "$HOME"/comfyui/data/models/* 2>/dev/null | sort -h | tail -8
echo; echo "== ~/.cache, biggest first =="; du -sh "$HOME"/.cache/* 2>/dev/null | sort -h | tail -8
echo; echo "== for each old model file on the root disk: is the SAME name+size already on the stripe? (only a hint, nothing is compared by content) =="
for f in $(find "$HOME/comfyui/data/models" -type f -size +500M 2>/dev/null | head -60); do
  b=$(basename "$f"); sz=$(stat -c %s "$f"); other=$(find /mnt/models -name "$b" -size "${sz}c" 2>/dev/null | head -1)
  echo "$(numfmt --to=iec $sz)  $b  -> $( [ -n "$other" ] && echo "ON STRIPE: $other" || echo "ONLY HERE" )"
done | sort -h | tail -40
R
