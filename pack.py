#!/usr/bin/env python3
"""Splits Valhalla routing tiles into small downloads for the app.

Level 1 (1 degree) and level 2 (0.25 degree) tiles are grouped by 1-degree cell: c{lat}_{lon}.tar.gz.
Level 0 tiles (4 degrees, main roads) go alone: z{row}_{col}.tar.gz. The phone downloads only the cells
around its trip. manifest.json lists every file with its size and its release.
"""
import json, math, os, sys, tarfile, datetime

tiles, out, repo, image = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
SIZE = {0: 4.0, 1: 1.0, 2: 0.25}
CHUNK = 900   # files per GitHub release
os.makedirs(out, exist_ok=True)

groups = {}
for level in (0, 1, 2):
    base = os.path.join(tiles, str(level))
    for root, _, files in os.walk(base):
        for f in files:
            if not f.endswith('.gph'):
                continue
            rel = os.path.relpath(os.path.join(root, f), tiles).replace(os.sep, '/')
            tile_id = int(''.join(rel[:-4].split('/')[1:]))
            size = SIZE[level]
            row, col = divmod(tile_id, int(round(360 / size)))
            lat, lon = -90 + row * size, -180 + col * size
            if level == 0:
                key = 'z%d_%d' % (row, col)
            else:
                key = 'c%d_%d' % (math.floor(lat + 1e-9), math.floor(lon + 1e-9))
            groups.setdefault(key, []).append(rel)

version = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d')
keys = sorted(groups)
manifest = {'version': version, 'engine': image, 'cell_degrees': 1, 'files': {}}
for i, key in enumerate(keys):
    chunk = i // CHUNK + 1
    path = os.path.join(out, key + '.tar.gz')
    with tarfile.open(path, 'w:gz', compresslevel=6) as t:
        for rel in sorted(groups[key]):
            t.add(os.path.join(tiles, rel), arcname=rel)
    url = 'https://github.com/%s/releases/download/tiles-%s-%d/%s.tar.gz' % (repo, version, chunk, key)
    manifest['files'][key] = {'url': url, 'bytes': os.path.getsize(path), 'tiles': len(groups[key])}
    with open(os.path.join(out, 'chunk_%d.txt' % chunk), 'a') as c:
        c.write(path + '\n')
with open(os.path.join(out, 'manifest.json'), 'w') as m:
    json.dump(manifest, m, separators=(',', ':'))
with open(os.path.join(out, 'version.txt'), 'w') as v:
    v.write(version)
total = sum(x['bytes'] for x in manifest['files'].values())
print('%d files, %.1f MB, version %s' % (len(keys), total / 1e6, version))
