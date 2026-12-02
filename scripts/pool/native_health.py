#!/usr/bin/env python3
"""Local committee-verified consensus readiness; no external chain oracle.

The first observer coordinates public selection over private /status endpoints.
Strict readiness never includes fallback. Public readiness can select a degraded,
correct-chain RPC responder, with overlapping handoffs to protect availability.
"""
import argparse
import json
import logging
import math
from pathlib import Path
import re
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NAMES = {
    'tn_node_latest_gossip_consensus_height': 'tip',
    'tn_node_last_executed_consensus_height': 'executed',
    'tn_node_consensus_sync_distance': 'distance',
}


def metrics(text):
    result = {}
    pattern = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+(\S+)(?:\s+\S+)?$')
    for line in text.splitlines():
        match = pattern.match(line.strip())
        if not match: continue
        name, labels, raw = match.groups()
        key = NAMES.get(name)
        if name == 'tn_node_mode' and re.search(r'(?:\{|,)\s*mode="observer"(?:,|\})', labels or ''):
            key = 'observer'
        if not key: continue
        value = float(raw)
        if not math.isfinite(value) or value < 0 or value != int(value) or key in result:
            raise ValueError('Invalid or duplicate native gauge: '+key)
        result[key] = int(value)
    if set(result) != {'tip','executed','distance','observer'}:
        raise ValueError('Required native gauges missing')
    if result['observer'] not in (0,1) or result['distance'] != max(result['tip']-result['executed'],0):
        raise ValueError('Inconsistent native gauges')
    return result


def fetch(url, payload=None):
    data=json.dumps(payload).encode() if payload is not None else None
    request=urllib.request.Request(url,data=data,headers={'Content-Type':'application/json'} if data else {})
    with urllib.request.urlopen(request,timeout=2) as response:
        body=response.read(2*1024*1024+1)
        if len(body)>2*1024*1024:raise ValueError('Health response too large')
        return body.decode()


def rpc(url,method,params=None):
    result=json.loads(fetch(url,{'jsonrpc':'2.0','id':1,'method':method,'params':params or []}))
    if 'error' in result:raise ValueError('Local RPC error')
    return result['result']


def sample(config):
    result={'rpc_healthy':False,'network_ready':False,'metrics_valid':False,'errors':{}}
    try:
        chain=int(rpc(config['local_rpc'],'eth_chainId'),16)
        genesis=rpc(config['local_rpc'],'eth_getBlockByNumber',['0x0',False])['hash']
        height=int(rpc(config['local_rpc'],'eth_blockNumber'),16)
        result.update(chain_id=chain,genesis_hash=genesis,height=height,
                      rpc_healthy=chain==int(str(config['chain_id']),0) and genesis==config['genesis_hash'])
    except Exception as error:result['errors']['rpc']=type(error).__name__
    try:
        # Only this exact route checks primary AND every configured worker swarm.
        fetch(config['network_health_url']);result['network_ready']=True
    except Exception as error:result['errors']['network']=type(error).__name__
    try:
        result.update(metrics(fetch(config['metrics_url'])))
        result['metrics_valid']=True
    except Exception as error:result['errors']['metrics']=type(error).__name__
    return result


