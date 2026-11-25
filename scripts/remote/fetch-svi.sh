#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Stable Video Infinity 2.0 PRO LoRAs (HIGH + LOW, ~1.2 GB each) for long Wan 2.2 I2V videos. Goes to the stripe /mnt/models/loras. Resumable; no GPU.
#   ! bash ~/RoyVa/scripts/remote/fetch-svi.sh check
#   ! bash ~/RoyVa/scripts/remote/fetch-svi.sh get
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-check}" in
  check) ssh ${BOX_SSH} 'mountpoint /mnt/models; df -h /mnt/models | tail -1; ls -la /mnt/models/loras 2>/dev/null | grep -i svi || echo "no SVI loras yet"' ;;
  get) ssh ${BOX_SSH} 'mountpoint -q /mnt/models || { echo "the stripe is not mounted: stop"; exit 1; }; COMFY_MODELS=/mnt/models SKIP_BASE_TE=1 bash -s svi' < "$D/fetch-wan.sh" ;;
  *) echo "usage: fetch-svi.sh check|get"; exit 2 ;;
esac
