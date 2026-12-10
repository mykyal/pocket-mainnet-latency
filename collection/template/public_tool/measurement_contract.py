"""Pure MainNet RPC validation and workload binding; no network or key access."""
import json
import re
from urllib.parse import urlsplit

QUANTITY=re.compile(r'0x(?:0|[1-9a-fA-F][0-9a-fA-F]{0,63})\Z')
HASH=re.compile(r'0x[0-9a-fA-F]{64}\Z')
ADDRESS=re.compile(r'0x[0-9a-fA-F]{40}\Z')
ATTEMPT=re.compile(r'^attempt (\d+): (pokt1\w+) in (\S+) via (\S+) -> (.*)$',re.M)
MARKER=re.compile(r'^research_timing_v1 supplier=(pokt1\w+) response_body_ns=(\d+) attempt_ns=(\d+)$',re.M)

def need(ok,msg):
    if not ok: raise ValueError(msg)

def urlkey(url):
    p=urlsplit(url)
    if p.scheme!='https' or p.username is not None or p.password is not None or p.query or p.fragment or p.port not in (None,443) or p.path not in ('','/') or not p.hostname: return None
    return (p.hostname,443,'/')

def block_metadata(b):
    need(isinstance(b,dict),'Invalid block metadata')
    r={k:b[k] for k in ('number','hash','stateRoot','timestamp','miner')}
    need(all(isinstance(v,str) for v in r.values()),'Invalid block fields')
    need(QUANTITY.fullmatch(r['number']) and QUANTITY.fullmatch(r['timestamp']) and HASH.fullmatch(r['hash']) and HASH.fullmatch(r['stateRoot']) and ADDRESS.fullmatch(r['miner']),'Invalid block field format')
    return {k:v.lower() for k,v in r.items()}

def bind_request(template,block):
    b=block_metadata(block); method=template['method']; params=template['params']; rid=template['id']
    need(template['jsonrpc']=='2.0' and type(rid) is int and rid>0,'Invalid request ID or protocol')
    if method=='eth_chainId': need(params==[],'Invalid chain query'); bound=[]
    elif method=='eth_getBlockByNumber': need(params==['$FIXED_BLOCK',False],'Invalid block query'); bound=[b['number'],False]
    elif method=='eth_getBalance':
        need(len(params)==2 and ADDRESS.fullmatch(params[0]) and params[1]=='$FIXED_BLOCK','Invalid balance query'); bound=[params[0],b['number']]
    else: raise ValueError('Unsupported measurement method')
    return {'jsonrpc':'2.0','id':rid,'method':method,'params':bound}

def validate(stdout,stderr,rc,request,target,session,application,block,program_ns):
    """Accept only one attributed and client-validated relay with exact RPC result shape.
    Return sanitized record; never persist raw client diagnostics.
    Session is the trusted fresh assignment, not inferred from the returned log.
    """
    out={'accepted':False,'exit_code':rc}
    try:
        text=stderr.decode(errors='replace'); attempts=ATTEMPT.findall(text); marks=MARKER.findall(text)
        out.update(observed_attempts=len(attempts),timing_markers=len(marks))
        need(rc==0 and len(attempts)==len(marks)==1,'attempt_or_exit')
        n,op,duration,url,status=attempts[0]; mop,body,attempt=marks[0]; body=int(body); attempt=int(attempt)
        need(n=='1' and op==mop==target['operator'] and status=='ok' and urlkey(url) is not None and urlkey(url)==urlkey(target['url']) and urlkey(url)[0]==target['hostname'],'operator_or_endpoint')
        need(re.findall(r'^session:\s+(\S+) \(ends at block (\d+)\)$',text,re.M)==[(session['session_id'],str(session['session_end']))],'session')
        need(re.findall(r'^app:\s+(pokt1\w+)\s*$',text,re.M)==[application] and len(re.findall(r'^service:\s+eth \(json_rpc\)\s*$',text,re.M))==1,'application_or_service')
        need(0<body<=attempt<=program_ns and 'upstream returned HTTP ' not in text,'timing_or_http')
        out.update(response_body_ns=body,attempt_ns=attempt,operator=op,endpoint=target['url'],session_id=session['session_id'])
        r=json.loads(stdout); need(isinstance(r,dict) and r.get('jsonrpc')=='2.0' and type(r.get('id')) is int and r['id']==request['id'] and 'error' not in r and 'result' in r,'rpc_envelope')
        result=r['result']; method=request['method']; params=request['params']
        if method=='eth_chainId': need(params==[] and result=='0x1','chain_id')
        elif method=='eth_getBlockByNumber':
            expected=block_metadata(block); need(params==[expected['number'],False] and block_metadata(result)==expected,'fixed_block_mismatch'); result=expected
        elif method=='eth_getBalance':
            need(len(params)==2 and ADDRESS.fullmatch(params[0]) and params[1]==block_metadata(block)['number'] and isinstance(result,str) and QUANTITY.fullmatch(result),'balance_quantity'); result=result.lower()
        else: raise ValueError('unsupported_method')
        out.update(accepted=True,rpc_result=result)
    except (ValueError,TypeError,KeyError,IndexError,AttributeError) as e:
        # Only known fixed validation categories, not raw exceptions from network input.
        safe={'attempt_or_exit','operator_or_endpoint','session','application_or_service','timing_or_http','rpc_envelope','chain_id','fixed_block_mismatch','balance_quantity','unsupported_method'}
        out['failure_reason']=str(e) if str(e) in safe else 'malformed_response'
    return out

def self_test():
    a='pokt1'+'q'*38; op='pokt1'+'p'*38; b={'number':'0x1','hash':'0x'+'1'*64,'stateRoot':'0x'+'2'*64,'timestamp':'0x3','miner':'0x'+'4'*40}; t={'hostname':'example.com','operator':op,'url':'https://example.com:443'}; s={'session_id':'test','session_end':20}; log=f'app: {a}\nservice: eth (json_rpc)\nsession: test (ends at block 20)\nattempt 1: {op} in 1ms via https://example.com/ -> ok\nresearch_timing_v1 supplier={op} response_body_ns=100 attempt_ns=200\n'.encode()
    req=bind_request({'jsonrpc':'2.0','id':1,'method':'eth_getBalance','params':['0x'+'5'*40,'$FIXED_BLOCK']},b)
    body=b'{"jsonrpc":"2.0","id":1,"result":"0x123"}'
    assert validate(body,log,0,req,t,s,a,b,300)['accepted']
    for badbody,badlog,rc,ns in [(body,log+log,0,300),(body,log.replace(b'test',b'other'),0,300),(body,log.replace(b'example.com/',b'other.com/'),0,300),(body,log,1,300),(body,log,0,199),(body.replace(b'123',b'0123'),log,0,300),(body.replace(b'"id":1',b'"id":2'),log,0,300)]: assert not validate(badbody,badlog,rc,req,t,s,a,b,ns)['accepted']
    br=bind_request({'jsonrpc':'2.0','id':2,'method':'eth_getBlockByNumber','params':['$FIXED_BLOCK',False]},b)
    assert validate(json.dumps({'jsonrpc':'2.0','id':2,'result':b}).encode(),log,0,br,t,s,a,b,300)['accepted']
    assert not validate(json.dumps({'jsonrpc':'2.0','id':2,'result':{**b,'stateRoot':'0x'+'3'*64}}).encode(),log,0,br,t,s,a,b,300)['accepted']
    print('PASS: request binding, attributed timing, valid balance/block, wrong session/endpoint/ID, duplicate attempts, timing, quantity and block mismatch rejection')

if __name__=='__main__': self_test()
