#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Run:  ! bash ~/RoyVa/scripts/remote/qwen-edit-place.sh
# fetch-qwen-edit.sh downloads into $HOME/comfyui/data/models, which is on / and is masked by the container's
# /mnt/models mount - so ComfyUI never sees it and / loses 21 GB. This moves the files onto the stripe
# (/mnt/models, where the other int8 models live) and frees / only after the copy is verified byte-for-byte in size.
# Safe to run twice; it skips whatever is already in place.
ssh ${BOX_SSH} 'bash -s' <<'EOS'
set -u
H="$HOME/comfyui/data/models"
T=/mnt/models                                             # the stripe: the only place models belong
FILES="diffusion_models/qwen_image_edit_2511_int8_convrot.safetensors vae/qwen_image_vae.safetensors"

mountpoint -q "$T" || { echo "FAIL: $T is not mounted - not moving anything"; exit 1; }
[ -s "$T/diffusion_models/qwen_image_2.1_int8_convrot.safetensors" ] || echo "note: the existing Qwen model is not on $T; continuing anyway"

echo "== before"; df -h / "$T" | grep -vE "^Filesystem" | sed 's/^/   /'
for f in $FILES; do
  s="$H/$f"; d="$T/$f"; mkdir -p "$(dirname "$d")"
  if [ -s "$d" ]; then
    echo "already on the stripe: ${f##*/}"
    [ -s "$s" ] && { echo "   removing the duplicate from /"; rm -f "$s"; }
    continue
  fi
  [ -s "$s" ] || { echo "MISSING from the download: $f"; continue; }
  n=$(stat -c%s "$s")
  echo "copying ${f##*/} ($((n / 1000000000)) GB) to the stripe"
  cp "$s" "$d.part" || { echo "   copy FAILED"; rm -f "$d.part"; continue; }
  m=$(stat -c%s "$d.part")
  if [ "$n" = "$m" ]; then mv "$d.part" "$d"; rm -f "$s"; echo "   done, freed / "
  else echo "   SIZE MISMATCH ($n vs $m): keeping the original, removing the partial copy"; rm -f "$d.part"; fi
done
echo "== after"; df -h / "$T" | grep -vE "^Filesystem" | sed 's/^/   /'
echo "== on the stripe now:"; ls -lh $(for f in $FILES; do echo "$T/$f"; done) 2>/dev/null
echo "== anything left in / :"; ls -lh $(for f in $FILES; do echo "$H/$f"; done) 2>/dev/null || echo "   nothing, good"
EOS
