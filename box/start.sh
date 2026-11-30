#!/bin/sh
set -eu
cd "$(dirname "$0")"
docker run -d --name comfyui --restart unless-stopped --gpus all \
  --env USER=<user> --env LOGNAME=<user> --env TORCHINDUCTOR_CACHE_DIR=/data/user/.cache/torchinductor --user "$(id -u):$(id -g)" --security-opt no-new-privileges:true \
  --cap-drop ALL --shm-size 1g --log-opt max-size=10m --log-opt max-file=3 \
  -p 8188:8188 -v "$PWD/data:/data" comfyui-local:v0.42.1 python main.py --listen 0.0.0.0 --port 8188 --base-directory /data --extra-model-paths-config /opt/extra_paths.yaml --disable-dynamic-vram --disable-cuda-malloc
