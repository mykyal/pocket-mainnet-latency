"""Durable local campaign evidence and closed-vocabulary external process errors."""
import datetime as dt
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path


class Fault(RuntimeError):
    def __init__(self, operation, code, *, status=None, retryable=False):
        super().__init__(operation + ' / ' + code)
        self.operation = operation
        self.code = code
        self.status = status
        self.retryable = retryable


def process_failure(operation, status, stderr):
    text = str(stderr).lower()
    planning_operation = operation in ('tf_init', 'tf_validate', 'tf_plan', 'tf_show')
    if planning_operation:
        # Export only known diagnostic labels. Provider output may contain state
        # values. Prefer the specific nested cause over a generic Terraform heading.
        causes = (
            ('disk_full', False, ('no space left on device', 'disk quota exceeded')),
            ('provider_checksum_mismatch', False, ("doesn't match any of the checksums",
                "does not match any of the checksums", 'checksum mismatch', 'checksum list has unexpected')),
            ('provider_executable_busy', True, ('text file busy',)),
            ('filesystem_read_only', False, ('read-only file system',)),
            ('provider_platform_error', False, ('exec format error', 'incompatible provider version')),
            ('certificate_error', False, ('certificate signed by unknown authority', 'certificate has expired')),
            ('provider_missing', False, ('required plugins are not installed', 'required providers are not installed',
                'there is no package for', 'unavailable provider "registry.terraform.io/hashicorp/aws"',
                'required provider registry.terraform.io/hashicorp/aws is not available')),
            ('registry_dns_failure', True, ('no such host', 'temporary failure in name resolution')),
        )
        for code, retryable, fragments in causes:
            if any(fragment in text for fragment in fragments):
                return Fault(operation, code, status=status, retryable=retryable)
    groups = (
        ('host_key_changed', False, ('identification has changed', 'host key verification failed')),
        ('access_denied', False, ('accessdenied', 'unauthorizedoperation', 'permission denied')),
        ('expired_token', True, ('expiredtoken', 'token has expired', 'security token included in the request is expired')),
        ('throttled', True, ('throttl', 'requestlimitexceeded', 'too many requests')),
        ('not_visible', True, ('invalidinstanceid.notfound',)),
        ('capacity', False, ('insufficientinstancecapacity', 'vcpulimitexceeded')),
        ('network_timeout', True, ('timed out', 'timeout', 'temporarily unavailable')),
        ('connection', True, ('connection refused', 'connection reset', 'connection closed', 'could not connect')),
        ('aws_unavailable', True, ('serviceunavailable', 'internalerror', 'internalfailure')),
    )
    for code, retryable, fragments in groups:
        if any(f in text for f in fragments):
            return Fault(operation, code, status=status, retryable=retryable)
    if planning_operation:
        headings = (
            ('provider_schema_unavailable', ('failed to load plugin schemas', 'failed to obtain provider schema',
                                            'failed to load the schema for provider')),
            ('provider_registry_query_failed', ('failed to query available provider packages',
                                                'could not retrieve the list of available versions')),
            ('provider_install_failed', ('failed to install provider', 'failed to install packages')),
            ('saved_plan_unreadable', ('failed to read the given file as a state or plan file',)),
        )
        for code, fragments in headings:
            if any(fragment in text for fragment in fragments):
                return Fault(operation, code, status=status)
    return Fault(operation, 'process_exit', status=status)


