FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 HOME=/data/user
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg libgl1 libglib2.0-0 ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/ComfyUI
RUN git clone --depth 1 --branch v0.42.1 https://github.com/Comfy-Org/ComfyUI.git .
RUN pip install torch==2.10.0 torchvision==0.25.0 --index-url https://download.pytorch.org/whl/cu128
RUN pip install -r requirements.txt
RUN printf 'persistent:\n  base_path: /data\n  custom_nodes: custom_nodes\n' > /opt/extra_paths.yaml
EXPOSE 8188
CMD ["python", "main.py", "--listen", "0.0.0.0", "--port", "8188", "--base-directory", "/data", "--extra-model-paths-config", "/opt/extra_paths.yaml"]
