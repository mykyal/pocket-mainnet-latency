#!/usr/bin/env python3
"""Read-only Pocket MainNet application/service/domain discovery. No relays or AWS calls."""
import argparse, datetime as dt, getpass, hashlib, json, os, re, resource, subprocess, sys, warnings
from pathlib import Path
from urllib.parse import urlsplit

def public_env():
    return {k:v for k,v in os.environ.items() if k in ('PATH','HOME','LANG','LC_ALL','TZ','SSL_CERT_FILE','SSL_CERT_DIR','SYSTEMROOT')}

ORDER = int(
    "FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFE"
    "BAAEDCE6AF48A03BBFD25E8CD0364141",
    16
)

CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"

GENERATORS = [
    0x3b6a57b2,
    0x26508e6d,
    0x1ea119fa,
    0x3d4233dd,
    0x2a1462b3,
]


def polymod(values):
    chk = 1
    for value in values:
        top = chk >> 25
        chk = ((chk & 0x1ffffff) << 5) ^ value
        for i, g in enumerate(GENERATORS):
            if (top >> i) & 1:
                chk ^= g
    return chk


def pocket_address(raw):
    hrp = "pokt"
    number = int.from_bytes(raw, "big")

    data = [
        (number >> shift) & 31
        for shift in range(155, -1, -5)
    ]

    expanded = (
        [ord(c) >> 5 for c in hrp]
        + [0]
        + [ord(c) & 31 for c in hrp]
    )

    chk = polymod(expanded + data + [0] * 6) ^ 1

    checksum = [
        (chk >> shift) & 31
        for shift in range(25, -1, -5)
    ]

    return hrp + "1" + "".join(
        CHARSET[v] for v in data + checksum
    )


def derive_address(key):
    der = (
        bytes.fromhex("302e0201010420")
        + key
        + bytes.fromhex("a00706052b8104000a")
    )

    result = subprocess.run(
        [
            "openssl", "ec",
            "-inform", "DER",
            "-pubout",
            "-conv_form", "compressed",
            "-outform", "DER",
        ],
        input=der,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=10,
        env=public_env(),
    )

    prefix = bytes.fromhex(
        "3036301006072a8648ce3d020106052b8104000a032200"
    )

    if not result.stdout.startswith(prefix):
        raise ValueError("Unexpected public key format")

    pubkey = result.stdout[len(prefix):]

    if len(pubkey) != 33 or pubkey[0] not in (2, 3):
        raise ValueError("Invalid compressed public key")

    digest = hashlib.new(
        "ripemd160",
        hashlib.sha256(pubkey).digest()
    ).digest()

    return pocket_address(digest)


ADDRESS_RE = re.compile(r'pokt1[023456789acdefghjklmnpqrstuvwxyz]{38}\Z')
SERVICE_RE = re.compile(r'[A-Za-z0-9_-]{1,128}\Z')
RPC = 'https://sauron-rpc.infra.pocket.network/status'

def require(ok, message):
    if not ok: raise ValueError(message)

def address_from_key(secret):
    secret=secret.strip()
    if secret.lower().startswith('0x'): secret=secret[2:]
    require(re.fullmatch(r'[0-9a-fA-F]{64}',secret) and 1<=int(secret,16)<ORDER,'Invalid private key format')
    return derive_address(bytes.fromhex(secret))

def query(args):
    p=subprocess.run(args,env=public_env(),capture_output=True,timeout=40)
    require(p.returncode==0,'Read-only network query failed: '+args[0]+' '+ ' '.join(args[1:4]))
    return json.loads(p.stdout)

def chain_status(q):
    s=q(['curl','-q','-fsS','--max-time','20',RPC])['result']
    require(s['node_info']['network']=='pocket' and s['sync_info']['catching_up'] is False,'Wrong chain or node syncing')
    return int(s['sync_info']['latest_block_height'])

def services(app,address):
    require(app['address']==address,'Application address mismatch')
    require(int(app['unstake_session_end_height'])==0 and not app.get('pending_transfer'),'Application unstaking or transferring')
    ids=sorted({s['service_id'] for s in app['service_configs']})
    require(ids and all(SERVICE_RE.fullmatch(x) for x in ids),'Invalid or missing service identifiers')
    return ids

