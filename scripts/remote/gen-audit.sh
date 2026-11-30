#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# READ-ONLY audit of where ComfyUI's GENERATED files live on the 3090 box (pictures, clips, latents, uploaded inputs, temp) and how much room they take on the root disk,
# so that they can be moved to the striped drive (/mnt/models). Changes nothing, deletes nothing.
# It ALSO audits the CODE on the box (ComfyUI, its custom nodes, the guard, launchers, images) and compares it with the copies tracked in this repo, so drift shows up.
# Run:  ! bash ~/RoyVa/scripts/remote/gen-audit.sh
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GUARD_SHA=$(sha256sum "$D/comfy-prompt-guard/prompt_length_guard.py" | cut -c1-16); SVI_SHA=$(sha256sum "$D/comfy-svi/svi_pro_local.py" | cut -c1-16)
ssh ${BOX_SSH} "GUARD_SHA=$GUARD_SHA SVI_SHA=$SVI_SHA bash -s" <<'R'
echo "== disks =="; df -h / /mnt/models 2>/dev/null
echo; echo "== what the ComfyUI container mounts (source -> destination, mode) =="
docker inspect -f '{{range .Mounts}}{{.Source}} -> {{.Destination}} ({{.Mode}}){{"\n"}}{{end}}' comfyui-limited 2>&1
echo; echo "== how ComfyUI was started (the output / input / temp / base directory flags) =="
docker inspect -f '{{json .Config.Cmd}} {{json .Config.Entrypoint}}' comfyui-limited 2>&1 | tr ',' '\n' | grep -E "directory|base|extra|listen|port"
echo; echo "== generated folders on the ROOT disk (size, newest file, file count) =="
for d in "$HOME/comfyui/data/output" "$HOME/comfyui/data/input" "$HOME/comfyui/data/temp" "$HOME/comfyui/data/user"; do
  [ -d "$d" ] || { echo "$d: missing"; continue; }
  echo "$d: $(du -sh "$d" 2>/dev/null | cut -f1), $(find "$d" -type f 2>/dev/null | wc -l) files, newest: $(find "$d" -type f -printf '%TY-%Tm-%Td %TH:%TM\n' 2>/dev/null | sort | tail -1)"
  du -sh "$d"/* 2>/dev/null | sort -h | tail -4
done
echo; echo "== the same folders by age (how much is older than 3 / 14 days) =="
for d in "$HOME/comfyui/data/output" "$HOME/comfyui/data/input" "$HOME/comfyui/data/temp"; do
  [ -d "$d" ] || continue
  echo "$d: >3d $(find "$d" -type f -mtime +3 -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{printf "%.1f GB", s/1e9}'), >14d $(find "$d" -type f -mtime +14 -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{printf "%.1f GB", s/1e9}')"
done
echo; echo "== other things that grow on the root disk =="
du -sh "$HOME/.cache" "$HOME/comfyui" 2>/dev/null
docker system df 2>&1 | head -8
echo; echo "== is the stripe writable by this user, and what is on it =="
ls -ld /mnt/models; touch /mnt/models/.write_probe 2>&1 && echo "writable: yes" && rm -f /mnt/models/.write_probe || echo "writable: NO (needs sudo/chown once)"
du -sh /mnt/models/* 2>/dev/null | sort -h | tail -6

echo; echo "================ CODE ON THE BOX (what is NOT in the RoyVa repo unless noted) ================"
echo; echo "== docker images and the running ComfyUI container =="
docker images --format '{{.Repository}}:{{.Tag}}  {{.ID}}  created {{.CreatedSince}}  {{.Size}}' 2>&1 | head -12
docker ps --format '{{.Names}}  {{.Image}}  up {{.RunningFor}}' 2>&1
echo; echo "== ComfyUI version and where its code is inside the container =="
docker exec comfyui-limited sh -c 'cd /opt/ComfyUI 2>/dev/null || cd /app 2>/dev/null || cd "$(dirname "$(find / -name main.py -path "*ComfyUI*" 2>/dev/null | head -1)")"; pwd; cat comfyui_version.py 2>/dev/null | head -3; (git log -1 --format="git: %h %ad %s" 2>/dev/null || echo "git: no repository in the container")' 2>&1 | head -8
echo; echo "== custom nodes installed (name, size, git commit if any) =="
docker exec comfyui-limited sh -c 'for d in $(find / -maxdepth 4 -type d -name custom_nodes 2>/dev/null | head -3); do echo "-- $d"; ls -1 "$d" | head -30; done' 2>&1 | head -40
echo; echo "== node / guard files on the box vs the copies tracked in the repo (first 16 hex of sha256) =="
echo "repo: prompt_length_guard.py $GUARD_SHA   svi_pro_local.py $SVI_SHA"
for f in prompt_length_guard.py svi_pro_local.py; do
  for p in $(find "$HOME/comfyui" /opt /srv -maxdepth 6 -name "$f" 2>/dev/null | head -4); do echo "box: $f $(sha256sum "$p" | cut -c1-16)  $p"; done
  docker exec comfyui-limited sh -c "for p in \$(find / -name $f -not -path '*/proc/*' 2>/dev/null | head -3); do echo \"in container: $f \$(sha256sum \$p | cut -c1-16)  \$p\"; done" 2>&1 | head -4
done
echo; echo "== loose scripts and git repositories in the box home (anything here is untracked by us) =="
ls -1 "$HOME" | head -40
find "$HOME" -maxdepth 3 -name .git -type d 2>/dev/null | head
echo; echo "== scheduled jobs and services that start things =="
crontab -l 2>&1 | head -10; systemctl list-units --type=service --state=running 2>/dev/null | grep -iE "docker|comfy|pihole" | head
echo; echo "== Python packages ComfyUI runs on (versions that matter) =="
docker exec comfyui-limited python -c "import torch;print('torch',torch.__version__,'cuda',torch.version.cuda)" 2>&1 | head -2
docker exec comfyui-limited sh -c 'pip list 2>/dev/null | grep -iE "^(torch|triton|sageattention|xformers|comfy|transformers|numpy) "' 2>&1 | head -10
R
