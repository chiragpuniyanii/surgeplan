# SurgePlan

**Would your next Kubernetes rollout fit its CPU and memory request budget?**
SurgePlan estimates the temporary overlap from old and new Deployment pods before release. It compares rendered manifests offline and can fail CI if the estimate exceeds a budget. No kubeconfig, cloud account, or API key required.

## Quick start

New to the project? Try the [five-minute tester lab](docs/tester-guide.md).

Requires Python 3.10 or newer. No runtime dependencies.

    python3 surgeplan.py examples/target.json --baseline examples/baseline.json --strict-requests
    python3 surgeplan.py examples/target.json --baseline examples/baseline.json --cpu-budget 1400m --format json

The first command estimates **1450m CPU and 832 MiB memory** for a three-replica Deployment with one surge pod. The second exits **2** because **1450m** exceeds the **1400m** budget. CPU and memory are maximized separately: different mixes of old and new pods can produce the two peaks.

Inputs accept an `apps/v1` Deployment, a Kubernetes JSON List, or a JSON array. Supply the rendered pre-change manifest to `--baseline`. Without it, the old and new requests are assumed equal. Use `-` as the target to read JSON from stdin. Run it on rendered JSON, not Helm templates or YAML.

## Namespace budgets

Use repeatable `--namespace-budget NAMESPACE:CPU:MEMORY` to apply a budget to each team or environment separately. Use `-` to skip one resource. These limits can coexist with the aggregate CPU and memory ceilings. An unknown or duplicated namespace is an input error, not a silently skipped policy. Namespace totals are included in JSON under `namespace_peak_requests`.

    python3 surgeplan.py examples/target.json --baseline examples/baseline.json --namespace-budget demo:1450m:1Gi --strict-requests


## Use in GitHub Actions

Check out the caller repository first. The action runs offline against that workspace, requires Bash and Python 3.10+, and doesn't deploy anything.

```yaml
- uses: actions/checkout@v4
- uses: actions/setup-python@v5
  with:
    python-version: '3.13'
- name: Check rollout requests
  id: surgeplan
  uses: chiragpuniyanii/surgeplan@main
  with:
    target: manifests/target.json
    baseline: manifests/baseline.json
    cpu-budget: 3
    namespace-budgets: |
      checkout:1500m:2Gi
      payments:1200m:1Gi
```

Use a full commit SHA instead of `main` in production. The target is required; the baseline and budgets are optional. The Action defaults to strict resource requests. Set `strict-requests: 'false'` only if the missing-resource warnings are acceptable for your environment. The outputs are `exit-code` (0 pass, 1 input error, 2 gate failed) and `report-json` (compact JSON on pass or policy failure). Use `if: always()` on a later reporting step if it must run after failure. The job fails by default when any supplied limit is exceeded or an input is invalid. The report may include deployment names; do not use sensitive manifests in public jobs. 

## Model and limits

- Reports steady projected and peak CPU/memory requests per Deployment, with a sum that assumes all selected rollouts peak concurrently. CPU is in millicores; memory is in bytes.
- Models percentage surge rounding, a separate Recreate envelope, app containers, sequential init containers, restartable init sidecars and explicit pod overhead. If a resource request is missing but its limit is set, that limit is used. Otherwise a warning is emitted; use `--strict-requests` in CI.
- The rolling envelope caps nonterminating old and new replicas by their respective replica counts and the joint cap of `max(baseline replicas, target replicas + maxSurge)`. Deployments present only in the baseline are not included.
- **This is a planning estimate, not a scheduling simulation or upper bound on actual live usage.** It does not model terminating pods, overlapping earlier revisions, HPAs, quotas, other workloads, runtime classes that inject overhead, admission mutations, node bin packing, or per-node capacity. Use admitted requests or render those defaults explicitly when relevant. Pod-level resource budgets are rejected rather than guessed.
- Exit codes: **0** passes; **1** unreadable/unsupported input; **2** budget or strict request failure. JSON output includes a schema version, individual entries, warnings and violations.

See Kubernetes docs on [Deployments](https://kubernetes.io/docs/concepts/workloads/controllers/deployment/), [init containers](https://kubernetes.io/docs/concepts/workloads/pods/init-containers/) and [sidecars](https://kubernetes.io/docs/concepts/workloads/pods/sidecar-containers/).

## Tests and contributions

    python3 -m unittest -v

Please include a minimal, redacted old/new JSON pair, the command, and expected versus actual output when reporting a modeling issue. Do not include production secrets or internal cluster manifests. See [the MIT license](LICENSE).
