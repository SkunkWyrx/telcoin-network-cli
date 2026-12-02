# Native consensus readiness

Both network profiles use `scripts/pool/native_health.py`. Network-specific policy
lives in `infra/pool/{adiri,mainnet}-native-health.json`: chain ID and approved
genesis stay separate; readiness and fallback behavior are shared. No external RPC
is a health oracle. EVM height and `eth_syncing` do not establish observer sync.

Nodes expose Prometheus on `127.0.0.1:9101` and core health on `127.0.0.1:8080`.
The sidecar listens privately on 9090. Keep 9101/8080 off public interfaces and
permit management/observer subnets to reach 9090; do not publish it through HTTPS.

Strict readiness requires correct local chain/genesis, observer mode, healthy
primary/worker peers, a positive authenticated tip observed increasing within
60 seconds, and distance at most 50 consensus outputs. Poll every 5 seconds,
expire samples after 20 seconds, admit after 3 good samples and normally remove
after 2 bad samples. Missing metrics, wrong role or bad RPC fails immediately.
A static tip, even with zero distance, is not healthy after startup.

- `/status`: HTTP 200 with strict readiness and consensus fields, even when behind.
- `/readyz`: strict readiness, additionally refusing a drained node.
- `/public-readyz`: public serving decision, including an explicitly degraded fallback.
- `/cluster`: private coordinator selection and freshness timestamp.

The permanent observer coordinates peer status. All synced nodes serve. If all
are unready, select one responsive correct-chain observer, favoring the highest
executed consensus output. Overlap selection handoffs for 30 seconds. Coordinator
loss allows responsive survivors to serve degraded, potentially more than one
in a partition. Dead, drained and wrong-network nodes are excluded. There must
be at least one working RPC process; a load balancer cannot recover a dead fleet.

Management displays native consensus distance in **consensus outputs**, alongside
EVM block height and running version. Independent monitoring samples public RPC
availability and discovers its actual public backends through Azure. The existing
`LagIncident` signal now means none of those backends passes native readiness;
missing/stale native status also counts as unhealthy. Three consecutive one-minute
samples trigger the existing stateful alert. Email delivery uses the existing
Azure action group and alert rules; this does not add an email every poll.
The management identity needs Reader on the observer resource group to discover
load-balancer/NIC metadata. It needs no key or passphrase access for health checks.

## Adiri rollout on the existing build

The December 2 migration retains commit
`6380674fb32a1aa03dbdf611e3b81581030fe886` and image digest
`sha256:5d55e752ab8a3344b968a537f0f43f6ee6b43fd564022da154b96c0b7398cdc8`.
Do not substitute mainnet's image or regenerate an existing observer's keys.

With one permanent observer, prepare a temporary observer on the same image from
a consistent snapshot pair, give it unique keys, enable native instrumentation,
and wait for strict sync. Verify its certificate, API-key policy and public probe,
then admit it to the public pool. Only then restart the permanent node:

```bash
python3 scripts/pool/roll-native-health.py \
  --config /path/to/private-current-two-node-profile.json \
  --node adiri-observer-small-c6f2b82d --keeper TEMPORARY_OBSERVER \
  --image "$EXISTING_PINNED_ADIRI_IMAGE" --apply
```

The command verifies image/identity, requires a serving strictly synced keeper,
drains one target, adds only loopback instrumentation to its existing entrypoint,
restarts it gracefully, and waits for native readiness and normal public selection.
It restores prior runtime files on failure. Without `--apply` it only describes
changes. Run one target at a time; continuously sample public RPC during rollout.

After the permanent node is synced and publicly admitted, remove the temporary
observer, its dedicated disks/networking and vault role assignments. Refresh the
remaining sidecar to a one-node peer graph. Preserve the existing backup snapshots.
Update the trusted runner's network profile after merging so future lifecycle
operations cannot reinstall the legacy checks. The management website release
uses its existing GitHub approval gate and does not restart observers.

## December 2 acceptance

Adiri's existing temporary VM was uninitialized. It received its own on-host
passphrase and keys, replayed its existing snapshot-derived data, and reached
zero native consensus distance on the unchanged image. Its TLS and API-key policy
were verified before public admission. The permanent observer then restarted
once with a synced serving keeper and recovered strict native readiness at zero
distance, retaining its original identity and image.

The temporary VM, all its disks, NIC, public IP, NSG and identity role assignments
were removed afterward. The permanent sidecar now has a one-node peer graph.
Both private and public load-balancer probes use degraded-aware serving readiness.
The management release succeeded through its normal approval gate; Azure reported
zero lag and outage incident signals after deployment. Existing backup snapshots
were retained. The on-demand runner profile was updated and its VM deallocated;
the prior lifecycle-automation setting was restored. An existing failed-backup
marker remains paused for separate operator review rather than claiming a backup
was created by this migration.
