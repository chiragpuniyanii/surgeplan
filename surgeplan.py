"""Estimate Kubernetes Deployment rollout request envelopes from JSON."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from fractions import Fraction
import json
from pathlib import Path
import re
import sys


class InputError(ValueError):
    """The supplied manifest or budget cannot be evaluated safely."""


UNITS = {"": 1, "n": Fraction(1, 10**9), "u": Fraction(1, 10**6),
         "m": Fraction(1, 1000)}
UNITS.update({name: 1000**i for i, name in enumerate("kMGTPE", 1)})
UNITS.update({name + "i": 1024**i for i, name in enumerate("KMGTPE", 1)})
QUANTITY = re.compile(r"([+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))([eE][+-]?[0-9]+|[a-zA-Z]*)")


def quantity(value, resource):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise InputError(f"{resource}: use a nonnegative quantity; quote decimals")
    text = str(value)
    match = QUANTITY.fullmatch(text) if len(text) <= 80 else None
    if not match:
        raise InputError(f"{resource}: unsupported quantity {text[:80]!r}")
    number, suffix = match.groups()
    if len(suffix) > 1 and suffix[0] in "Ee" and suffix not in UNITS:
        exponent = int(suffix[1:])
        if abs(exponent) > 30:
            raise InputError(f"{resource}: exponent outside supported range")
        multiplier = Fraction(10) ** exponent
    else:
        if suffix not in UNITS or (resource == "cpu" and suffix.endswith("i")):
            raise InputError(f"{resource}: unsupported suffix {suffix!r}")
        multiplier = UNITS[suffix]
    return Fraction(number) * multiplier


def ceil(n):
    return -(-n.numerator // n.denominator)


@dataclass(frozen=True)
class Request:
    cpu_m: int = 0
    memory_b: int = 0

    def __add__(self, other):
        return Request(self.cpu_m + other.cpu_m, self.memory_b + other.memory_b)

    def __mul__(self, n):
        return Request(self.cpu_m * n, self.memory_b * n)

    def maximum(self, other):
        return Request(max(self.cpu_m, other.cpu_m), max(self.memory_b, other.memory_b))


def mapping(value, where):
    if not isinstance(value, dict):
        raise InputError(f"{where}: expected an object")
    return value


def array(value, where):
    if not isinstance(value, list):
        raise InputError(f"{where}: expected an array")
    return value


def count(value, where):
    if type(value) is not int or not 0 <= value <= 2**31 - 1:
        raise InputError(f"{where}: expected a nonnegative integer")
    return value


def requests(fields):
    return Request(ceil(quantity(fields.get("cpu", 0), "cpu") * 1000),
                   ceil(quantity(fields.get("memory", 0), "memory")))


def pod_requests(pod):
    if "resources" in pod:
        raise InputError("pod-level resources are not modeled; use container requests")
    steady = Request()
    per_init_peak = Request()
    sidecars = Request()
    notes = []

    def container_request(container):
        container = mapping(container, "container")
        resources = mapping(container.get("resources", {}), "container resources")
        requested = mapping(resources.get("requests", {}), "container requests")
        limits = mapping(resources.get("limits", {}), "container limits")
        values = {}
        for name in ("cpu", "memory"):
            if name in requested:
                values[name] = requested[name]
            elif name in limits:
                values[name] = limits[name]
            else:
                notes.append(f"{container.get('name', '<unnamed>')}: no {name} request or limit")
        return requests(values)

    apps = array(pod.get("containers"), "containers")
    if not apps:
        raise InputError("at least one app container is required")
    for container in apps:
        steady += container_request(container)
    for container in array(pod.get("initContainers", []), "initContainers"):
        amount = container_request(container)
        if container.get("restartPolicy") == "Always":
            sidecars += amount
            per_init_peak = per_init_peak.maximum(sidecars)
        else:
            per_init_peak = per_init_peak.maximum(sidecars + amount)
    overhead = requests(mapping(pod.get("overhead", {}), "pod overhead"))
    return (steady + sidecars).maximum(per_init_peak) + overhead, notes


@dataclass(frozen=True)
class Deployment:
    replicas: int
    surge: int
    strategy: str
    pod: Request
    missing: list[str]


def rolling_count(value, replicas, round_up, field):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}%", value):
        percentage = int(value[:-1])
        if percentage > 100:
            raise InputError(f"{field}: percentage cannot exceed 100")
        scaled = Fraction(replicas * percentage, 100)
        return ceil(scaled) if round_up else int(scaled)
    return count(value, field)


def parse_deployments(document):
    def flatten(value, depth=0):
        if depth > 16:
            raise InputError("nested manifests are too deep")
        if isinstance(value, list):
            for child in value:
                yield from flatten(child, depth + 1)
        else:
            obj = mapping(value, "manifest")
            if obj.get("kind") == "List":
                yield from flatten(array(obj.get("items"), "List.items"), depth + 1)
            else:
                yield obj

    deployments = {}
    for obj in flatten(document):
        if obj.get("kind") != "Deployment":
            continue
        if obj.get("apiVersion") != "apps/v1":
            raise InputError("only apps/v1 Deployments are supported")
        meta = mapping(obj.get("metadata"), "metadata")
        name, namespace = meta.get("name"), meta.get("namespace", "default")
        if any(not isinstance(v, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", v)
               for v in (namespace, name)):
            raise InputError("Deployment requires a concrete namespace and name")
        key = f"{namespace}/{name}"
        if key in deployments:
            raise InputError(f"{key}: duplicate Deployment")
        spec = mapping(obj.get("spec"), f"{key}: spec")
        replicas = count(spec.get("replicas", 1), f"{key}: replicas")
        strategy = mapping(spec.get("strategy", {}), f"{key}: strategy")
        mode = strategy.get("type", "RollingUpdate")
        if mode not in ("RollingUpdate", "Recreate"):
            raise InputError(f"{key}: unsupported strategy {mode!r}")
        surge = 0
        if mode == "RollingUpdate":
            ru = mapping(strategy.get("rollingUpdate", {}), f"{key}: rollingUpdate")
            surge = rolling_count(ru.get("maxSurge", "25%"), replicas, True, "maxSurge")
            unavailable = ru.get("maxUnavailable", "25%")
            rolling_count(unavailable, replicas, False, "maxUnavailable")
            if ru.get("maxSurge", "25%") in (0, "0%") and unavailable in (0, "0%"):
                raise InputError(f"{key}: maxSurge and maxUnavailable cannot both be zero")
        template = mapping(spec.get("template"), f"{key}: template")
        pod, notes = pod_requests(mapping(template.get("spec"), f"{key}: PodSpec"))
        deployments[key] = Deployment(replicas, surge, mode, pod, notes)
    if not deployments:
        raise InputError("no apps/v1 Deployments found")
    return deployments


def analyze(target, baseline):
    warnings = []
    entries = []
    totals = Request()
    namespace_totals: dict[str, Request] = {}
    for key in sorted(target):
        new = target[key]
        old = baseline.get(key) if baseline is not None else new
        if old is None:
            peak = new.pod * new.replicas
        elif new.strategy == "Recreate":
            peak = (old.pod * old.replicas).maximum(new.pod * new.replicas)
        else:
            # Each resource can peak at a different old/new mix. Maximize it
            # independently under the replica bounds and shared pod-count cap.
            cap = max(old.replicas, new.replicas + new.surge)

            def max_mix(previous, upcoming):
                if previous >= upcoming:
                    keep = min(old.replicas, cap)
                    return keep * previous + min(new.replicas, cap - keep) * upcoming
                create = min(new.replicas, cap)
                return create * upcoming + min(old.replicas, cap - create) * previous

            peak = Request(max_mix(old.pod.cpu_m, new.pod.cpu_m),
                           max_mix(old.pod.memory_b, new.pod.memory_b))
        notes = [f"target/{msg}" for msg in new.missing]
        if old is not None and baseline is not None:
            notes += [f"baseline/{msg}" for msg in old.missing]
        warnings.extend(f"{key}: {msg}" for msg in notes)
        totals += peak
        namespace = key.split("/", 1)[0]
        namespace_totals[namespace] = namespace_totals.get(namespace, Request()) + peak
        entries.append({"deployment": key, "strategy": new.strategy, "replicas": new.replicas,
                        "max_surge": new.surge, "peak_requests": asdict(peak),
                        "steady_requests": asdict(new.pod * new.replicas)})
    return {"schema_version": 1, "mode": "comparison" if baseline is not None else "steady-template",
            "deployments": entries, "total_peak_requests": asdict(totals),
            "namespace_peak_requests": {name: asdict(val) for name, val in sorted(namespace_totals.items())},
            "warnings": warnings}


def read_json(path):
    stream = sys.stdin if path == "-" else Path(path).open(encoding="utf-8")
    try:
        data = stream.read(8 * 1024 * 1024 + 1)
    finally:
        if path != "-":
            stream.close()
    if len(data) > 8 * 1024 * 1024:
        raise InputError("manifest exceeds 8 MiB character limit")
    return json.loads(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="Kubernetes manifest JSON, or - for stdin")
    parser.add_argument("--baseline", help="previous manifest JSON")
    parser.add_argument("--cpu-budget", help="aggregate CPU request ceiling, e.g. 2500m")
    parser.add_argument("--memory-budget", help="aggregate memory request ceiling, e.g. 4Gi")
    parser.add_argument("--namespace-budget", action="append", default=[],
                        metavar="NAMESPACE:CPU:MEMORY",
                        help="repeatable per-namespace ceiling; use - for an unchecked resource")
    parser.add_argument("--strict-requests", action="store_true",
                        help="fail if any modeled container lacks a CPU or memory request/limit")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    try:
        if args.baseline == "-" and args.target == "-":
            raise InputError("stdin can only provide one input")
        target = parse_deployments(read_json(args.target))
        baseline = parse_deployments(read_json(args.baseline)) if args.baseline else None
        result = analyze(target, baseline)
        total = result["total_peak_requests"]
        violations = []
        for resource, value, option, scale in (
            ("cpu", total["cpu_m"], args.cpu_budget, 1000),
            ("memory", total["memory_b"], args.memory_budget, 1),
        ):
            if option is not None and value > quantity(option, resource) * scale:
                unit = "m" if resource == "cpu" else "B"
                violations.append(f"{resource} peak {value}{unit} exceeds budget {option}")
        seen = set()
        scopes = result["namespace_peak_requests"]
        for budget in args.namespace_budget:
            parts = budget.split(":")
            if len(parts) != 3 or not parts[0] or parts[1:] == ["-", "-"]:
                raise InputError("namespace budget must be NAMESPACE:CPU:MEMORY; at least one ceiling required")
            ns, cpu, memory = parts
            if ns not in scopes:
                raise InputError(f"namespace budget does not match a target Deployment: {ns!r}")
            if ns in seen:
                raise InputError(f"duplicate namespace budget: {ns!r}")
            seen.add(ns)
            for resource, field, limit, scale, units in (
                ("cpu", "cpu_m", cpu, 1000, "m"),
                ("memory", "memory_b", memory, 1, "B"),
            ):
                if limit != "-" and scopes[ns][field] > quantity(limit, resource) * scale:
                    violations.append(f"{ns}: {resource} peak {scopes[ns][field]}{units} exceeds budget {limit}")
        if args.strict_requests and result["warnings"]:
            violations.append("strict requests: at least one container has missing resource data")
        result["violations"] = violations
        if args.format == "json":
            print(json.dumps(result, indent=2))
        else:
            for row in result["deployments"]:
                peak = row["peak_requests"]
                print(f"{row['deployment']}: {row['replicas']} replicas + {row['max_surge']} surge | "
                      f"peak {peak['cpu_m']}m CPU, {peak['memory_b']} B memory")
            for ns, peak in result["namespace_peak_requests"].items():
                print(f"Namespace {ns}: {peak['cpu_m']}m CPU, {peak['memory_b']} B memory")
            print(f"Total estimated peak: {total['cpu_m']}m CPU, {total['memory_b']} B memory")
            for note in result["warnings"]:
                print(f"WARNING: {note}", file=sys.stderr)
            for violation in violations:
                print(f"BUDGET CHECK FAILED: {violation}", file=sys.stderr)
        return 2 if violations else 0
    except (OSError, ValueError, RecursionError) as exc:
        print(f"surgeplan: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
