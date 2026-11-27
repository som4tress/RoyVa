#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Run:  ! bash ~/RoyVa/scripts/remote/fetch-qwen-edit.sh
# Qwen-Image-Edit 2511 (int8, 20.5 GB) + the Qwen-Image VAE (254 MB). The qwen_2.5_vl_7b text encoder is already on the box.
# This is the only open model with per-reference binding: its ComfyUI encoder labels each reference "Picture 1/2/3", so a prompt can address them separately.
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ssh ${BOX_SSH} "bash -s qwen-edit" < "$D/fetch-wan.sh"
