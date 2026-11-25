# Stage 1 of the ACE-Step-on-this-machine probe: does AMD's gfx1151 PyTorch see the Strix Halo GPU and compute correctly? Everything lives in this image and in ~/acestep-rocm (mounted at /work); the host's Python and system packages are not touched.
# The index below is AMD's nightly gfx1151 index named in https://github.com/ROCm/TheRock/issues/9198 (a user report, not verified by us until this build works).
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libnuma1 libdrm2 libelf1 && rm -rf /var/lib/apt/lists/*
# AMD's index only (it carries torch, numpy and the ROCm runtime libraries itself): with PyPI as an extra index pip picked PyPI's newer CUDA build (2.15.0+cu132) over the ROCm one.
RUN pip install --no-cache-dir torch numpy --index-url https://rocm.nightlies.amd.com/v2/gfx1151/
# a system library the ROCm runtime loads at start (separate layer so the big pip layer above stays cached)
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 libdrm-amdgpu1 && rm -rf /var/lib/apt/lists/*
WORKDIR /work
