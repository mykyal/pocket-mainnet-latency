"""V2 probe-side building blocks. No CLI, AWS provisioning or implicit approval.

Callers must independently establish account, plan, session, qualified block,
spending authorization and host identity before enabling real clients. The
included offline test uses a disposable fake child, not a Pocket connection.
"""
from contextlib import contextmanager
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import tempfile
import threading
import time

from protocol import NAMES, HOSTS
from worker import Channel, NS, need
import discover
import measurement_contract as mc


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def call_watchdog(seconds=10):
    """Bound pipe I/O AND Python validation; one origin per main thread.

    A timeout is an uncertain paid outcome, never permission to resend.
    An independent controller process must additionally enforce host expiry.
    """
    need(threading.current_thread() is threading.main_thread(), 'watchdog_main_thread')
    need(0 < seconds <= 10 and signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0),
         'watchdog_conflict')
    old = signal.getsignal(signal.SIGALRM)
    def expired(*_):
        raise TimeoutError('outer_watchdog')
    signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


class ClientPool:
    """Start and reap at most one process for each pinned supplier.

    Keys are provided by the caller in memory, not in argv or config files.
    No AWS credentials, proxy variables or inherited Pocket config are passed.
    stderr is discarded (could contain sensitive material); validated reply
    diagnostics arrive on the bounded JSON-lines channel. A failed child is
    never restarted by this pool. This is not a live authorization mechanism.
    """
    def __init__(self, binary, sha256, key, app, directory):
        self.binary = Path(binary).resolve(strict=True)
        need(self.binary.is_file() and os.access(self.binary, os.X_OK), 'client_missing')
        need(bool(re.fullmatch('[0-9a-f]{64}', sha256)) and digest(self.binary) == sha256,
             'client_digest')
        need(discover.ADDRESS_RE.fullmatch(app) and discover.address_from_key(key) == app,
             'application_key_mismatch')
        self.sha256, self.key, self.app = sha256, key, app
        self.directory = Path(directory).resolve()
        self.directory.mkdir(mode=0o700, exist_ok=False)
        sync_directory(self.directory.parent)
        self.children = {}
        self.launched = set()
        self.exits = {}

    def open(self, name, target, session, app, block, known_balance):
        need(name in NAMES and name not in self.launched and app == self.app, 'child_identity')
        host = HOSTS[NAMES.index(name)]
        need(target['hostname'] == host and mc.urlkey(target['url']) == (host, 443, '/') and
             discover.ADDRESS_RE.fullmatch(target['operator']), 'target_pin')
        need(session['session_end'] - session['session_start'] == 19 and
             re.fullmatch('[0-9a-f]{64}', session['session_id']), 'session_shape')
        mc.block_metadata(block)
        need(mc.QUANTITY.fullmatch(known_balance) and int(known_balance,16) > 0, 'known_balance')
        need(digest(self.binary) == self.sha256, 'client_digest_changed')
        cfg = {'network':'main', 'app':{'private_key_hex':'', 'service_id':'eth',
                'suppliers':{'allow':[target['operator']], 'allow_hosts':[host]}},
                'listeners':[{'addr':'127.0.0.1:8545','service_id':'eth','rpc_type':'json_rpc'}]}
        path = self.directory / (name + '.yaml')
        fd = os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump(cfg, f)
            f.flush(); os.fsync(f.fileno())
        env = discover.public_env()
        env.update(POCKET_APP_PRIVATE_KEY=self.key, POCKET_AP_RESEARCH_TIMING='2')
        argv = [str(self.binary), 'call', '--config', str(path), '--network', 'main',
                '--service', 'eth', '--rpc-type', 'json_rpc', '--timeout', '8s', '--research-lines']
        self.launched.add(name)
        try:
            p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, env=env, bufsize=0,
                                 start_new_session=True, cwd=self.directory)
        finally:
            env.clear()
        self.children[name] = p
        return Channel(p)

    def close(self, channel):
        p = channel.proc
        name = next((n for n,v in self.children.items() if v is p), None)
        need(name is not None, 'unknown_child')
        try:
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(timeout=1)
            except subprocess.TimeoutExpired:
                try: os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError: pass
                try: p.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    try: os.killpg(p.pid, signal.SIGKILL)
                    except ProcessLookupError: pass
                    p.wait(timeout=2)
        finally:
            p.stdout.close()
        self.exits[name] = p.returncode
        del self.children[name]

    def close_all(self):
        errors = []
        for p in list(self.children.values()):
            try: self.close(type('OwnedChannel', (), {'proc':p})())
            except Exception as exc: errors.append(type(exc).__name__)
        self.key = None
        need(not errors and not self.children, 'child_cleanup_failed')


class StatusMonitor:
    """Background lease refresher; no paid calls and no supplier traffic.

    The session ID is from independent discovery, not a chain-status response.
    The observed height must stay within that pinned session. A failed update
    invalidates the lease, and a session escape permanently stops this monitor.
    checked_ns is sampled BEFORE the read (conservative lease age).
    """
    def __init__(self, session, read, *, interval=4, now=time.time_ns,
                 mono=time.monotonic_ns):
        need(session['session_end']-session['session_start']==19, 'session_shape')
        need(0.05<=interval<=4, 'status_interval')
        self.session, self.read, self.interval = session, read, interval
        self.now, self.mono = now, mono
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.lease, self.permanent = None, False
        self.samples = []
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        while not self.stop.is_set():
            wall, mono = self.now(), self.mono()
            entry = {'checked_ns':wall, 'accepted':False}
            try:
                h, bound_s = self.read()
                need(type(h) is int and isinstance(bound_s,(int,float)) and
                     math.isfinite(bound_s) and 0<=bound_s<=.05, 'bad_status')
                elapsed = self.mono()-mono
                need(0<=elapsed<12*NS and abs(self.now()-wall-elapsed)<=NS//20, 'clock_step')
                entry.update(height=h, clock_error_ns=math.ceil(bound_s*NS))
                if not self.session['session_start']<=h<=self.session['session_end']-5:
                    self.permanent = True
                    raise ValueError('session_cutoff')
                entry['accepted'] = True
                entry['session_id'] = self.session['session_id']
                with self.lock:
                    self.lease = (dict(entry),mono)
            except Exception as exc:
                entry['failure'] = type(exc).__name__
                with self.lock: self.lease = None
            with self.lock: self.samples.append(entry)
            if self.permanent: return
            self.stop.wait(max(0,self.interval-(self.mono()-mono)/NS))

    def current(self):
        with self.lock:
            need(self.lease is not None and not self.permanent, 'status_unavailable')
            entry, stamp = self.lease
            wall_age=self.now()-entry['checked_ns']; mono_age=self.mono()-stamp
            need(0<=wall_age<=12*NS and 0<=mono_age<=12*NS and
                 abs(wall_age-mono_age)<=NS//20,'expired_or_stepped_status')
            return {k:entry[k] for k in ('checked_ns','height','clock_error_ns','session_id')}

    def close(self):
        self.stop.set()
        self.thread.join(timeout=9)
        need(not self.thread.is_alive(), 'status_thread_not_reaped')


def pocket_status_reader(region):
    """Use the original collector's bounded READ-ONLY chain/chrony routines."""
    from mainnet_worker import status_with_retry, checked_clock_bound
    def read():
        sample,_ = status_with_retry(time.monotonic()+5.25,time.time()+5.25,region)
        return sample['height'], checked_clock_bound(timeout=2)
    return read