def fault(operation, exc):
    if isinstance(exc, Fault):
        return exc
    if isinstance(exc, subprocess.TimeoutExpired):
        return Fault(operation, 'subprocess_timeout', retryable=True)
    if isinstance(exc, FileNotFoundError):
        return Fault(operation, 'missing_file_or_command')
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return Fault(operation, 'connection', retryable=True)
    if isinstance(exc, subprocess.CalledProcessError):
        return process_failure(operation, exc.returncode, exc.stderr or '')
    # ValueErrors can contain untrusted raw output. Export only fixed labels.
    code = {
        'Unexpected plan actions, types or addresses':'unexpected_plan_changes',
        'Plan is not complete and applyable':'incomplete_terraform_plan',
        'Unexpected instance configuration':'unexpected_instance_configuration',
        'Unexpected inbound rule':'unexpected_ingress',
        'Wrong bootstrap':'wrong_instance_bootstrap',
        'Wrong controller public key in plan':'wrong_controller_public_key',
        'AWS authentication failed; run aws login --profile default --region eu-north-1':'aws_login_required',
        'Changed base config':'config_changed', 'Changed base plan':'plan_changed',
        'AWS instance attribution mismatch':'instance_identity', 'Unsafe worker failure':'worker_integrity',
        'Nominal global estimate exceeds approved ceiling':'price_ceiling',
        'Relay price increased since approval':'price_increase', 'Qualification session cutoff':'qualification_cutoff',
        'Qualification relay rejected; no retry':'qualification_rejected',
        'Qualification execution uncertain':'qualification_execution_uncertain', 'Qualification block response invalid':'qualification_block_invalid',
        'Qualification deadline':'qualification_deadline',
        'Cross-supplier block disagreement':'block_disagreement',
        'Known-account balance disagreement or zero':'balance_disagreement',
        'Controller wall clock moved during collection':'clock_step',
        'Controller wall clock moved during transport':'clock_step', 'Insufficient campaign time':'deadline',
        'RPC attribution mismatch':'rpc_attribution', 'RPC timing/session mismatch':'rpc_timing',
        'Local clock not verified within 50ms diagnostic bound':'clock_unverified',
        'Wrong chain or node syncing':'chain_identity', 'Incomplete campaign':'incomplete',
        'Wrong AWS account':'wrong_account', 'Wrong exported credential account':'wrong_account',
        'Application address mismatch':'application_identity',
        'Insufficient credential lifetime for Terraform operation':'credential_lifetime',
    }.get(str(exc),type(exc).__name__)
    return Fault(operation, code)


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path, obj, exclusive=False):
    path = Path(path)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '-')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(obj, f, allow_nan=False, separators=(',', ':'))
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        if exclusive:
            os.link(name, path)
        else:
            os.replace(name, path)
        sync_dir(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def load(path):
    return json.loads(Path(path).read_bytes())


class Journal:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def record(self, operation, region, role, attempt, start, error=None, **details):
        row = dict(utc=dt.datetime.now(dt.timezone.utc).isoformat(), operation=operation,
                   region=region, role=role, attempt=attempt, elapsed_s=round(time.monotonic()-start,3),
                   outcome='failed' if error else 'ok', **details)
        if error:
            row.update(code=error.code, exit_status=error.status, retryable=error.retryable)
        else:
            row.update(exit_status=0)
        with self.lock, self.path.open('a') as f:
            f.write(json.dumps(row, allow_nan=False) + '\n')
            f.flush()
            os.fsync(f.fileno())
        return row


def check_destroy_ownership(plan, campaign):
    from global_mainnet_infrastructure import PROJECT
    deletes = [v for v in plan['resource_changes'] if v['change']['actions']==['delete']]
    types = {}
    for r in deletes:
        before = r['change']['before']
        if r['type'] in ('aws_route','aws_route_table_association'):
            continue
        tags = before.get('tags_all') or before.get('tags') or {}
        if (tags.get('Project'),tags.get('Campaign')) != (PROJECT,campaign):
            raise Fault('destroy_plan','refreshed_ownership_mismatch')
        types.setdefault(r['type'],set()).add(before['id'])
    for r in deletes:
        t, b = r['type'], r['change']['before']
        if t in ('aws_route','aws_route_table_association'):
            k = 'gateway_id' if t=='aws_route' else 'subnet_id'
            typ = 'aws_internet_gateway' if t=='aws_route' else 'aws_subnet'
            if b.get('route_table_id') not in types.get('aws_route_table',()) or b.get(k) not in types.get(typ,()):
                raise Fault('destroy_plan','unowned_route_relationship')

