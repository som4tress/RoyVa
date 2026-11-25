#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Copies the one-file SVI Pro conditioning node to the 3090 box (no custom-node pack, no pip installs). It only loads when ComfyUI restarts. Run when the GPU is idle:
#   ! bash ~/RoyVa/scripts/remote/svi-node.sh            (copies the file)
#   ! bash ~/RoyVa/scripts/remote/comfy-up-default.sh    (restarts ComfyUI)
# Remove: ssh the box and delete ~/comfyui/data/custom_nodes/svi_pro_local.py, restart.
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ssh ${BOX_SSH} 'mkdir -p ~/comfyui/data/custom_nodes' && scp -q "$D/comfy-svi/svi_pro_local.py" ${BOX_SSH}:comfyui/data/custom_nodes/svi_pro_local.py && echo "copied to ~/comfyui/data/custom_nodes/svi_pro_local.py (not active until ComfyUI restarts)"
