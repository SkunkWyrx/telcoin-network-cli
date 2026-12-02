#!/usr/bin/env python3
"""Grant the Adiri management monitor metadata-only observer inventory access."""
import argparse,json,subprocess
from pathlib import Path

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true');args=parser.parse_args()
    profile=json.loads((Path(__file__).resolve().parents[1]/'infra/pool/adiri.json').read_text())
    def az(*a):return json.loads(subprocess.check_output(['az',*a,'--subscription',profile['subscription'],'-o','json'],text=True))
    group=profile['resource_group'];app=az('containerapp','show','-g',group,'-n','oprail-observer-mgmt-adiri')
    if app.get('tags',{}).get('purpose')!='oprail-observer-management' or app['tags'].get('network')!='adiri':raise ValueError('Unexpected management target')
    principal=app['identity']['principalId'];scope='/subscriptions/'+profile['subscription']+'/resourceGroups/'+group
    roles=az('role','assignment','list','--scope',scope,'--assignee',principal,'--fill-principal-name','false')
    exists=any(r.get('roleDefinitionName')=='Reader' and r['scope'].lower()==scope.lower() for r in roles)
    print(json.dumps({'principal':principal,'role':'Reader','scope':scope,'already_assigned':exists,'apply':args.apply}))
    if args.apply and not exists:az('role','assignment','create','--assignee-object-id',principal,'--assignee-principal-type','ServicePrincipal','--role','Reader','--scope',scope)

if __name__=='__main__':main()
