#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Run:  ! bash ~/RoyVa/scripts/remote/qwen-edit-place.sh
# fetch-qwen-edit.sh downloads into $HOME/comfyui/data/models, but the int8 models live on the stripe (/mnt/models),
# which the container mounts over that path - so ComfyUI never sees them. This finds where the existing Qwen model
# really is and moves the new files next to it. Copies only what is missing; safe to run twice.
ssh ${BOX_SSH} 'bash -s' <<'EOS'
set -u
H="$HOME/comfyui/data/models"
echo "== where the working Qwen model lives:"
REF=$(ls -l /mnt/models/diffusion_models/qwen_image_2.1_int8_convrot.safetensors 2>/dev/null && echo /mnt/models) || true
for d in /mnt/models "$H"; do
  [ -s "$d/diffusion_models/qwen_image_2.1_int8_convrot.safetensors" ] && { TARGET="$d"; echo "  found in $d"; }
done
[ -n "${TARGET:-}" ] || { echo "could not find qwen_image_2.1_int8_convrot.safetensors anywhere: stop"; exit 1; }
echo "== new files as downloaded:"
ls -lh "$H/diffusion_models/qwen_image_edit_2511_int8_convrot.safetensors" "$H/vae/qwen_image_vae.safetensors" 2>/dev/null || true
if [ "$TARGET" = "$H" ]; then echo "already in the right place; nothing to move"; else
  echo "== moving into $TARGET (about 21 GB)"
  df -h "$TARGET" | tail -1
  mkdir -p "$TARGET/diffusion_models" "$TARGET/vae"
  for f in diffusion_models/qwen_image_edit_2511_int8_convrot.safetensors vae/qwen_image_vae.safetensors; do
    if [ -s "$TARGET/$f" ]; then echo "  already there: $f"
    elif [ -s "$H/$f" ]; then echo "  copying $f"; cp "$H/$f" "$TARGET/$f.part" && mv "$TARGET/$f.part" "$TARGET/$f" && rm -f "$H/$f" && echo "    done"
    else echo "  MISSING from the download: $f"; fi
  done
fi
echo "== final:"
ls -lh "$TARGET/diffusion_models/qwen_image_edit_2511_int8_convrot.safetensors" "$TARGET/vae/qwen_image_vae.safetensors" 2>/dev/null
EOS
