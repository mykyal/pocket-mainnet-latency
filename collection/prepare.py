"""Prepare one private collector. No infrastructure, keys or supplier requests."""
import argparse
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(folder, exclude=()):
    out = {}
    for p in sorted(folder.rglob('*')):
        if p.is_symlink():
            raise ValueError(f'Unexpected symlink: {p.name}')
        if p.is_file() and p.relative_to(folder).as_posix() not in exclude:
            out[p.relative_to(folder).as_posix()] = sha(p)
    return ''.join(f'{h}  {name}\n' for name, h in out.items())


def install(work, simulate):
    if work.is_symlink() or work.exists():
        raise ValueError('Choose a new directory')
    work = work.resolve()
    if work.is_relative_to(HERE) or (not simulate and (work.is_relative_to(HERE.parent) or
            any((p/'.git/HEAD').is_file() or (p/'.git').is_file() for p in work.parents))):
        raise ValueError('Choose a private directory outside version control')
    if not work.parent.is_dir():
        raise ValueError('Choose an existing private parent directory')
    locked = (HERE/'SHA256SUMS').read_text()
    if inventory(HERE, ('SHA256SUMS', 'README.md')) != locked:
        raise ValueError('Check collection files against SHA256SUMS and remove stray files')
    work.mkdir(mode=0o700)
    kit = work/'collector'
    for line in locked.splitlines():
        h, name = line.split('  ', 1)
        dest = kit if Path(name).parts[0] in ('tests', 'client', 'METHODS.md') else kit/'collection'
        target = dest/name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((HERE/name).read_bytes())
        if sha(target) != h:
            raise ValueError('Collection input changed during staging')
    record = dict(kind='simulation', sha256='0'*64)
    if not simulate:
        record = build(kit/'client', work/'pocket-ap')
    (kit/'collection/build.json').write_text(json.dumps(record, sort_keys=True)+'\n')
    (kit/'SHA256SUMS').write_text(inventory(kit))
    return kit


def environment():
    keep = ('PATH', 'HOME', 'LANG', 'GOPATH', 'GOMODCACHE', 'GOCACHE', 'TMPDIR')
    return dict({k: os.environ[k] for k in keep if k in os.environ},
                GOENV='off', GOWORK='off', GOFLAGS='', GOTOOLCHAIN='local', CGO_ENABLED='0',
                GOPROXY='off', GONOPROXY='none', GOVCS='*:off', GOTELEMETRY='off',
                GOAUTH='off', GOOS='linux', GOARCH='amd64', GOAMD64='v1')


FLAGS = ['-mod=readonly', '-buildvcs=false', '-trimpath', '-p=2']


def build(src, exe):
    env = environment()
    go = shutil.which('go', path=env['PATH'])
    if not go:
        raise ValueError('Install the Go compiler specified in client/go.mod')
    def run(*args):
        return subprocess.run(args, cwd=src, env=env, check=True, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=1200)
    required = re.search(r'(?m)^go ([\d.]+)$', (src/'go.mod').read_text())[1]
    try:
        label = run(go, 'version').stdout.decode().strip()
    except subprocess.CalledProcessError as exc:
        raise ValueError(f'Install Go {required} for Linux amd64 and check PATH') from exc
    if label != f'go version go{required} linux/amd64':
        raise ValueError(f'Require Go {required} on Linux amd64')
    inputs = inventory(src)
    run(go, 'mod', 'verify')
    run(go, 'build', *FLAGS, '-o', str(exe), './cmd/pocket-ap')
    if inputs != inventory(src) or exe.is_symlink() or not exe.is_file():
        raise ValueError('Unexpected build inputs or output')
    exe.chmod(0o700)
    version = run(str(exe), '--version')
    help_text = run(str(exe), 'call', '--help')
    if (b'pocket-ap ' not in version.stdout or
            b'research-lines' not in help_text.stdout+help_text.stderr):
        raise ValueError('Research command unavailable')
    return dict(kind='local', source=hashlib.sha256(inputs.encode()).hexdigest(),
                compiler=label, compiler_sha256=sha(Path(go)), flags=FLAGS, sha256=sha(exe))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--simulate', action='store_true', help='Temporary six-session offline rehearsal')
    mode.add_argument('--build', type=Path, metavar='DIR', help='Build and qualify in a new private directory')
    args = parser.parse_args()
    if not sys.flags.isolated or sys.flags.optimize or not sys.dont_write_bytecode:
        parser.error('Use python -IB without optimisation')
    if args.simulate:
        with tempfile.TemporaryDirectory() as t:
            kit = install(Path(t)/'simulation', True)
            subprocess.run([sys.executable, '-IB', 'tests/offline.py'], cwd=kit, check=True)
        return
    kit = install(args.build, False)
    subprocess.run([sys.executable, '-IB', 'collection/warm.py', 'verify'], cwd=kit, check=True)
    print('Verified local client', sha(kit.parent/'pocket-ap'))
    print('Operator directory', kit)


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f'Step failed ({exc.cmd[1]}). Check the toolchain, module cache and verification output.')
    except ValueError as exc:
        sys.exit(str(exc))
