"""Offline end-to-end price, refusal and interruption tests."""
import datetime as dt
from contextlib import ExitStack,redirect_stdout
from decimal import Decimal
import io
import sys
import os
import json
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace as NS
from cloud_fixture import Cloud,ACCOUNT,CIDR
import helpers as sim
import warm as op
import campaign, coordinator, infrastructure as infra, discover
from protocol import NAMES
from unittest.mock import Mock

def run(home,ci,diag):
  with ExitStack() as s:
    ordered=[]
    app=dict(address=sim.APP,unstake_session_end_height=0,service_configs=[dict(service_id='eth')],
             stake=dict(denom='upokt',amount='9999999999'))
    state={'w':1}
    def query(args,**kw):
        if args[0]=='ssh-keygen':
            return NS(stdout='ssh-ed25519 offline',returncode=0)
        assert args[0] in ('pocketd','curl') and 0<kw['timeout']<=40
        assert set(kw['env'])<=set(discover.public_env())
        w=state['w']
        h=100+20*w
        if args[0]=='curl':
            result=dict(result=dict(node_info=dict(network='pocket'),sync_info=dict(catching_up=False,latest_block_height=h)))
        elif args[2]=='application':
            result=dict(application=app)
        else:
            assert args[2:4]==['session','get-session']
            doms=sim.snapshot(w)['inventories'][0]['domains']
            if w==0 or w==2:
                doms.pop(3)
            inv=[dict(operator_address=d['eligible_eth_operators'][0],unstake_session_end_height=0,
                      services=[dict(service_id='eth',endpoints=d['endpoints'])]) for d in doms]
            result=dict(session=dict(application=app,header=dict(session_start_block_height=h,session_end_block_height=h+19,
                        application_address=sim.APP,service_id='eth',session_id=f'{w+1:064x}'),suppliers=inv))
            ordered.append('discovery'+str(w))
        return NS(stdout=json.dumps(result).encode(),returncode=0)
    def plans(base,regions,tf,cidr,journal):
        ordered.append('planning')
        assert ordered==['discovery1','planning']
        cloud=Cloud(home,ci,diag,mode='global',existing=base)
        state["cloud"]=cloud
        pre=cloud.review['pre']
        op.save(base/'preflight.json',dict(account_id=ACCOUNT,revision='mainnet-v1-reused-amazon-owner-filter',
             mode='read-only',all_regions_ready=True,instance_type='t3.micro',planned_instance_count=62,
             ready_regions=31,planned_regions=regions,regions=list(pre.values())))
        for r in regions:
            d=base/r
            op.save(d/'review.json',cloud.review['plans'][r])
            (d/'.terraform.lock.hcl').write_text('simulated provider')
            plugin=d/'.terraform/providers/registry.terraform.io/hashicorp/aws/6.36.0/linux_amd64'
            plugin.mkdir(parents=True)
            binary=plugin/'terraform-provider-aws_v6.36.0_x5'
            binary.write_bytes(b'fixture only')
            binary.chmod(0o700)
        return pre,cloud.review['plans']
    def set_(obj,attr,value):
        s.enter_context(patch.object(obj,attr,value))
    set_(op,'HOME',home)
    set_(op,'account_and_tools',lambda *a:None)
    set_(op,'ready',lambda:None)

    set_(ci,'public_cidr',lambda:CIDR)
    set_(ci,'new_plans',plans)
    set_(infra,'tools',lambda:(None,None))
    set_(sys.stdin,'isatty',lambda:True)
    set_(subprocess,'run',query)
    realprice=infra.price
    set_(infra,'price',lambda ci,d,extra:realprice(ci,d,extra,price_row=lambda r:dict(region=r,compute={'usd':'0.02'},
         storage={'usd':'0.09'},ipv4={'usd':'0.005'}),read_rate=lambda:dict(per_relay='.001')))
    set_(coordinator,'public_sample',lambda timeout:dict(height=100+20*state['w'],chain_age_s=72))
    capture=io.StringIO()
    capture.isatty=lambda:True
    dummy='pv2-20261215-000000-123456abcdef'
    home.mkdir()
    (home/dummy).mkdir()
    p=home/dummy
    d=op.layout()
    prev=dict(account=ACCOUNT,mode='global',campaign=dummy,slot=4,version='2.1.0-survey1',source_digest='3'*64,
        purpose='survey',app=sim.APP,budget=d['budget'],client=op.CLIENT,
        tf=op.TERRAFORM,nonce='1'*64,approved=False,stage=op.hash_obj(infra.stage_manifest()),source='aws_review',
        layout=op.hash_obj(d),regions=d['regions'],quote=dict(nominal_pokt='0.10',planning_usd='1.92'))
    op.save(p/'review.json',prev)
    op.save(p/'review-digest.json',dict(sha256=op.hash_obj(prev)))
    op.save(p/'approval.json',op.approved(prev))
    keys='instances Volumes Vpcs Subnets SecurityGroups InternetGateways RouteTables KeyPairs NetworkInterfaces SecurityGroupRules'.split()
    clean={r:{k:[] for k in keys} for r in prev['regions']}
    op.save(p/'cleanup.json',dict(verified=True,campaign=dummy,destroy_errors={},
        states={r:[] for r in clean},inventories=[dict(regions=clean,errors={})]*2))
    set_(infra,'pocket_rate',lambda:dict(per_relay='.001'))
    set_(op.getpass,'getpass',Mock(side_effect=AssertionError('unexpected key')))
    with redirect_stdout(capture),patch('builtins.input',return_value=''):
        assert op.settings()==(ACCOUNT,sim.APP)
        base=op.review(Decimal(1))
        r=op.load(base/'review.json')
        assert r['purpose']=='warm' and r['budget']['total_logical_relay_ceiling']==8940
        assert Decimal(r['quote']['nominal_pokt'])==Decimal('8.94')
        assert not state['cloud'].intents
        op.run(base)
        assert not (base/'approval.json').exists() and not state['cloud'].intents
        for wrong in ('APPROVE survey abc','yes',op.short_token(dict(r,nonce='9'*64))):
            try:op.agree(r,wrong)
            except ValueError:pass
            else:raise AssertionError('invalid consent')
        assert op.agree(r,op.short_token(r))==op.approved(r)
    cloud=state['cloud']
    class Life:
        def provision(self,limit):
            cloud.up()
            raise KeyboardInterrupt()
        def teardown(self,base):
            return cloud.down()
    set_(infra,'lifecycle',lambda *a:Life())
    set_(op.getpass,'getpass',lambda *a:'not-a-key')
    set_(op.discover,'address_from_key',lambda x:sim.APP)
    with redirect_stdout(capture),patch('builtins.input',return_value=op.short_token(r)):
        try:op.run(base)
        except KeyboardInterrupt:pass
        else:raise AssertionError('interruption swallowed')
        assert op.load(base/'approval.json')==op.approved(r)
        op.cleanup_proof(base,r)
        assert not op.pending() and len(list(base.glob('private-evidence*.zip')))==1
        try:op.run(base)
        except ValueError as exc:assert str(exc)=='existing_or_outstanding_intent'
        else:raise AssertionError('repeated approval')
    print('PASS restored settings, direct review, consent, no launch on Enter, interrupt, archive and cleanup')

