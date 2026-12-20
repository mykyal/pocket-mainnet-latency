"""Rebuild the numerical study from its two fixed public archives."""
import argparse
import csv
import json
import tempfile
import subprocess
import sys
from pathlib import Path

import numpy as np

from analysis.audit import audit_original, audit_warm
from analysis.inputs import require, ROOT, WARM, PINS, NAMES, REGIONS, original, warm
from analysis.study import study, calibration, compare, worked_example


def clean(obj):
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, np.ndarray)):
        return [clean(x) for x in obj]
    if isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, float):
        return round(obj, 9) if np.isfinite(obj) else None
    return obj


def tables(data, folder):
    with (folder / 'scores.csv').open('w', newline='') as sf, (folder / 'origins.csv').open('w', newline='') as of:
        scores = csv.writer(sf, lineterminator='\n')
        origins = csv.writer(of, lineterminator='\n')
        scores.writerow(['campaign','supplier','objective','k','validation','mae_ms','mape_pct','pooled_references'])
        origins.writerow(['campaign','supplier','origin','n','median_ms','mean_ms'] + [f'session{i+1}_ms' for i in range(6)])
        for campaign in ['original','warm']:
            for name, x in zip(NAMES, data[campaign]['suppliers']):
                for i, origin in enumerate(REGIONS):
                    origins.writerow([campaign, name, origin, x['n'][i], x['median'][i],
                                      x['mean'][i]] + [r[i] for r in x['sessions']])
                for obj, models in x['models'].items():
                    for k, m in enumerate(models, 1):
                        for design in ['session'] + (['blocked'] if 'blocked' in m else []):
                            v = m if design == 'session' else m['blocked']
                            scores.writerow([campaign, name, obj, k, design, v['mae'], v['mape'],
                                             ' '.join(REGIONS[i] for i in m['sites'])])


def build(dest, path, interactive=True, report=False):
    a, b = original(), warm(path)
    frozen = b.digest == PINS[WARM]
    if report:
        require(frozen, 'The written report describes only the frozen archives')
    if not frozen:
        # The full comparison includes forward fits, trim sensitivities, and
        # known-reference controls. Reject sparse exports before doing any fits.
        require(np.all(b.eligible.sum(1) >= 3)
                and np.all(b.eligible.sum(2) >= 17)
                and np.all(np.isfinite(b.tcp).any(3).sum(1) >= 17)
                and np.all(((b.rpc <= 1000) & b.eligible[...,None]).any(3).sum(1) >= 2),
                'Insufficient common coverage for extended comparisons. Use the collector tables.')
    data = {'names': NAMES, 'frozen': frozen, 'original': study(a, dest),
            'warm': study(b, dest), 'calibration': calibration(b, a),
            'reverse_calibration': calibration(a, b)}
    audit_original(a)
    if frozen:
        audit_warm(b, data['warm'])
        data['example'] = worked_example(b, data['warm'])
    data['comparison'] = compare(data['original'], data['warm'])
    data = clean(data)
    tables(data, dest)
    (dest / 'results.json').write_text(json.dumps(data, allow_nan=False, separators=(',', ':'))+'\n')
    if interactive and frozen:
        from explorer.build import render
        render(data, dest / 'PocketExplorer.html')
    if report:
        print('Running 1,080 synthetic trials and rendering the report.', flush=True)
        d = dest.resolve()
        with (d/'stress.csv').open('wb') as out:
            subprocess.run([sys.executable, '-m', 'analysis.stress'], check=True, cwd=ROOT, stdout=out)
        subprocess.run([sys.executable, '-m', 'report.build', d/'results.json',
                        d/'stress.csv', d/'PocketReport.pdf'], check=True, cwd=ROOT)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=Path('build'))
    parser.add_argument('--warm', type=Path, default=WARM, help='Another complete warm-1 export with the same design')
    option = parser.add_mutually_exclusive_group()
    option.add_argument('--numbers-only', action='store_true', help='Skip HTML generation')
    option.add_argument('--report', action='store_true', help='Also rerun synthetic controls and typeset the PDF')
    args = parser.parse_args()
    if args.out.exists() or args.out.is_symlink():
        parser.error('Choose a new output directory with --out')
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out.parent) as stage:
        out = Path(stage)/'results'
        out.mkdir()
        build(out, args.warm, not args.numbers_only, args.report)
        out.rename(args.out)
    print('Saved', args.out.resolve())
