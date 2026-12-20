"""Session-scoped measurement protocol. No launcher, credentials or network client.

A supervisor owns one prepared child per (origin, supplier, session). It must
pre-validate the job, reserve every attempt, enforce the outer deadline and kill
the child on any exception. These routines never retry or switch suppliers.
"""
import json
import os
from pathlib import Path
import select
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'template/public_tool'))
import measurement_contract as mc

NS = 1_000_000_000


def need(test,category):
    if not test:
        raise ValueError(category)


def classify(condition, reply):
    """Require unambiguous telemetry on the reuse-only channel."""
    need(condition=='reuse','invalid_assignment')
    need(type(reply.get('reused')) is bool,'missing_reuse')
    for field in ('connections','writes'):
        need(type(reply.get(field)) is int and reply[field]==1,'ambiguous_attempt')
    return 'warm' if reply['reused'] else 'reconnect'


class Channel:
    """One JSON record per line on non-buffered child pipes. Linux only."""
    def __init__(self,process):
        self.proc=process
        self.poisoned=False
        self.pending=b''
        self.count=0
        os.set_blocking(process.stdin.fileno(),False)
        os.set_blocking(process.stdout.fileno(),False)

    def receive(self,deadline):
        while b'\n' not in self.pending:
            left=deadline-time.monotonic()
            need(left>0 and select.select([self.proc.stdout],[],[],left)[0],'reply_timeout')
            part=os.read(self.proc.stdout.fileno(),65536)
            need(bool(part),'closed_pipe')
            self.pending+=part
            need(len(self.pending)<=2**21,'excess_output')
        line,self.pending=self.pending.split(b'\n',1)
        need(not self.pending,'extra_output')
        from protocol import decode
        doc=decode(line)
        need(type(doc) is dict,'bad_record')
        return doc

    def exchange(self,payload,timeout=10):
        need(not self.poisoned and self.count<12,'closed_or_exhausted')
        self.poisoned=True
        start=time.monotonic_ns()
        deadline=time.monotonic()+timeout
        msg=json.dumps(payload,allow_nan=False,separators=(',',':')).encode()+b'\n'
        need(len(msg)<=4096,'oversize_request')
        need(os.write(self.proc.stdin.fileno(),msg)==len(msg),'short_write')
        self.count+=1
        record=self.receive(deadline)
        elapsed=time.monotonic_ns()-start
        need(elapsed<=timeout*NS and record.get('kind')=='reply' and
             type(record.get('id')) is int and record['id']==payload['RPC']['id'],'reply_id_or_deadline')
        self.poisoned=False
        return record,elapsed