class Tracker:
    def __init__(self,config):
        self.config=config;self.tip=None;self.last_advance=None
        self.good=0;self.bad=0;self.ready=False

    def update(self,value,now):
        result=dict(value)
        valid=value.get('metrics_valid',False)
        tip=value.get('tip') if valid else None
        if tip is not None:
            if self.tip is None or tip<self.tip:
                self.last_advance=None;self.good=0;self.ready=False
            elif tip>self.tip:self.last_advance=now
            self.tip=tip
        age=None if self.last_advance is None else now-self.last_advance
        fresh=age is not None and age<=self.config['gossip_fresh_seconds']
        reasons=[]
        for ok,reason in [(value.get('rpc_healthy'),'local-rpc-or-chain-failed'),
                          (valid,'native-metrics-unavailable'),
                          (value.get('observer')==1,'not-observer-mode'),
                          (value.get('network_ready'),'network-disconnected'),
                          (tip is not None and tip>0,'no-authenticated-tip'),
                          (fresh,'gossip-not-advancing'),
                          (valid and value.get('distance',math.inf)<=self.config['max_consensus_lag'],'consensus-lag')]:
            if not ok:reasons.append(reason)
        candidate=not reasons
        self.good=self.good+1 if candidate else 0
        self.bad=0 if candidate else self.bad+1
        if self.good>=self.config['ready_samples']:self.ready=True
        if self.bad>=self.config['unready_samples']:self.ready=False
        # Missing/malformed data, wrong role or wrong chain fail immediately.
        strict=self.ready and value.get('rpc_healthy',False) and valid and value.get('observer')==1
        result.update(ready=bool(strict),raw_ready=candidate,gossip_fresh=fresh,gossip_age_seconds=age,
                      good_samples=self.good,bad_samples=self.bad,
                      reason='synced' if strict and candidate else ('warming' if candidate else ','.join(reasons)),
                      source='native-consensus',gap=value.get('distance'),gap_unit='consensus_outputs')
        return result


def eligible(status):
    return bool(status.get('rpc_healthy') and not status.get('draining') and
                not status.get('sample_stale') and
                (not status.get('metrics_valid') or status.get('observer')==1))


def desired_selection(statuses):
    candidates={name:s for name,s in statuses.items() if eligible(s)}
    healthy=sorted(name for name,s in candidates.items() if s.get('ready'))
    if healthy:return healthy,False,'native-consensus-ready'
    if not candidates:return [],True,'no-responsive-correct-chain-observer'
    # One coordinator ranks a single fallback. Missing metrics do not outrank
    # known execution progress; deterministic names break ties.
    best=sorted(candidates,key=lambda n:(-candidates[n].get('executed',-1),-candidates[n].get('height',-1),n))[0]
    return [best],True,'all-observers-unsynced'


class Selection:
    def __init__(self,handoff_seconds):
        self.handoff_seconds=handoff_seconds;self.previous=set();self.retain_until={}

    def update(self,statuses,now):
        desired,degraded,reason=desired_selection(statuses)
        desired=set(desired)
        for name in self.previous-desired:self.retain_until[name]=now+self.handoff_seconds
        self.previous=desired
        for name in desired:self.retain_until.pop(name,None)
        self.retain_until={n:until for n,until in self.retain_until.items()
                           if until>now and (n not in statuses or eligible(statuses[n]))}
        return {'selected':sorted(desired|set(self.retain_until)),
                'preferred':sorted(desired),'degraded':degraded,'reason':reason,
                'handoff':bool(self.retain_until)}


def public_decision(local,cluster,node):
    if not eligible(local):return {'ready':False,'degraded':True,'reason':'draining-or-rpc-unavailable'}
    if cluster is None:
        # A lost coordinator cannot empty the endpoint: eligible survivors serve
        # degraded, possibly more than one during a network partition.
        return {'ready':True,'degraded':True,'reason':'coordinator-unavailable'}
    selected=cluster.get('selected',[])
    if not selected:
        return {'ready':True,'degraded':True,'reason':'coordinator-has-no-eligible-view'}
    return {'ready':node in selected,'degraded':cluster.get('degraded',False) or not local.get('ready'),
            'reason':cluster.get('reason'),'selected':selected,'handoff':cluster.get('handoff',False)}


def response_code(path,body):
    # Peers must be able to read an unsynced node's RPC eligibility, otherwise
    # the coordinator cannot elect it as a degraded fallback.
    ok=(path in ('/status','/cluster') or body.get('ready',False)) and not body.get('error')
    return 200 if ok else 503


def settings(policy,node,peer_urls):
    config=dict(policy,node=node,peer_status_urls=peer_urls)
    config['coordinator_url']=peer_urls[config['coordinator']].rsplit('/',1)[0]+'/cluster'
    return config


