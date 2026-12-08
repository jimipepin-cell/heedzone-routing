#!/usr/bin/env python3
"""Heedzone network-coverage sectors for every country of the Americas.

For each country: administrative zones (levels 1, 2 and 3 when they exist) with their population, so that the app
can show "x % of the target of participants" everywhere. Nothing about users here: only public boundaries and
public population figures. The Heedzone server imports the result (etl/world_import.php).

Sources
- United States and Puerto Rico: US Census cartographic boundaries (states, counties, tracts) + ACS 5-year
  population (B01003), public domain. Same ids as the R5 pilot (US-S-.., US-C-.., US-T-..).
- Every other country: geoBoundaries gbOpen (boundaries, licence of each source in the manifest) + WorldPop 2020
  1 km UN-adjusted population (CC BY 4.0), summed inside each zone.

Output: out/sectors_<ISO2>.ndjson.gz (one zone per line) and out/manifest.json.
"""
import gzip, hashlib, io, json, math, os, sys, time, zipfile, datetime
import numpy as np
import requests
import shapefile                      # pyshp
import rasterio
from rasterio.features import rasterize
from shapely.geometry import shape, mapping, MultiPolygon, Polygon
from shapely.validation import make_valid
from shapely.strtree import STRtree

OUT = sys.argv[1] if len(sys.argv) > 1 else 'out'
WORK = sys.argv[2] if len(sys.argv) > 2 else 'work'
ONLY = set(a.upper() for a in sys.argv[3].split(',')) if len(sys.argv) > 3 and sys.argv[3] else None
os.makedirs(OUT, exist_ok=True); os.makedirs(WORK, exist_ok=True)

LEVELS = {1: 'state', 2: 'county', 3: 'tract'}
LETTER = {'state': 'S', 'county': 'C', 'tract': 'T'}
TOL = {'state': 0.01, 'county': 0.0015, 'tract': 0.0002}      # simplification, degrees (as the R5 pilot)
DEC = {'state': 3, 'county': 4, 'tract': 5}
MAX_TRACTS = 25000                                              # finer level skipped above this (too heavy)
UA = {'User-Agent': 'Heedzone coverage sectors (contact@heedzone.com)'}

# Every country and territory of the Americas (ISO 3166-1), US handled by the Census. French territories
# (Guyane, Guadeloupe, Martinique, Saint-Martin, Saint-Barthelemy, Saint-Pierre-et-Miquelon) are excluded:
# Heedzone is not distributed there.
AMERICAS = {
    'ARG': 'AR', 'BOL': 'BO', 'BRA': 'BR', 'CHL': 'CL', 'COL': 'CO', 'ECU': 'EC', 'GUY': 'GY', 'PRY': 'PY', 'PER': 'PE',
    'SUR': 'SR', 'URY': 'UY', 'VEN': 'VE', 'MEX': 'MX', 'GTM': 'GT', 'BLZ': 'BZ', 'SLV': 'SV', 'HND': 'HN', 'NIC': 'NI',
    'CRI': 'CR', 'PAN': 'PA', 'CAN': 'CA', 'CUB': 'CU', 'DOM': 'DO', 'HTI': 'HT', 'JAM': 'JM', 'BHS': 'BS', 'BRB': 'BB',
    'TTO': 'TT', 'GRD': 'GD', 'LCA': 'LC', 'VCT': 'VC', 'ATG': 'AG', 'DMA': 'DM', 'KNA': 'KN', 'ABW': 'AW', 'CUW': 'CW', 'SXM': 'SX', 'BES': 'BQ', 'VIR': 'VI', 'VGB': 'VG', 'AIA': 'AI', 'MSR': 'MS',
    'TCA': 'TC', 'CYM': 'KY', 'BMU': 'BM', 'GRL': 'GL', 'FLK': 'FK', 
}
CENSUS_YEAR = 2023


def log(*a):
    print(*a, flush=True)


