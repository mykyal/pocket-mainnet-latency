"""Rebuild the pinned local client before testing the same production sources on loopback."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from protocol import ROOT, BUILD, need, discover, digest
from worker import Channel

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from prepare import build, environment, FLAGS


def signed_loopback(tmp):
    work = shutil.copytree(ROOT/'client', tmp/'module')
    need(build(work, tmp/'candidate') == BUILD, 'independent_rebuild_mismatch')
    need(digest(ROOT.parent/'pocket-ap') == BUILD['sha256'], 'candidate_changed')
    for name, target in [('local_transport', 'pocket/v2_local_transport.go'),
                         ('local_lines_test', 'cmd/pocket-ap/v2_controller_test.go')]:
        need(not (work/target).exists(), 'fixture_collision')
        shutil.copyfile(HERE/(name+'.go.in'), work/target)
    exe = tmp/'fixture'
    print('Compiling the isolated signed test from the verified source...', flush=True)
    subprocess.run(['go', 'test', *FLAGS, '-vet=off', '-c', '-o', exe, './cmd/pocket-ap'],
                   cwd=work, env=environment(), timeout=1200, stdin=subprocess.DEVNULL, check=True)
    print('Checking a signed reply and reuse of the same local connection...',flush=True)
    env=discover.public_env()
    env.update(POCKET_AP_RESEARCH_TIMING='2',GOTELEMETRY='off')
    with subprocess.Popen([str(exe),'-test.run=^TestV2OfflineLines$','-test.timeout=55s'],
            cwd=tmp,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0) as p:
        try:
            ch=Channel(p)
            ready=ch.receive(time.monotonic()+14)
            need(ready['kind']=='ready' and ready['url']=='https://127.0.0.1','loopback_identity')
            for i in (1,2):
                if i==2:
                    time.sleep(12.15)
                now=time.time_ns()
                r,_=ch.exchange(dict(RPC=dict(jsonrpc='2.0',id=i,method='eth_chainId',params=[]),
                     Fresh=False,Session=ready['session'],SlotNS=now,CheckedNS=now,Height=101))
                need(r['response']==dict(jsonrpc='2.0',id=i,result='0x1') and r['reused']==(i==2) and
                     r['connections']==r['writes']==1 and 'research_timing_v1 ' in r['diagnostics'],'loopback_reply')
            p.stdin.close()
            need(p.wait(timeout=8)==0,'loopback_exit')
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=4)
    return 'passed'
