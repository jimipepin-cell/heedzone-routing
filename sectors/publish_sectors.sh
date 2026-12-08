#!/usr/bin/env bash
# Publishes the coverage zones as the release "sectors" (never "latest": the app reads the routing manifest there).
# The Heedzone server downloads .../releases/download/sectors/manifest.json then each country file.
set -euo pipefail
n=$(python3 -c "import json;print(len(json.load(open('out/manifest.json'))['countries']))")
if [ "$n" -lt 1 ]; then echo "aucun pays construit, publication annulee"; exit 1; fi
gh release delete sectors --yes --cleanup-tag 2>/dev/null || true
gh release create sectors --latest=false --title "Zones de couverture Heedzone (Ameriques)" \
  --notes "Zones administratives et population. Sources : geoBoundaries (licence par pays dans manifest.json), WorldPop 2020 (CC BY 4.0), US Census (domaine public). Genere automatiquement." \
  out/manifest.json out/sectors_*.ndjson.gz
