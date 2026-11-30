#!/usr/bin/env bash
. "$(dirname "${BASH_SOURCE[0]}")/_box.sh"
# Step 3 of 3. Frees the OLD model copies on the box's root disk (~/comfyui/data/models, ~248 GB). Refuses unless:
#   - the backup was verified on this machine (~/box-backup/models.verified, written by box-backup-verify.sh), and
#   - every file under the old folder also exists on the stripe with the same relative path and size (nothing exists ONLY in the old folder).
# DRY RUN by default: lists what would go. Only "apply" deletes (files only; the folders stay, because the stripe is mounted over /data/models inside the container).
# Run:  ! bash ~/RoyVa/scripts/remote/box-free-old-models.sh          (dry run)
#       ! bash ~/RoyVa/scripts/remote/box-free-old-models.sh apply
#       ! bash ~/RoyVa/scripts/remote/box-free-old-models.sh apply no-backup    (owner 2026-11-30: "yes accept the risk": delete BEFORE the backup is verified here. The models then exist only on the RAID 0 stripe until the tar has been copied and checked.)
if [ -f "$HOME/box-backup/models.verified" ]; then echo "backup verified: $(cat "$HOME/box-backup/models.verified")"
elif [ "${2:-}" = no-backup ]; then echo "NO VERIFIED BACKUP: deleting anyway because the owner accepted the risk (the stripe is RAID 0 and the only copy until the tar is copied here and checked)."
else echo "REFUSING: no verified backup ($HOME/box-backup/models.verified). Run box-backup-models.sh then box-backup-verify.sh, or pass 'no-backup' as the second argument to accept the risk."; exit 1; fi
ssh ${BOX_SSH} "MODE=${1:-dry} bash -s" <<'R'
OLD="$HOME/comfyui/data/models"; NEW=/mnt/models
mountpoint -q "$NEW" || { echo "REFUSING: $NEW is not mounted"; exit 1; }
only=0; tot=0; n=0
while IFS=$'\t' read -r rel sz; do
  n=$((n+1)); tot=$((tot+sz)); o=$(stat -c %s "$NEW/$rel" 2>/dev/null)
  if [ "$o" != "$sz" ]; then only=$((only+1)); echo "ONLY HERE (or size differs): $rel $(numfmt --to=iec $sz) (stripe: ${o:-missing})"; fi
done < <(cd "$OLD" && find . -type f -printf '%P\t%s\n')
echo "old folder: $n files, $(numfmt --to=iec $tot); not matched on the stripe: $only"
[ "$only" = 0 ] || { echo "REFUSING: some files exist only in the old folder (listed above)."; exit 1; }
if [ "$MODE" = apply ]; then find "$OLD" -type f -delete; echo "deleted."; df -h / | cat; else echo "(dry run: nothing deleted)"; fi
R
