#!/usr/bin/env bash
# Publishes the cells (several releases of at most 900 files), then the manifest as the "latest" release,
# then removes the previous versions. The app always reads .../releases/latest/download/manifest.json.
set -euo pipefail
VER=$(cat out/version.txt)
for list in out/chunk_*.txt; do
  n=$(basename "$list" .txt | cut -d_ -f2)
  gh release delete "tiles-$VER-$n" --yes --cleanup-tag 2>/dev/null || true
  mapfile -t files < "$list"
  gh release create "tiles-$VER-$n" --latest=false --title "Donnees de route $VER ($n)" \
    --notes "Fichiers de route Heedzone (OpenStreetMap, ODbL). Generes automatiquement." "${files[@]}"
done
gh release delete "routes-$VER" --yes --cleanup-tag 2>/dev/null || true
gh release create "routes-$VER" --latest --title "Donnees de route $VER" \
  --notes "Manifest des donnees de route Heedzone. Donnees (c) contributeurs OpenStreetMap, licence ODbL." out/manifest.json
# keep only this version
gh release list --limit 300 --json tagName --jq '.[].tagName' | while read -r tag; do
  case "$tag" in
    *"$VER"*) ;;
    tiles-*|routes-*) gh release delete "$tag" --yes --cleanup-tag || true ;;
  esac
done
