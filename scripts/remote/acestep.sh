#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# ACE-Step music audition on the 3090 box. One mode per run, in this order:
#   ! bash ~/RoyVa/scripts/remote/acestep.sh check      (read-only: GPU, tools, disk, weights licence)
#   ! bash ~/RoyVa/scripts/remote/acestep.sh install    (own folder ~/acestep on the box: uv, repo, venv, ~10 GB models; resumable)
#   ! bash ~/RoyVa/scripts/remote/acestep.sh audition   (uses the GPU, one cue at a time; refuses if >14 GB of VRAM is in use)
#   ! bash ~/RoyVa/scripts/remote/acestep.sh song       (Leo song with vocals, 2 variants; same GPU rule)
#   ! bash ~/RoyVa/scripts/remote/acestep.sh audit      (read-only: what lives off the stripe: model folders, docker images)
#   ! bash ~/RoyVa/scripts/remote/acestep.sh stripe     (copies ACE checkpoints to /mnt/models/acestep and rebuilds its venv there; resumable; deletes nothing)
#   ! bash ~/RoyVa/scripts/remote/acestep.sh library    (one-time: 12 instrumental mood tracks of 120 s for the pipeline's music step; same GPU rule)
#   ! bash ~/RoyVa/scripts/remote/acestep.sh fetch-library   (copies them to ~/RoyVa/runtime/music/)
#   ! bash ~/RoyVa/scripts/remote/acestep.sh fetch      (copies the generated wavs to ~/RoyVa/runtime/music-audition/)
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-check}" in
  fetch-library)
    mkdir -p "$HOME/RoyVa/runtime/music"
    rsync -av "${BOX_SSH}:acestep/out/library/" "$HOME/RoyVa/runtime/music/" ;;
  fetch)
    mkdir -p "$HOME/RoyVa/runtime/music-audition"
    rsync -av "${BOX_SSH}:acestep/out/" "$HOME/RoyVa/runtime/music-audition/" ;;
  check|install|audition|song|library|stripe|audit)
    ssh ${BOX_SSH} "bash -s $1" < "$D/acestep-remote.sh" ;;
  *) echo "usage: acestep.sh check|install|audition|song|library|stripe|audit|fetch|fetch-library"; exit 2 ;;
esac