def get(url, to=None, tries=5, timeout=600):
    for k in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=timeout, stream=to is not None)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            if to is None:
                return r
            with open(to, 'wb') as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
            return to
        except Exception as e:
            log(f'   retry {k + 1}/{tries} {url}: {e}')
            time.sleep(10 * (k + 1))
    raise RuntimeError(f'download failed: {url}')


def clean(g):
    if g is None or g.is_empty:
        return None
    if not g.is_valid:
        g = make_valid(g)
    if g.geom_type == 'GeometryCollection':
        parts = [p for p in g.geoms if p.geom_type in ('Polygon', 'MultiPolygon')]
        if not parts:
            return None
        g = MultiPolygon([q for p in parts for q in (p.geoms if p.geom_type == 'MultiPolygon' else [p])])
    if g.geom_type == 'Polygon':
        g = MultiPolygon([g])
    return g if g.geom_type == 'MultiPolygon' and not g.is_empty else None


def coords(g, level):
    """Simplified MultiPolygon coordinates, rounded; keeps the zone even when tiny."""
    s = g.simplify(TOL[level], preserve_topology=True)
    s = clean(s) or g
    d = DEC[level]
    out = []
    for poly in s.geoms:
        rings = [poly.exterior] + list(poly.interiors)
        rr = []
        for ring in rings:
            pts = [[round(x, d), round(y, d)] for x, y in ring.coords]
            if len(pts) >= 4:
                rr.append(pts)
        if rr:
            out.append(rr)
    return out


def box(g):
    minx, miny, maxx, maxy = g.bounds
    return [round(miny, 6), round(minx, 6), round(maxy, 6), round(maxx, 6)]


def parents(children, parents_list):
    """Index of the parent zone containing each child's representative point (nearest if none)."""
    if not parents_list:
        return [None] * len(children)
    geoms = [p['g'] for p in parents_list]
    tree = STRtree(geoms)
    out = []
    for c in children:
        pt = c['g'].representative_point()
        hit = None
        for i in tree.query(pt):
            if geoms[int(i)].covers(pt):
                hit = int(i); break
        if hit is None:
            hit = int(tree.nearest(pt))
        out.append(hit)
    return out


def worldpop_sums(iso3, zones):
    """Population of each zone: WorldPop 2020 1 km UN-adjusted, pixels summed by zone; tiny zones by density."""
    url = f'https://data.worldpop.org/GIS/Population/Global_2000_2020_1km_UNadj/2020/{iso3}/{iso3.lower()}_ppp_2020_1km_Aggregated_UNadj.tif'
    tif = os.path.join(WORK, f'{iso3}_pop.tif')
    if not os.path.exists(tif) and get(url, tif) is None:
        return None
    with rasterio.open(tif) as ds:
        pop = ds.read(1).astype('float64')
        nod = ds.nodata
        if nod is not None:
            pop[pop == nod] = 0
        pop[~np.isfinite(pop) | (pop < 0)] = 0
        tr = ds.transform
        labels = rasterize(((z['g'], i + 1) for i, z in enumerate(zones)), out_shape=pop.shape, transform=tr,
                           fill=0, dtype='int32')
        sums = np.bincount(labels.ravel(), weights=pop.ravel(), minlength=len(zones) + 1)
        counts = np.bincount(labels.ravel(), minlength=len(zones) + 1)
        res = abs(tr.a)
        out = []
        for i, z in enumerate(zones):
            if counts[i + 1] > 0:
                out.append(int(round(sums[i + 1])))
                continue
            # zone smaller than one pixel: density of the pixel under it x its area
            pt = z['g'].representative_point()
            r, c = ds.index(pt.x, pt.y)
            dens = 0.0
            if 0 <= r < pop.shape[0] and 0 <= c < pop.shape[1]:
                px_km2 = (res * 111.32) ** 2 * math.cos(math.radians(pt.y))
                dens = pop[r, c] / px_km2 if px_km2 > 0 else 0
            area_km2 = z['g'].area * 111.32 ** 2 * math.cos(math.radians(pt.y))
            out.append(int(round(dens * area_km2)))
        return out


