# Five-minute tester lab

No Kubernetes cluster, cloud account or API key needed. These inputs are synthetic. You need Git and Python 3.10+.

    git clone https://github.com/chiragpuniyanii/surgeplan.git
    cd surgeplan
    python3 surgeplan.py examples/target.json --baseline examples/baseline.json --cpu-budget 1400m --strict-requests
    echo $?

Expected: peak **1450m CPU and 832 MiB memory** (872415232 bytes). The budget check intentionally fails; exit code **2**. The candidate steady-state CPU request is 1200m.

Change the budget to 1450m and read structured output:

    python3 surgeplan.py examples/target.json --baseline examples/baseline.json --cpu-budget 1450m --strict-requests --format json
    echo $?

Expected: exit code **0**, empty `violations`. Compare `steady_requests` with `peak_requests`. This estimates request overlap, not node placement or measured utilization.

[Open a tester report](https://github.com/chiragpuniyanii/surgeplan/issues/new?template=tester-feedback.yml) if setup fails, output differs, or any step is confusing. Include the command, your OS and Python version, and expected versus actual behavior. Use synthetic inputs only; never attach private manifests or credentials. See the [rollout model](rollout-model.md) for assumptions.
