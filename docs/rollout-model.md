# Rollout capacity model

## What this gate answers
Will the modeled CPU and memory requests fit during old/new Deployment overlap? It does not predict placement or actual usage. Use manifests rendered with the configuration you intend to apply.

## Worked example
Three replicas, maxSurge 25%: round up to one surge pod. The old pod requests 250m CPU and 160 MiB; the new pod requests 400m and 224 MiB. The worst mix for both resources is one old plus three new: 1450m and 832 MiB. Steady state is 1200m and 672 MiB. A 1400m budget therefore fits steady state but fails the rollout gate.

## How the bound is computed
For each resource, allocate the available nonterminating pod slots to the higher-request version first, up to its replica count, then to the other version. The cap is the greater of the old replica count and the target replica count plus resolved surge. CPU and memory are optimized independently; they need not peak in the same pod mix. The test suite compares this closed form against a brute-force enumeration of small cases.

## Operating checklist
1. Keep the previous rendered JSON as a build artifact; compare it with the candidate.
2. Set explicit CPU and memory requests and use --strict-requests to flag missing resource data.
3. Choose a budget backed by observed headroom, not full cluster capacity.
4. On a failed gate, investigate requests, rollout concurrency, replicas and surge; do not raise the budget blindly.
5. Check topology, quotas, autoscaling and termination behavior separately in staging.

## Boundaries
This is an offline estimate, not a Kubernetes scheduler or a production safety guarantee. It does not count terminating pods, external workloads, admission defaults not present in the input, or extra overlapping revisions. The fixture is synthetic and is not an adoption or performance benchmark.