def geoboundaries(iso3):
    """Levels 1..3 of a country from geoBoundaries gbOpen: {level: (features, meta)}."""
    out = {}
    for adm in (1, 2, 3):
        r = get(f'https://www.geoboundaries.org/api/current/gbOpen/{iso3}/ADM{adm}/', timeout=60)
        if r is None:
            continue
        try:
            meta = r.json()
        except Exception:
            continue
        if isinstance(meta, list):
            meta = meta[0] if meta else {}
        url = meta.get('simplifiedGeometryGeoJSON') or meta.get('gjDownloadURL')
        if not url:
            continue
        gj = get(url, timeout=600)
        if gj is None:
            continue
        feats = gj.json().get('features', [])
        if adm == 3 and len(feats) > MAX_TRACTS:
            log(f'   {iso3} ADM3: {len(feats)} zones, skipped (too many)')
            continue
        out[adm] = (feats, meta)
    return out


def build_country(iso3, iso2):
    levels = geoboundaries(iso3)
    if not levels:
        log(f'-- {iso3}: no boundaries, skipped')
        return None
    rows, lic, srcs, counts = [], set(), set(), {}
    prev = None
    for adm in sorted(levels):
        feats, meta = levels[adm]
        level = LEVELS[adm]
        lic.add(meta.get('boundaryLicense', '?')); srcs.add(meta.get('boundarySource', '?'))
        zones = []
        for f in feats:
            g = clean(shape(f['geometry'])) if f.get('geometry') else None
            if g is None:
                continue
            p = f.get('properties', {})
            sid = str(p.get('shapeID') or p.get('shapeISO') or p.get('shapeName'))
            zones.append({'g': g, 'name': str(p.get('shapeName') or '').strip() or sid,
                          'id': f'{iso2}-{LETTER[level]}-' + hashlib.md5(sid.encode()).hexdigest()[:12]})
        if not zones:
            continue
        pops = worldpop_sums(iso3, zones)
        par = parents(zones, prev) if prev else [None] * len(zones)
        for i, z in enumerate(zones):
            parent = prev[par[i]] if prev and par[i] is not None else None
            name = z['name'] + (', ' + parent['name'] if parent is not None and level != 'state' else '')
            rows.append({'id': z['id'], 'level': level, 'parent': parent['id'] if parent else None, 'name': name[:160],
                         'pop': pops[i] if pops else None, 'src': 'WorldPop 2020 (UN-adj.)' if pops else None,
                         'year': 2020 if pops else None, 'box': box(z['g']), 'geom': coords(z['g'], level)})
        counts[level] = len(zones)
        prev = [{'g': z['g'], 'id': z['id'], 'name': z['name']} for z in zones]
    return rows, {'boundary_source': '; '.join(sorted(srcs)), 'boundary_license': '; '.join(sorted(lic)),
                  'population_source': 'WorldPop 2020 1 km UN-adjusted (CC BY 4.0)', **counts}


# ------------------------------------------------------------------------------------------------ United States

# The Census files are uploaded once to the release "census-src" of this repository by the Heedzone zones kit,
# downloaded from the owner's own computer (www2.census.gov does not serve some data centres). Fallback: www2.
_REPO = os.environ.get('GITHUB_REPOSITORY', '')
CENSUS_SRC = os.environ.get('CENSUS_SRC_URL') or (f'https://github.com/{_REPO}/releases/download/census-src' if _REPO else '')


