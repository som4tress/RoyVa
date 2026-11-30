#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# The "safe steps" on the box's root disk: (1) the pip and uv caches (rebuilt on demand), (2) Docker images that no container uses (running or stopped) and the build cache.
# The huggingface cache (29 GB) is NOT touched: it is listed so the owner can decide. Models, custom nodes, user data are never touched.
# DRY RUN by default; "apply" deletes.
#   ! bash ~/RoyVa/scripts/remote/box-safe-clean.sh
#   ! bash ~/RoyVa/scripts/remote/box-safe-clean.sh apply
ssh ${BOX_SSH} "MODE=${1:-dry} bash -s" <<'R'
echo "== caches (rebuilt on demand) =="; du -sh "$HOME/.cache/pip" "$HOME/.cache/uv" 2>/dev/null
echo; echo "== docker: images used by NO container (running or stopped) =="
used=$(docker ps -a --format '{{.Image}}' | sort -u); all=$(docker images --format '{{.Repository}}:{{.Tag}}' | grep -v '<none>' | sort -u)
unused=$(comm -23 <(echo "$all") <(echo "$used")); dangling=$(docker images -f dangling=true -q | wc -l)
echo "$unused" | while read -r i; do [ -n "$i" ] && echo "$i  $(docker image inspect -f '{{.Size}}' "$i" | numfmt --to=iec)"; done
echo "dangling layers: $dangling"; echo "images in use by a container (kept): $(echo "$used" | tr '\n' ' ')"
echo; echo "== huggingface cache (NOT touched; what is in it) =="; du -sh "$HOME"/.cache/huggingface/* 2>/dev/null | sort -h | tail -6; ls "$HOME"/.cache/huggingface/hub 2>/dev/null | head -12
if [ "$MODE" = apply ]; then
  rm -rf "$HOME/.cache/pip" "$HOME/.cache/uv"; echo "$unused" | while read -r i; do [ -n "$i" ] && docker image rm "$i" 2>&1 | tail -1; done
  docker image prune -f | tail -1; docker builder prune -f | tail -1; echo; df -h / | cat
else echo; echo "(dry run: nothing deleted)"; fi
R
