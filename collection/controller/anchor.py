"""Fixed historical height and positive WETH control."""
import time,launch,measurement_contract as mc
from protocol import need
def qualify(plan,snap,targets,age,send,now=time.time):
    # Exactly three calls per domain: finalized head, common historical block, known balance.
    heads=[send(t,'eth_getBlockByNumber',['finalized',False],None) for t in targets]
    head=min(heads,key=lambda b:int(b['number'],16)); ts=int(head['timestamp'],16); ref=now()
    num=hex(int(head['number'],16)-round((ts-(ref-age*3600))/12)); need(0<int(num,16)<=min(int(h['number'],16) for h in heads),'Historical height not finalized')
    blocks=[send(t,'eth_getBlockByNumber',[num,False],None) for t in targets]
    b=mc.block_metadata(blocks[0]); need(all(mc.block_metadata(v)==b for v in blocks),'Cross-supplier block disagreement')
    need(b['number']==num and age-1<=(now()-int(b['timestamp'],16))/3600<=age+1,'Actual starting block age outside one-hour tolerance')
    vals=[send(t,'eth_getBalance',[launch.CONTROL,num],b) for t in targets]
    need(len(set(vals))==1 and mc.QUANTITY.fullmatch(vals[0]) and int(vals[0],16)>0,'Known-account balance disagreement or zero')
    return b,vals[0]
