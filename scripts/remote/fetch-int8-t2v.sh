#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Wan 2.2 TEXT-to-video test files for the 3090 box (about 30 GB: INT8 ConvRot high + low noise 14.5 GB each, plus the two 4-step LoRAs 0.6 GB each). Goes to the stripe, /mnt/models, where ComfyUI reads its models. Resumable; touches nothing else; does not use the GPU.
#   ! bash ~/RoyVa/scripts/remote/fetch-int8-t2v.sh check   (read-only: free space on the stripe and which of these files are already there)
#   ! bash ~/RoyVa/scripts/remote/fetch-int8-t2v.sh get     (downloads them; refuses if the stripe has less than 40 GB free)
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-check}" in
  check) ssh ${BOX_SSH} 'mountpoint /mnt/models; df -h /mnt/models | tail -1; ls -la /mnt/models/diffusion_models 2>/dev/null | grep -i "t2v" || echo "no t2v diffusion models yet"; ls -la /mnt/models/loras 2>/dev/null | grep -i "t2v" || echo "no t2v loras yet"' ;;
  get) ssh ${BOX_SSH} 'mountpoint -q /mnt/models || { echo "the stripe is not mounted: stop"; exit 1; }; free=$(df -BG --output=avail /mnt/models | tail -1 | tr -dc 0-9); [ "$free" -ge 40 ] || { echo "only ${free} GB free on /mnt/models: stop"; exit 1; }; COMFY_MODELS=/mnt/models SKIP_BASE_TE=1 bash -s t2v' < "$D/fetch-wan.sh" ;;
  *) echo "usage: fetch-int8-t2v.sh check|get"; exit 2 ;;
esac
