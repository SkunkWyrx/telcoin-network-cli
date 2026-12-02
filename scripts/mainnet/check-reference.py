#!/usr/bin/env python3
"""Read-only reference RPC/egress probes executed on the observer VMs, never locally."""
import argparse
import json
import activate
import readiness


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference-rpc',default='https://rpc.telcoin.network')
    parser.add_argument('--node',choices=list(readiness.EXPECTED),action='append')
    parser.add_argument('--check-egress',action='store_true',help='Also query api.ipify.org from each VM to verify its public outbound address')
    args=parser.parse_args()
    activate.validate_reference_url(args.reference_rpc)
    verified=True
    for name in args.node or readiness.EXPECTED:
        report=activate.sample_reference(name,args.reference_rpc,args.check_egress)
        report['node']=name
        report['expected_egress_ip']=readiness.EXPECTED[name][0]
        report['reference_is_mainnet']=not report.get('error_type') and report.get('chain_id')==731
        if args.check_egress:report['egress_matches']=report.get('egress_ip')==report['expected_egress_ip']
        verified=verified and report['reference_is_mainnet'] and (not args.check_egress or report['egress_matches'])
        print(json.dumps(report,indent=2),flush=True)
    return 0 if verified else 2


if __name__=='__main__':raise SystemExit(main())
