"""Read only public CSVs. No live tools, credentials or private evidence."""
from collections import Counter
import csv
import hashlib
import io
import json
import math
import warnings
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
GEO = json.loads((ROOT / 'assets/regions.json').read_text(encoding='utf8'))
REGIONS = [r['id'] for r in GEO['regions']]
LABELS = [r['label'] for r in GEO['regions']]
GROUPS = {k: [REGIONS.index(r) for r in v] for k, v in GEO['groups'].items()}
NAMES = ['Easy2Stake', 'Kalorius', 'NodeFleet', 'QSpider']
ORIGINAL = ROOT / 'data/mainnet_public_v1.zip'
WARM = ROOT / 'data/Warm_Results.zip'
PINS = {
    ORIGINAL: 'b8cb89b44c89f89feb607aa79b1b41e7eb27615b2ad013eabfe95d9940382ecd',
    WARM: '5775dc2e97512d7a28fa19feb05f1ce37b97bfaf6a31f06af3d92531ad50bab5',
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_archive(path, original=False):
    path = Path(path).resolve()
    require(path.stat().st_size < 25_000_000, 'Unexpected archive size')
    raw = path.read_bytes()
    if path in PINS:
        require(sha(raw) == PINS[path], 'Frozen dataset digest changed')
    with ZipFile(io.BytesIO(raw)) as z:
        files = z.namelist()
        require(len(files) == len(set(files)) <= 30 and
                sum(i.file_size for i in z.infolist()) < 50_000_000, 'Unexpected ZIP inventory')
        manifest = 'manifest.json' if original else 'checksums.json'
        hashes = json.loads(z.read(manifest))
        require(set(files) == set(hashes) | {manifest}, 'Incomplete manifest')
        data = {}
        for filename, expected in hashes.items():
            b = z.read(filename)
            require(sha(b) == expected, f'Bad checksum for {filename}')
            data[filename] = b
    return data, sha(raw)


def rows(data, name):
    return list(csv.DictReader(io.StringIO(data[name + '.csv'].decode('utf8'))))


def median(values, axis=None):
    # Missing cells stay missing and are masked before estimation.
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', 'All-NaN slice encountered')
        return np.nanmedian(values, axis=axis)


def positive(value):
    x = float(value)
    require(math.isfinite(x) and x > 0, 'Nonpositive or nonfinite timing')
    return x


@dataclass
class Campaign:
    label: str
    digest: str
    rpc: np.ndarray  # supplier, session, origin, sample, in milliseconds
    tcp: np.ndarray  # session, origin, destination, sample, in milliseconds
    full: np.ndarray
    attempts: list
    files: dict

    @property
    def eligible(self):
        paths = (np.isfinite(self.tcp).sum(-1) >= 3).all(-1)
        return (np.isfinite(self.rpc).sum(-1) >= 3) & paths[None, :, :]


def references(data, original):
    n = 10 if original else 5
    records = rows(data, 'rtt' if original else 'reference_attempts')
    out = np.full((6, 31, 31, n), np.nan)
    seen = set()
    for r in records:
        w, i, j, k = int(r['window']) - 1, REGIONS.index(r['region']), REGIONS.index(r['destination']), int(r['sample']) - 1
        key = w, i, j, k
        require(0 <= w < 6 and 0 <= k < n and key not in seen, 'Bad reference key')
        seen.add(key)
        require(r['accepted'] in ('True', 'False'), 'Invalid path state')
        if original:
            require(r['accepted'] == r['analysis_eligible'] == 'True', 'Incomplete original TCP')
        if r['accepted'] == 'True':
            out[key] = positive(r['rtt_ms']) if original else positive(r['tcp_ns']) / 1e6
    require(len(seen) == out.size, 'Missing TCP attempts')
    return out


def original():
    data, digest = read_archive(ORIGINAL, True)
    design = json.loads(data['design.json'])
    require(design['regions'] == REGIONS, 'Region order changed')
    records = rows(data, 'rpc')
    fields = ('window', 'region', 'hostname', 'slot', 'phase', 'pair')

    def keys(items):
        return sorted(tuple(str(r[k]) for k in fields) for r in items)
    require(keys(records) == keys(design['rpc_schedule']), 'Original schedule mismatch')
    out = np.full((3, 6, 31, 8), np.nan)
    for r in records:
        require(r['accepted'] == 'True' and
                (r['analysis_eligible'] == 'True') == (r['phase'] == 'primary'), 'Original eligibility')
        if r['phase'] == 'primary':
            key = (design['suppliers'].index(r['hostname']), int(r['window']) - 1,
                   REGIONS.index(r['region']), int(r['pair']) - 1)
            out[key] = positive(r['response_body_ns']) / 1e6
    require(np.isfinite(out).all(), 'Original primary coverage')
    return Campaign('original', digest, out, references(data, True),
                    np.ones(out.shape[:3], bool), records, data)


def warm(path=WARM):
    data, digest = read_archive(path)
    info = json.loads(data['summary.json'])
    meta = info['summary']
    require(info['measured'] is True and meta['source'] == 'validated_measurements'
            and meta['rounds'] == 6 and meta['complete_schedule'] is True and meta['verified'] is True,
            'This comparison requires a complete six-round warm export')
    out = np.full((4, 6, 31, 6), np.nan)
    full = np.ones(out.shape[:3], bool)
    records = rows(data, 'attempts')
    phases = ['chain', 'block_before', 'known_before', 1, 2, 3, 'repeat', 4, 5, 6,
              'known_after', 'block_after']
    require(len(records) == 8928, 'Wrong number of planned calls')
    accepted = []
    for index, r in enumerate(records):
        w, pos = divmod(index, 31 * 48)
        i, slot = divmod(pos, 48)
        s = (slot % 4 + i + w) % 4
        phase = phases[slot // 4]
        primary = isinstance(phase, int)
        sample = str(phase) if primary else ('2' if phase == 'repeat' else '')
        require((int(r['id']), int(r['window']), r['region'], r['supplier'], r['phase'], r['sample'])
                == (index + 1, w + 1, REGIONS[i], NAMES[s], 'primary' if primary else phase, sample),
                'Warm schedule mismatch')
        require(r['state'] in ('reply', 'skipped', 'uncertain', 'unused', 'rejected'), 'Bad state')
        full[s, w, i] &= r['full_controls'] == 'True'
        ok = (primary and r['state'] == 'reply' and r['actual'] == 'warm'
              and r['reused'] == r['controls_ok'] == 'True'
              and r['dns_starts'] == r['tls_handshakes'] == '0')
        require(str(ok) == r['eligible'], 'Inconsistent warm flag')
        if ok:
            t = positive(r['latency_ms'])
            require(0 <= float(r['acquire_ms']) <= t, 'Acquisition duration')
            out[s, w, i, phase - 1] = t
            accepted.append(r)
    require(dict(Counter(r['state'] for r in records)) == {k:v for k,v in meta['attempts'].items() if v},
            'Attempt accounting mismatch')
    tcp = references(data, False)
    require(accepted == rows(data, 'warm') and len(accepted) == meta['warm']
            and np.isfinite(tcp).sum() == meta['tcp'], 'Warm totals or inclusion mismatch')
    return Campaign('warm', digest, out, tcp, full, records, data)