class Monitor:
    def __init__(self,config,clock=time.monotonic,wall=time.time):
        self.c=config;self.clock=clock;self.wall=wall;self.lock=threading.RLock()
        self.tracker=Tracker(config);self.selection=Selection(config['handoff_seconds'])
        self.value={};self.sampled=None;self.cluster=None;self.cluster_at=None;self.last_decision=None

    def status(self):
        with self.lock:
            age=math.inf if self.sampled is None else self.clock()-self.sampled
            stale=age>self.c['health_ttl_seconds']
            value=dict(self.value,node=self.c['node'],sample_age_seconds=None if math.isinf(age) else age,
                       sample_stale=stale,draining=Path('/run/telcoin/draining').exists())
            if stale:value.update(ready=False,rpc_healthy=False,reason='stale-health-sample')
            return value

    def cluster_status(self):
        with self.lock:
            if self.cluster_at is None or self.clock()-self.cluster_at>self.c['health_ttl_seconds']:return None
            return self.cluster

    def collect(self):
        value=sample(self.c);now=self.clock()
        with self.lock:self.value=self.tracker.update(value,now);self.sampled=now
        local=self.status()
        if self.c['node']==self.c['coordinator']:
            statuses={self.c['node']:local}
            for name,url in self.c['peer_status_urls'].items():
                if name==self.c['node']:continue
                try:
                    peer=json.loads(fetch(url))
                    if (peer.get('node')==name and peer.get('source')=='native-consensus' and not peer.get('sample_stale')
                        and peer.get('chain_id')==int(str(self.c['chain_id']),0) and peer.get('genesis_hash')==self.c['genesis_hash']):
                        statuses[name]=peer
                except Exception:pass
            cluster=self.selection.update(statuses,self.clock())
            cluster.update(coordinator=self.c['coordinator'],computed_at=self.wall(),ttl_seconds=self.c['health_ttl_seconds'])
        else:
            cluster=None
            try:
                candidate=json.loads(fetch(self.c['coordinator_url']))
                age=self.wall()-candidate['computed_at']
                if (candidate.get('coordinator')==self.c['coordinator'] and -5<=age<=self.c['health_ttl_seconds']
                    and set(candidate.get('selected',[]))<=set(self.c['peer_status_urls'])):
                    cluster=candidate
            except Exception:pass
        with self.lock:self.cluster=cluster;self.cluster_at=self.clock() if cluster is not None else None
        decision=public_decision(local,cluster,self.c['node'])
        signature=(decision['ready'],decision['degraded'],decision.get('reason'),tuple(decision.get('selected',[])))
        if signature!=self.last_decision:
            logging.warning('RPC selection changed: %s',json.dumps(dict(node=self.c['node'],**decision)))
            self.last_decision=signature

    def response(self,path):
        local=self.status()
        if path=='/status':return local
        if path=='/cluster':return self.cluster_status() or {'error':'coordinator-unavailable'}
        if path=='/readyz':return dict(local,ready=bool(local.get('ready') and not local['draining']))
        if path=='/public-readyz':return dict(local,**public_decision(local,self.cluster_status(),self.c['node']))
        raise KeyError(path)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--config',required=True)
    args=parser.parse_args();config=json.loads(Path(args.config).read_text())
    if config['poll_seconds']<=0 or config['health_ttl_seconds']<=config['poll_seconds'] or config['max_consensus_lag']<0:
        parser.error('Invalid native health policy')
    monitor=Monitor(config)
    def loop():
        while True:
            try:monitor.collect()
            except Exception as error:logging.exception('Native health collection failed: %s',type(error).__name__)
            time.sleep(config['poll_seconds'])
    threading.Thread(target=loop,daemon=True).start()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            try:body=monitor.response(self.path)
            except KeyError:self.send_error(404);return
            data=json.dumps(body).encode()
            self.send_response(response_code(self.path,body));self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        def log_message(self,*_):pass
    ThreadingHTTPServer(('0.0.0.0',9090),Handler).serve_forever()


if __name__=='__main__':main()
