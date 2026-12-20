"""Private analysis. Only explicit, tabular research fields enter the review ZIP."""
from collections import defaultdict
import csv
import io
import json
import os
from pathlib import Path
import statistics as stats
import tempfile
import zipfile
from protocol import ROOT,REGIONS,NAMES,MINIMUM,encode,hash_obj,need,sync

REG=REGIONS['global']
def table(rows):
    buf=io.StringIO()
    keys=list(dict.fromkeys(k for x in rows for k in x))
    writer=csv.DictWriter(buf,keys,lineterminator='\n')
    writer.writeheader()
    for row in rows:
        writer.writerow({k:' '.join(map(str,v)) if isinstance(v,(tuple,list)) else v for k,v in row.items()})
    return buf.getvalue().encode()


def median(values):
    return stats.median(values) if values else None


def describe(ledger,summary):
    count=ledger['rounds']
    need(ledger['schema']=='warm-1' and 1<=count<=6 and summary['rounds']==count and summary['verified']
         and summary['source']==ledger['source'] and len(ledger['records'])==1488*count
         and len(ledger['rtt'])==4805*count,'analysis_input')
    cells=defaultdict(list)
    samples=defaultdict(list)
    attempts=[]
    for a in ledger['records']:
        ok=a['eligible']
        if ok:
            need(a['state']=='reply' and a['actual']=='warm' and a['reused'] is True and
                 a['connections']==a['writes']==1 and not a['dns_starts'] and not a['tls_handshakes']
                 and a['phase']=='primary' and a['controls_ok'] and a['response_body_ns']>0,'warm_only')
        row={k:a.get(k) for k in ('id','window','region','supplier','phase','sample','state','reason',
                 'actual','reused','controls_ok','full_controls','eligible','dns_starts','tls_handshakes')}
        row.update(latency_ms=a['response_body_ns']/1e6 if 'response_body_ns' in a else None,
                   acquire_ms=a['acquired_ns']/1e6 if 'acquired_ns' in a else None)
        attempts.append(row)
        cells[row['window'],row['region'],row['supplier']].append(row)
    for a in ledger['rtt']:
        if a['accepted']:
            samples[a['window'],a['region'],a['destination']].append(a['tcp_ns']/1e6)
    need(len(cells)==124*count and sum(r['eligible'] for r in attempts)==summary['warm'],'coverage_mismatch')
    coverage=[]
    references=[]
    for w in range(1,count+1):
        for r in REG:
            paths=[]
            for dest in REG:
                values=samples[w,r,dest]
                ok=len(values)>=MINIMUM['reference']
                references.append(dict(window=w,origin=r,destination=dest,n=len(values),
                                       tcp_median_ms=median(values),eligible=ok))
                paths.append(values if ok else [])
            for n in NAMES:
                c=cells[w,r,n]
                primary=[x for x in c if x['phase']=='primary']
                values=[x['latency_ms'] for x in primary if x['eligible']]
                full=all(x['full_controls'] for x in c)
                included=len(values)>=MINIMUM['primary'] and all(paths)
                coverage.append(dict(window=w,origin=r,supplier=n,warm=len(values),missing=6-len(values),
                        warm_median_ms=median(values),full_controls=full,missing_reference_paths=paths.count([]),
                        model_cell=included,reconnects=sum(x['actual']=='reconnect' for x in primary),
                        uncertain=sum(x['state']=='uncertain' for x in c),excluded=' '.join(sorted(
                        set(x['reason'] for x in primary if not x['eligible'])))))
    return attempts,coverage,references


def files(ledger,summary):
    attempts,cov,refs=describe(ledger,summary)
    tables=dict(coverage=cov,attempts=attempts,reference_paths=refs,
                warm=[x for x in attempts if x['eligible']],reference_attempts=ledger['rtt'])
    brief=dict(summary=summary,ledger_digest=hash_obj(ledger),minimum=MINIMUM,
               measured=ledger['source']=='validated_measurements')
    return {'summary.json':encode(brief)+b'\n',**{k+'.csv':table(v) for k,v in tables.items() if v}}


def export(base,ledger,summary):
    need(ledger['source']=='validated_measurements','live_only')
    return write_tables(base,files(ledger,summary))


def write_tables(base,outputs):
    outputs=dict(outputs)
    outputs['METHODS.md']=(ROOT/'METHODS.md').read_bytes()
    outputs['checksums.json']=encode({name:__import__('hashlib').sha256(data).hexdigest()
                                      for name,data in outputs.items()})+b'\n'
    folder=base/'warm-results'
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        stage=Path(tmp)/'results'
        stage.mkdir(mode=0o700)
        for name,data in outputs.items():
            (stage/name).write_bytes(data)
        bundle=stage/'Warm_Results.zip'
        with zipfile.ZipFile(bundle,'x',compression=zipfile.ZIP_DEFLATED) as z:
            for name,data in outputs.items():
                z.writestr(name,data)
        with zipfile.ZipFile(bundle) as z:
            need(z.testzip() is None and all(z.read(n)==v for n,v in outputs.items()),'results_zip')
        if folder.exists():
            need(folder.resolve()==folder and all((folder/n).read_bytes()==v for n,v in outputs.items()),'different_results')
            with zipfile.ZipFile(folder/bundle.name) as z:
                need(set(z.namelist())==set(outputs) and all(z.read(n)==v for n,v in outputs.items()),'results_changed')
        else:
            stage.rename(folder)
            sync(base)
    if not json.loads(outputs['summary.json'])['measured']:
        return
    print('Research tables |',folder/'Warm_Results.zip')
    print('Check coverage.csv before using the offline analysis.')
