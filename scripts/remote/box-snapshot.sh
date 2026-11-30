#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Tracks what runs on the 3090 box that is NOT already code in this repo. READ-ONLY on the box; writes into the repo.
#   ! bash ~/RoyVa/scripts/remote/box-snapshot.sh          writes box/ (the small untracked files + manifest.txt + models.list) and regenerates docs/box-manifest.md. Then review `git diff` and commit.
#   ! bash ~/RoyVa/scripts/remote/box-snapshot.sh check    takes a fresh snapshot into a temp folder and DIFFS it against the committed box/: prints every difference (the drift), exit 1 if any.
# Copied from the box: ~/comfyui/{Dockerfile,start.sh,start-before-memory-fix.sh} (the base image's recipe), /opt/extra_paths.yaml from inside the container, the crontab (with $HOME written as ~),
# and a manifest: docker images, the running container's flags and mounts, ComfyUI and package versions, custom-node fingerprints, the NVIDIA driver, the models inventory (path + size).
# Refuses to write anything that looks like a secret (the repo is public). Paths and user names are written as ~ , never the real home folder.
D="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; R="$(cd "$D/../.." && pwd)"; MODE="${1:-write}"
if [ "$MODE" = check ]; then B="$(mktemp -d)"; else B="$R/box"; mkdir -p "$B"; fi
for f in Dockerfile start.sh start-before-memory-fix.sh; do ssh ${BOX_SSH} "cat ~/comfyui/$f 2>/dev/null" > "$B/$f"; [ -s "$B/$f" ] || rm -f "$B/$f"; done
ssh ${BOX_SSH} "docker exec comfyui-limited cat /opt/extra_paths.yaml 2>/dev/null" > "$B/extra_paths.yaml"; [ -s "$B/extra_paths.yaml" ] || rm -f "$B/extra_paths.yaml"
ssh ${BOX_SSH} 'crontab -l 2>/dev/null | grep -v "^#"' | sed 's#/home/[A-Za-z0-9_.-]*#~#g' > "$B/crontab.txt"
ssh ${BOX_SSH} "cd /mnt/models && find . -type f -not -path './lost+found/*' -not -path './_backup/*' -printf '%P\t%s\n' | sort" > "$B/models.list"
ssh ${BOX_SSH} "bash -s" > "$B/manifest.txt" <<'R'
H="$HOME"; clean() { sed "s#$H#~#g"; }
echo "[docker images]"; docker images --format '{{.Repository}}:{{.Tag}} {{.ID}}' | sort
echo "[running containers]"; docker ps --format '{{.Names}} {{.Image}}'
echo "[comfyui container: command]"; docker inspect -f '{{json .Config.Cmd}}' comfyui-limited 2>&1 | clean
echo "[comfyui container: mounts]"; docker inspect -f '{{range .Mounts}}{{.Source}} -> {{.Destination}} ({{if .RW}}rw{{else}}ro{{end}}){{"\n"}}{{end}}' comfyui-limited 2>&1 | clean
echo "[comfyui container: environment]"; docker inspect -f '{{range .Config.Env}}{{.}}{{"\n"}}{{end}}' comfyui-limited 2>&1 | grep -viE "token|secret|passw|key" | sort
echo "[comfyui container: limits]"; docker inspect -f 'memory={{.HostConfig.Memory}} cpu_shares={{.HostConfig.CpuShares}} nano_cpus={{.HostConfig.NanoCpus}} shm={{.HostConfig.ShmSize}} user={{.Config.User}} restart={{.HostConfig.RestartPolicy.Name}}' comfyui-limited 2>&1
echo "[comfyui version]"; docker exec comfyui-limited sh -c 'grep -h __version__ /opt/ComfyUI/comfyui_version.py' 2>&1
echo "[python packages]"; docker exec comfyui-limited sh -c 'pip list 2>/dev/null | grep -iE "^(torch|triton|sageattention|xformers|transformers|numpy|safetensors|accelerate|diffusers) "' 2>&1 | sed 's/  */ /g'
echo "[custom nodes in /data/custom_nodes: sha256 (first 16)]"; (cd "$H/comfyui/data/custom_nodes" && for f in *.py *.disabled; do [ -f "$f" ] && echo "$f $(sha256sum "$f" | cut -c1-16)"; done) 2>&1
echo "[nvidia]"; nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader 2>&1; echo "docker $(docker --version | cut -d' ' -f3 | tr -d ,)"; echo "kernel $(uname -r)"; . /etc/os-release; echo "os $PRETTY_NAME"
echo "[~/comfyui (names only, besides data)]"; ls -1 "$H/comfyui" | grep -v '^data$'
echo "[~/comfyui/data (names only)]"; ls -1 "$H/comfyui/data"
R
# the repo is public: the box's login name is written as <user>, never as itself
find "$B" -type f ! -name models.list -exec sed -i "s/$BOX_USER/<user>/g" {} +
# the custom nodes on the box against the copies tracked in this repo (scripts/remote/comfy-*/): any difference is reported
NODE_DIFF=0
while read -r f h; do
  case "$f" in *.py) src=$(find "$D" -name "$f" -not -path '*/__pycache__/*' | head -1); if [ -z "$src" ]; then echo "NODE NOT IN REPO: $f is on the box ($h) but no copy is tracked in scripts/remote/"; NODE_DIFF=1
    elif [ "$(sha256sum "$src" | cut -c1-16)" != "$h" ]; then echo "NODE DIFFERS: $f on the box is $h, the repo copy ${src#$R/} is $(sha256sum "$src" | cut -c1-16)"; NODE_DIFF=1; else echo "node ok: $f matches ${src#$R/}"; fi;; esac