def census_layer(name):
    z = os.path.join(WORK, name + '.zip')
    if not (os.path.exists(z) and zipfile.is_zipfile(z)):
        urls = ([f'{CENSUS_SRC}/{name}.zip'] if CENSUS_SRC else []) + [f'https://www2.census.gov/geo/tiger/GENZ{CENSUS_YEAR}/shp/{name}.zip']
        for url in urls:
            try:
                if get(url, z, tries=3) is not None and zipfile.is_zipfile(z):
                    break
            except Exception as e:
                log(f'   {url}: {e}')
            if os.path.exists(z):
                os.remove(z)
        if not (os.path.exists(z) and zipfile.is_zipfile(z)):
            raise RuntimeError(f'Census file missing: {name}.zip (send the Census files with the Heedzone zones kit)')
    zf = zipfile.ZipFile(z)
    rd = shapefile.Reader(shp=io.BytesIO(zf.read(name + '.shp')), dbf=io.BytesIO(zf.read(name + '.dbf')))
    for sr in rd.iterShapeRecords():
        if sr.shape.shapeType == shapefile.NULL or not sr.shape.points:
            continue   # a record without geometry (it exists in some Census files): skipped, not fatal
        try:
            gi = sr.shape.__geo_interface__
        except Exception as e:
            log(f'   {name}: unreadable shape skipped ({e})')
            continue
        yield sr.record.as_dict(), gi


def acs(params):
    url = f'https://api.census.gov/data/{CENSUS_YEAR}/acs/acs5?get=NAME,B01003_001E&' + params
    key = os.environ.get('CENSUS_API_KEY', '')
    if key:
        url += '&key=' + key
    r = get(url, timeout=120)
    if r is None:
        raise RuntimeError(f'ACS 404 {url.split("&key=")[0]}')
    try:
        j = r.json()
    except Exception:
        raise RuntimeError('ACS answer is not JSON: ' + r.text[:160].replace('\n', ' '))
    head, rows = j[0], j[1:]
    ip = head.index('B01003_001E')
    out = {}
    for row in rows:
        geo = ''.join(row[head.index(g)] for g in ('state', 'county', 'tract') if g in head)
        v = row[ip]
        out[geo] = int(v) if v not in (None, '') and str(v).lstrip('-').isdigit() and int(v) >= 0 else None
    return out


def build_us():
    keep = lambda fp: fp.isdigit() and (int(fp) <= 56 or fp == '72')   # 50 states, DC, Puerto Rico
    src, yr = f'ACS 5-year {CENSUS_YEAR} B01003', CENSUS_YEAR
    rows, counts = [], {'state': 0, 'county': 0, 'tract': 0}
    spop = acs('for=state:*')
    states = {}
    for rec, gi in census_layer(f'cb_{CENSUS_YEAR}_us_state_500k'):
        fp = rec['STATEFP']
        if not keep(fp):
            continue
        g = clean(shape(gi)); states[fp] = rec.get('STUSPS', '')
        rows.append({'id': f'US-S-{fp}', 'level': 'state', 'parent': None, 'name': rec['NAME'], 'pop': spop.get(fp),
                     'src': src, 'year': yr, 'box': box(g), 'geom': coords(g, 'state')}); counts['state'] += 1
    cpop = acs('for=county:*&in=state:*')
    for rec, gi in census_layer(f'cb_{CENSUS_YEAR}_us_county_500k'):
        fp = rec['STATEFP']
        if fp not in states:
            continue
        geo = fp + rec['COUNTYFP']
        g = clean(shape(gi))
        if g is None:
            continue
        rows.append({'id': f'US-C-{geo}', 'level': 'county', 'parent': f'US-S-{fp}',
                     'name': (rec.get('NAMELSAD') or rec['NAME']) + ', ' + states[fp], 'pop': cpop.get(geo),
                     'src': src, 'year': yr, 'box': box(g), 'geom': coords(g, 'county')}); counts['county'] += 1
    missing = []
    for fp in sorted(states):
        # a missing tract file only loses that state's tracts (its state and counties stay), never the whole country
        try:
            tpop = acs(f'for=tract:*&in=state:{fp}&in=county:*')
            layer = list(census_layer(f'cb_{CENSUS_YEAR}_{fp}_tract_500k'))
        except Exception as e:
            log(f'   US {fp}: tracts skipped ({e})')
            missing.append(f'{fp} ({type(e).__name__}: {str(e)[:120]})')
            continue
        for rec, gi in layer:
            geo = rec.get('GEOID') or (fp + rec['COUNTYFP'] + rec['TRACTCE'])
            g = clean(shape(gi))
            if g is None:
                continue
            name = (rec.get('NAMELSAD') or ('Census Tract ' + str(rec.get('NAME', '')))) + (', ' + rec['NAMELSADCO'] if rec.get('NAMELSADCO') else '')
            rows.append({'id': f'US-T-{geo}', 'level': 'tract', 'parent': f'US-C-{fp}{rec["COUNTYFP"]}', 'name': name[:160],
                         'pop': tpop.get(geo), 'src': src, 'year': yr, 'box': box(g), 'geom': coords(g, 'tract')}); counts['tract'] += 1
        log(f'   US {fp}: {counts["tract"]} tracts so far')
    info = {'boundary_source': f'US Census Bureau cartographic boundaries {CENSUS_YEAR}', 'boundary_license': 'Public domain',
            'population_source': f'US Census ACS 5-year {CENSUS_YEAR} (public domain)', **counts}
    if missing:
        info['tracts_missing_states'] = missing
    return rows, info


