#!/usr/bin/env bash
# usage: run.sh build | probe      (stage 1; runs the container with the GPU devices, no host packages involved)
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; W="$HOME/acestep-rocm"; mkdir -p "$W" "$W/cache" "$W/miopen-config"; cp "$D/probe.py" "$W/probe.py"
case "${1:-probe}" in
  build) docker build -t acestep-rocm-probe "$D" ;;
  probe) docker run --rm --device=/dev/kfd --device=/dev/dri --group-add video --group-add "$(getent group render | cut -d: -f3)" --ipc=host --security-opt seccomp=unconfined -v "$W:/work" acestep-rocm-probe python /work/probe.py ;;
  build-ace) docker build -f "$D/Dockerfile.ace" -t acestep-rocm "$D" ;;
  download) cp "$D/gen.py" "$W/gen.py"; docker run --rm --device=/dev/kfd --device=/dev/dri --group-add video --group-add "$(getent group render | cut -d: -f3)" --ipc=host -v "$W:/work" acestep-rocm acestep-download ;;
  gen) cp "$D/gen.py" "$W/gen.py"; docker run --rm --device=/dev/kfd --device=/dev/dri --group-add video --group-add "$(getent group render | cut -d: -f3)" --ipc=host --security-opt seccomp=unconfined ${ACE_ENV_ARGS} -e GEN_TAG="${GEN_TAG:-}" -v "$W:/work" -v "$W/cache:/root/.cache" -v "$W/miopen-config:/root/.config/miopen" -v "$D/../../remote/acestep-service:/svc:ro" acestep-rocm python /work/gen.py ;;
  leo) cp "$D/leo_song.py" "$W/leo_song.py"; docker run --rm --device=/dev/kfd --device=/dev/dri --group-add video --group-add "$(getent group render | cut -d: -f3)" --ipc=host --security-opt seccomp=unconfined ${ACE_ENV_ARGS} -e GEN_TAG="${GEN_TAG:-}" -v "$W:/work" -v "$W/cache:/root/.cache" -v "$W/miopen-config:/root/.config/miopen" acestep-rocm python /work/leo_song.py /opt/ace /work/checkpoints /work/out ;;
  *) echo "usage: run.sh build|probe|build-ace|download|gen|leo"; exit 2 ;;
esac