done < <(sed -n '/^\[custom nodes/,/^\[/p' "$B/manifest.txt" | grep -v '^\[')
if grep -rIiE "(api[_-]?key|secret|passw(or)?d|token|BEGIN [A-Z ]*PRIVATE)" "$B" --exclude=models.list >/dev/null 2>&1; then echo "REFUSING: the snapshot contains something that looks like a secret:"; grep -rIiEn "(api[_-]?key|secret|passw(or)?d|token|BEGIN [A-Z ]*PRIVATE)" "$B" --exclude=models.list | cut -c1-120; [ "$MODE" = check ] || rm -rf "$B"; exit 1; fi
if [ "$MODE" = check ]; then
  if diff -r "$B" "$R/box"; then echo "NO DRIFT: the box matches the committed snapshot (box/)."; rm -rf "$B"; exit 0; else echo; echo "DRIFT: the lines above differ between the box ('<') and the committed snapshot ('>'). Update with: box-snapshot.sh (then commit)."; rm -rf "$B"; exit 1; fi
fi
python3 - "$R" <<'P'
import sys, datetime, pathlib
R = pathlib.Path(sys.argv[1]); B = R / "box"; raw = (B / "manifest.txt").read_text()
models = [l.split("\t") for l in (B / "models.list").read_text().splitlines() if l]
out = ["# 3090 box manifest", "", f"Generated by `scripts/remote/box-snapshot.sh` on {datetime.date.today()} from the live box. Do not edit by hand: re-run the script, review `git diff`, commit. `box-snapshot.sh check` lists drift between the box and `box/`.", "",
       "Files tracked in `box/`: " + ", ".join(f"`{p.name}`" for p in sorted(B.iterdir())) + "."]
open_fence = False
for line in raw.splitlines():
    if line.startswith("[") and line.endswith("]"):
        if open_fence: out.append("```")
        out += ["", f"## {line[1:-1]}", "", "```"]; open_fence = True
    else: out.append(line)
if open_fence: out.append("```")
tot = sum(int(s) for _, s in models)
out += ["", "## models on the stripe (inventory, `box/models.list`)", "", f"{len(models)} files, {tot/1e9:.0f} GB. Names and sizes only; the fetch scripts in `scripts/remote/` are how they get there. The stripe is RAID 0: keep a second copy off the box (`~/box-backup` on the dev machine)."]
(R / "docs" / "box-manifest.md").write_text("\n".join(out) + "\n")
print("wrote box/ and docs/box-manifest.md; review `git diff` and commit")
P