def write(iso2, rows):
    path = os.path.join(OUT, f'sectors_{iso2}.ndjson.gz')
    with gzip.open(path, 'wt', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, separators=(',', ':')) + '\n')
    return os.path.basename(path), os.path.getsize(path)


def main():
    version = datetime.datetime.utcnow().strftime('%Y%m%d')
    manifest = {'version': version, 'built_at': datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ'),
                'notes': 'Heedzone network-coverage sectors. Boundaries: geoBoundaries (licence per country below) and '
                         'US Census; population: WorldPop 2020 (CC BY 4.0) and US Census ACS.', 'countries': []}
    manifest['failed'] = []
    todo = [('USA', 'US')] + sorted(AMERICAS.items())
    for iso3, iso2 in todo:
        if ONLY and iso3 not in ONLY and iso2 not in ONLY:
            continue
        log(f'== {iso3}')
        res = None
        try:
            res = build_us() if iso3 == 'USA' else build_country(iso3, iso2)
            if not res and iso3 != 'USA':
                manifest['failed'].append({'iso3': iso3, 'reason': 'no boundaries published by geoBoundaries'})
        except Exception as e:
            log(f'!! {iso3} failed: {e}')
            manifest['failed'].append({'iso3': iso3, 'reason': f'{type(e).__name__}: {e}'[:300]})
            if iso3 == 'USA':   # US Census unreachable: same method as every other country (states, counties)
                try:
                    log('   USA: fallback geoBoundaries + WorldPop')
                    res = build_country('USA', 'US')
                except Exception as e2:
                    log(f'!! USA fallback failed: {e2}')
                    manifest['failed'].append({'iso3': 'USA', 'reason': f'fallback {type(e2).__name__}: {e2}'[:300]})
        if not res:
            continue
        rows, info = res
        if not rows:
            continue
        if info.get('tracts_missing_states'):
            manifest['failed'].append({'iso3': iso3, 'reason': 'tracts missing for state FIPS ' + '; '.join(info['tracts_missing_states'])})
        name, size = write(iso2, rows)
        manifest['countries'].append({'iso2': iso2, 'iso3': iso3, 'file': name, 'bytes': size, 'zones': len(rows), **info})
        log(f'   {iso3}: {len(rows)} zones, {size // 1024} KB')
    with open(os.path.join(OUT, 'manifest.json'), 'w', encoding='utf-8') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    log(f'OK {len(manifest["countries"])} countries')


if __name__ == '__main__':
    main()