def endpoint(url):
    try:
        p=urlsplit(url); port=p.port
        if p.scheme not in ('http','https','ws','wss') or not p.hostname or p.username is not None or p.password is not None or p.fragment or p.query: return None
        if any(c.isspace() or ord(c)<32 for c in url): return None
        return p
    except (TypeError,ValueError): return None

def domain_inventory(session,address,service,height):
    h=session['header']; start=int(h['session_start_block_height']); end=int(h['session_end_block_height'])
    require(h['application_address']==address and h['service_id']==service and session['application']['address']==address,'Session identity mismatch')
    require(start<=height<=end,'Session rolled over; rerun discovery')
    require(service in services(session['application'],address),'Service not active in session')
    domains={}; skipped=0; operators=set()
    for s in session['suppliers']:
        if int(s['unstake_session_end_height'])!=0: continue
        op=s['operator_address']; require(ADDRESS_RE.fullmatch(op),'Invalid operator address')
        require(op not in operators,'Duplicate supplier operator in session')
        operators.add(op)
        eps=[e for c in s['services'] if c['service_id']==service for e in c['endpoints']]
        json_urls={e['url'] for e in eps if e['rpc_type']=='JSON_RPC'}
        for e in eps:
            p=endpoint(e['url'])
            if p is None: skipped+=1; continue
            host=p.hostname.lower()
            # Do not conflate subdomains or paths. Discovery is broader than runnable workload support.
            d=domains.setdefault(host,{'operators':set(),'endpoints':{},'eligible_eth_operators':set()})
            d['operators'].add(op)
            k=(e['url'],e['rpc_type']); d['endpoints'].setdefault(k,set()).add(op)
            if service=='eth' and e['rpc_type']=='JSON_RPC' and len(json_urls)==1 and p.scheme=='https' and p.port in (None,443) and p.path in ('','/'):
                d['eligible_eth_operators'].add(op)
    rows=[]
    for host,d in sorted(domains.items()):
        rows.append({'hostname':host,'operator_count':len(d['operators']),'operators':sorted(d['operators']),
          'endpoints':[{'url':u,'rpc_type':t,'operators':sorted(ops)} for (u,t),ops in sorted(d['endpoints'].items())],
          'eligible_eth_operators':sorted(d['eligible_eth_operators'])})
    return {'service_id':service,'session_id':h['session_id'],'session_start':start,'session_end':end,'observed_height':height,'active_supplier_count':len(operators),'skipped_endpoint_count':skipped,'domains':rows}

def discover(address,q=query):
    require(ADDRESS_RE.fullmatch(address),'Expected a Pocket application address')
    before=chain_status(q)
    app=q(['pocketd','query','application','show-application',address,'--network=main','--output','json'])['application']
    ids=services(app,address)
    inventories=[]
    for service in ids:
        session=q(['pocketd','query','session','get-session',address,service,'--network=main','--output','json'])['session']
        height=chain_status(q)
        inventories.append(domain_inventory(session,address,service,height))
    after=chain_status(q)
    require(after>=before and all(x['session_start']<=after<=x['session_end'] for x in inventories),'Session changed during discovery; rerun')
    return {'schema_version':1,'network':'main','captured_utc':dt.datetime.now(dt.timezone.utc).isoformat(),'application_address':address,'stake':app['stake'],'services':ids,'delegated_gateway_count':len(app.get('delegatee_gateway_addresses',[])),'inventories':inventories,'final_observed_height':after,'selected_targets':[],'mode':'read-only-discovery'}

def select(report,service,hosts):
    require(service in report['services'],'Unknown service')
    inv=next(x for x in report['inventories'] if x['service_id']==service)
    domains={x['hostname']:x for x in inv['domains']}
    require(hosts and len(hosts)==len(set(hosts)) and all(h in domains for h in hosts),'Invalid or duplicate hostname selection')
    report['selected_targets']=[{'service_id':service,'hostname':h,'adapter':'ethereum' if service=='eth' else None,'eligible_eth_operators':domains[h]['eligible_eth_operators'],'runnable_candidate':bool(domains[h]['eligible_eth_operators']) and report['delegated_gateway_count']==0} for h in hosts]
    return report

