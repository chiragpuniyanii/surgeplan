import itertools
import json
from pathlib import Path
import subprocess
import sys
import unittest

from surgeplan import (Deployment, InputError, Request, analyze,
                       parse_deployments, pod_requests, quantity, rolling_count)

ROOT = Path(__file__).resolve().parent


def cont(name, cpu, memory, sidecar=False):
    c = {"name": name, "resources": {"requests": {"cpu": cpu, "memory": memory}}}
    if sidecar:
        c["restartPolicy"] = "Always"
    return c


class ModelTests(unittest.TestCase):
    def test_quantities(self):
        self.assertEqual(quantity("1500m", "cpu"), quantity("1.5", "cpu"))
        self.assertEqual(quantity("1Gi", "memory"), 2**30)
        self.assertEqual(quantity("1.2e3", "memory"), 1200)
        with self.assertRaises(InputError):
            quantity("2Gi", "cpu")

    def test_scale_rounding(self):
        self.assertEqual(rolling_count("25%", 3, True, "surge"), 1)
        self.assertEqual(rolling_count("25%", 3, False, "unavailable"), 0)
        self.assertEqual(rolling_count("25%", 0, True, "surge"), 0)

    def test_sidecars_order_init_and_overhead(self):
        pod, notes = pod_requests({
            "containers": [cont("web", "300m", "256Mi"), cont("log", "100m", "64Mi")],
            "initContainers": [cont("pre", "900m", "64Mi"),
                               cont("proxy", "200m", "64Mi", True),
                               cont("migrate", "800m", "64Mi")],
            "overhead": {"cpu": "10m", "memory": "32Mi"}})
        self.assertEqual(pod, Request(1010, 416 * 2**20))
        self.assertEqual(notes, [])

    def test_default_limit_fallback_and_missing_warning(self):
        pod, notes = pod_requests({"containers": [
            {"name": "web", "resources": {"limits": {"cpu": "25m"}}}]})
        self.assertEqual(pod, Request(25, 0))
        self.assertEqual(notes, ["web: no memory request or limit"])

    def test_mixed_templates_bound_against_brute_force(self):
        for old_r, new_r, surge in itertools.product(range(5), range(5), range(3)):
            old = Deployment(old_r, 0, "RollingUpdate", Request(500, 100), [])
            new = Deployment(new_r, surge, "RollingUpdate", Request(100, 400), [])
            mixed = [(a * 500 + b * 100, a * 100 + b * 400)
                     for a in range(old_r + 1) for b in range(new_r + 1)
                     if a + b <= max(old_r, new_r + surge)]
            result = analyze({"x": new}, {"x": old})["total_peak_requests"]
            self.assertEqual(result, {"cpu_m": max(x[0] for x in mixed),
                                      "memory_b": max(x[1] for x in mixed)})

    def test_recreate_and_new_workload(self):
        old = Deployment(6, 0, "RollingUpdate", Request(500, 100), [])
        new = Deployment(3, 0, "Recreate", Request(100, 400), [])
        self.assertEqual(analyze({"x": new}, {"x": old})["total_peak_requests"],
                         {"cpu_m": 3000, "memory_b": 1200})
        self.assertEqual(analyze({"x": new}, {})["total_peak_requests"],
                         {"cpu_m": 300, "memory_b": 1200})

    def test_list_non_deployments_and_duplicates(self):
        doc = json.loads((ROOT / "examples/target.json").read_text())
        self.assertEqual(len(parse_deployments({"kind": "List", "items": [
            {"kind": "Service"}, doc]})), 1)
        with self.assertRaisesRegex(InputError, "duplicate"):
            parse_deployments([doc, doc])

    def test_unsupported_pod_level_resources_fail(self):
        with self.assertRaisesRegex(InputError, "pod-level"):
            pod_requests({"resources": {}, "containers": []})


class CLITests(unittest.TestCase):
    def run_cli(self, *args, input=None):
        return subprocess.run([sys.executable, "surgeplan.py", *args], cwd=ROOT,
                              text=True, capture_output=True, input=input)

    def test_documented_example(self):
        r = self.run_cli("examples/target.json", "--baseline", "examples/baseline.json",
                         "--cpu-budget", "1450m", "--format", "json", "--strict-requests")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["total_peak_requests"],
                         {"cpu_m": 1450, "memory_b": 832 * 2**20})

    def test_budget_exit_code(self):
        r = self.run_cli("examples/target.json", "--baseline", "examples/baseline.json",
                         "--cpu-budget", "1400m", "--format", "json")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("1450m", json.loads(r.stdout)["violations"][0])

    def test_namespaced_budget_and_report(self):
        one = json.loads((ROOT / "examples/target.json").read_text())
        other = json.loads(json.dumps(one))
        other["metadata"]["namespace"] = "sandbox"
        r = self.run_cli("-", "--namespace-budget", "demo:1500m:1Gi",
                         "--namespace-budget", "sandbox:1600m:-", "--format", "json",
                         input=json.dumps([one, other]))
        self.assertEqual(r.returncode, 2, r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["namespace_peak_requests"]["demo"]["cpu_m"], 1600)
        self.assertEqual(payload["namespace_peak_requests"]["sandbox"]["cpu_m"], 1600)
        self.assertEqual(payload["total_peak_requests"]["cpu_m"], 3200)
        self.assertEqual(payload["violations"], ["demo: cpu peak 1600m exceeds budget 1500m"])

    def test_invalid_namespace_budgets_fail_closed(self):
        for args in (["absent:1:1Gi"], ["demo:-:-"], ["demo:2:1Gi", "demo:2:1Gi"],
                     ["demo:invalid:-"]):
            inputs = [x for b in args for x in ("--namespace-budget", b)]
            r = self.run_cli("examples/target.json", *inputs)
            self.assertEqual(r.returncode, 1, r.stderr)

    def test_stdin_and_error_exit(self):
        self.assertEqual(self.run_cli("-", input="{no").returncode, 1)
        self.assertEqual(self.run_cli("-", input=(ROOT / "examples/target.json").read_text())
                         .returncode, 0)

    def test_strict_budget(self):
        doc = json.loads((ROOT / "examples/target.json").read_text())
        del doc["spec"]["template"]["spec"]["containers"][0]["resources"]
        r = self.run_cli("-", "--strict-requests", input=json.dumps(doc))
        self.assertEqual(r.returncode, 2, r.stderr)


if __name__ == "__main__":
    unittest.main()
