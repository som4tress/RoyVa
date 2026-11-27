#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Run:  ! bash ~/RoyVa/scripts/remote/fetch-qwen-edit.sh
# Qwen-Image-Edit 2511 (int8, 20.5 GB) + the Qwen-Image VAE (254 MB). The qwen_2.5_vl_7b text encoder is already on the box.
# This is the only open model with per-reference binding: its ComfyUI encoder labels each reference "Picture 1/2/3", so a prompt can address them separately.
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Models belong on the stripe (/mnt/models), never on / : the container mounts the stripe over the home models dir.
ssh ${BOX_SSH} 'mountpoint -q /mnt/models || { echo "/mnt/models is not mounted: stop"; exit 1; }; free=$(df -BG --output=avail /mnt/models | tail -1 | tr -dc 0-9); [ "$free" -ge 25 ] || { echo "only ${free} GB free on the stripe: stop"; exit 1; }; COMFY_MODELS=/mnt/models SKIP_BASE_TE=1 bash -s qwen-edit' < "$D/fetch-wan.sh"