def selftest():
    a=address_from_key('0'*63+'1'); require(a=='pokt1w508d6qejxtdg4y5r3zarvary0c5xw7k8mgwnq','Key derivation test failed')
    b=address_from_key('0'*63+'2'); c=address_from_key('0'*63+'3')
    app={'address':a,'stake':{'denom':'upokt','amount':'1000000000'},'service_configs':[{'service_id':'eth'},{'service_id':'other'}],'unstake_session_end_height':'0'}
    def supplier(op,urls,service='eth',unstake='0'):
        return {'operator_address':op,'unstake_session_end_height':unstake,'services':[{'service_id':service,'endpoints':[{'url':u,'rpc_type':t} for u,t in urls]}]}
    def sess(service):
        return {'header':{'application_address':a,'service_id':service,'session_id':'synthetic','session_start_block_height':'1','session_end_block_height':'20'},'application':app,'suppliers':[supplier(b,[('https://a.example/','JSON_RPC'),('wss://a.example/','WEBSOCKET')]),supplier(c,[('https://a.example:443','JSON_RPC')]),supplier(a,[('https://b.example/path','JSON_RPC'),('https://user:password@bad.example','JSON_RPC')]),supplier(a,[('https://gone.example','JSON_RPC')],unstake='20'),supplier(c,[('https://other.example/api','REST')],service='other')]}
    def mock(args):
        if args[0]=='curl': return {'result':{'node_info':{'network':'pocket'},'sync_info':{'catching_up':False,'latest_block_height':'5'}}}
        if args[2]=='application': return {'application':app}
        return {'session':sess(args[5])}
    r=discover(a,mock); assert r['services']==['eth','other']; d=r['inventories'][0]['domains']; assert [x['hostname'] for x in d]==['a.example','b.example']; assert d[0]['operator_count']==2 and len(d[0]['endpoints'])==3 and len(d[0]['eligible_eth_operators'])==2; assert not d[1]['eligible_eth_operators']; assert r['inventories'][0]['skipped_endpoint_count']==1; assert r['inventories'][1]['domains'][0]['hostname']=='other.example'; select(r,'eth',['a.example']); assert r['selected_targets'][0]['runnable_candidate']; select(r,'other',['other.example']); assert not r['selected_targets'][0]['runnable_candidate'];
    for fn in (lambda:address_from_key('0'*64),lambda:domain_inventory(sess('eth'),a,'eth',21),lambda:select(r,'eth',['unknown.example']),lambda:select(r,'eth',['a.example','a.example']),lambda:domain_inventory(sess('eth'),b,'eth',5)):
        try: fn()
        except ValueError: pass
        else: raise AssertionError('Expected rejection')
    print('PASS: key derivation, multi-service discovery, hostname deduplication, endpoint retention, adapter restrictions, stale session and invalid selection rejection')

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--self-test',action='store_true'); p.add_argument('--address'); p.add_argument('--service'); p.add_argument('--domain',action='append'); p.add_argument('--output',default='discovery.json'); a=p.parse_args()
    if a.self_test: selftest(); return
    if a.address: address=a.address
    else:
        require(not os.environ.get('POCKET_APP_PRIVATE_KEYS'),'Multiple-key environment variable unsupported')
        secret=os.environ.pop('POCKET_APP_PRIVATE_KEY',None)
        if secret is None:
            warnings.simplefilter('error',getpass.GetPassWarning); secret=getpass.getpass('Pocket application private key (hidden; used only for address derivation): ')
        try: address=address_from_key(secret)
        finally: del secret
    r=discover(address)
    for inv in r['inventories']:
        print(f"\nService {inv['service_id']} | session {inv['session_start']}–{inv['session_end']}")
        for i,d in enumerate(inv['domains'],1): print(f" {i:2d}. {d['hostname']} ({d['operator_count']} operators, {len(d['eligible_eth_operators'])} Ethereum-compatible candidates)")
    if a.domain:
        require(a.service is not None or len(r['services'])==1,'Specify --service for multi-service application'); select(r,a.service or r['services'][0],a.domain)
    elif a.service: require(a.service in r['services'],'Unknown service')
    out=Path(a.output); require(not out.exists(),'Output exists; choose another filename')
    with out.open('x') as f: json.dump(r,f,indent=2); f.write('\n')
    print('\nSaved:',out); print('No relays sent; no AWS resources created; no private key saved')

if __name__=='__main__':
    os.umask(0o077); resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    try: main()
    except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError) as e:
        # Do not print raw network output, tracebacks or exceptions that may contain credentials.
        print('STOP: '+(str(e) if type(e) is ValueError else type(e).__name__),file=sys.stderr); sys.exit(1)
