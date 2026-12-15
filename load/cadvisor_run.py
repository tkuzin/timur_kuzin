"""Run the coursework series from the repository root in Ubuntu/WSL."""
import csv
import datetime as dt
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import time
from urllib.request import urlopen
import uuid

COMPOSE = ["docker", "compose", "-f", "load/cadvisor.compose.yml"]
METRICS = "http://127.0.0.1:28180/metrics"
WORK = Path(".local/cadvisor-raw")
FIELDS = ["s", "app_cpu", "app_MiB", "db_cpu", "db_MiB", "connections", "active"]


def compose(*args, **kwargs):
    kwargs.setdefault("check", True)
    return subprocess.run(COMPOSE + list(args), **kwargs)


def output(*args, **kwargs):
    return compose(*args, capture_output=True, text=True, **kwargs).stdout.strip()


def sql(statement, database="postgres"):
    return output("exec", "-T", "db", "psql", "-U", "postgres", "-d", database,
                  "-Atq", "-v", "ON_ERROR_STOP=1", "-c", statement)


def container(service):
    name = output("ps", "-q", service)
    return subprocess.check_output(["docker", "inspect", "--format", "{{.Id}}", name], text=True).strip()


def observe(api, db):
    with urlopen(METRICS, timeout=4) as response:
        body = response.read().decode()
    readings = {}
    cpu_per_core = {}
    for line in body.splitlines():
        match = re.match(r'(container_cpu_usage_seconds_total|container_memory_working_set_bytes)\{([^}]*)\}\s+(\S+)(?:\s+(\d+))?', line)
        if not match:
            continue
        metric, labels, value, stamp = match.groups()
        for name, cid in (("api", api), ("db", db)):
            if cid not in labels:
                continue
            if metric == "container_memory_working_set_bytes":
                readings[name + "_memory"] = float(value)
            elif 'cpu="total"' in labels or 'cpu="' not in labels:
                readings[name + "_cpu"] = float(value)
                readings[name + "_stamp"] = int(stamp) / 1000 if stamp else time.time()
            else:
                cpu_per_core.setdefault(name, []).append((float(value), stamp))
    for name, values in cpu_per_core.items():
        if name + "_cpu" not in readings:
            readings[name + "_cpu"] = sum(x[0] for x in values)
            readings[name + "_stamp"] = int(values[0][1]) / 1000 if values[0][1] else time.time()
    if len(readings) != 6:
        raise LookupError(f"cAdvisor has no complete metrics for the two containers: {sorted(readings)}")
    return readings


def wait_for_observer(api, db):
    for _ in range(35):
        try:
            return observe(api, db)
        except (OSError, LookupError):
            time.sleep(1)
    return observe(api, db)


def env_for(database, workers=1):
    return dict(os.environ, TRIAL_DB=database, API_WORKERS=str(workers))


def start_api(env):
    compose("up", "-d", "--no-deps", "--force-recreate", "api", env=env)
    probe = ("import httpx; assert httpx.get('http://127.0.0.1:8082/api/me',"
             "timeout=1).status_code==401")
    for _ in range(45):
        if compose("exec", "-T", "api", "python", "-c", probe, env=env, check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            return
        time.sleep(.4)
    raise RuntimeError("API did not start")


def csv_file(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerows(rows)


def parse_k6(raw, log):
    samples, codes = [], {}
    drops = errors = 0
    for line in raw.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record["type"] != "Point":
            continue
        metric, data = record["metric"], record["data"]
        value = data["value"]
        if metric == "operation_ms":
            epoch = dt.datetime.fromisoformat(data["time"].replace("Z", "+00:00")).timestamp()
            samples.append((epoch, value, data["tags"]["op"]))
        elif metric == "dropped_iterations":
            drops += int(value)
        elif metric == "operation_errors":
            errors += int(value)
        elif metric == "operations":
            code = data["tags"]["status"]
            codes[code] = codes.get(code, 0) + 1
    if not samples or len(samples) != sum(codes.values()):
        raise RuntimeError(f"Incomplete k6 series: {raw}")
    latencies = [row[1] for row in samples]
    match = re.search(r"operations\.+:\s+\d+\s+([\d.]+)/s", log.read_text(encoding="utf8"))
    if not match:
        raise RuntimeError("Missing measured operations/s in k6 log")
    p95 = statistics.quantiles(latencies, n=100, method="inclusive")[94] if len(samples) > 1 else latencies[0]
    summary = dict(n=len(samples), med=statistics.median(latencies), p95=p95, max=max(latencies),
                   err=100 * errors / len(samples), drop=drops, actual=float(match[1]), codes=codes,
                   passed=p95 < 500 and errors / len(samples) < .01)
    return samples, summary


def collect_step(out, reference, mode, rate, workers=1, profile=False, background=()):
    out.mkdir(parents=True, exist_ok=True)
    trial = reference + "_trial"
    tag = f"{mode}-{rate}-{workers}" + ("-profile" if profile else "")
    print(f"Starting {out.name}/{tag}", flush=True)
    sql(f"CREATE DATABASE {trial} TEMPLATE {reference}")
    env = env_for(trial, workers)
    if background:
        env["TICKET_QUEUE"] = trial + "_" + tag
    rows, raw_readings = [], []
    k6 = profiler = None
    try:
        start_api(env)
        if background:
            compose("up", "-d", "--no-deps", "--force-recreate", *background, env=env)
        api, db = container("api"), container("db")
        previous = wait_for_observer(api, db)
        time.sleep(2)
        raw = WORK / f"{out.name}-{tag}-{reference}.json"
        logfile = out / (tag + "-k6.log")
        with logfile.open("w", encoding="utf8") as log, (WORK / "profiler.log").open("w") as spy_log:
            k6 = subprocess.Popen(COMPOSE + ["run", "--rm", "--no-deps", "-e", f"MODE={mode}",
                                            "-e", f"RATE={rate}", "-e", "DURATION=30s", "k6", "run",
                                            "--quiet", "--out", f"json=/results/{raw.name}", "/test/test.js"],
                                  env=env, stdout=log, stderr=subprocess.STDOUT)
            started = time.monotonic()
            while k6.poll() is None:
                captured = time.time()
                current = observe(api, db)
                counts = [int(x) for x in sql(
                    "SELECT count(*), count(*) FILTER (WHERE state='active') "
                    f"FROM pg_stat_activity WHERE datname='{trial}'").split("|")]
                deltas = [current[n + "_stamp"] - previous[n + "_stamp"] for n in ("api", "db")]
                if min(deltas) > 0:
                    row = [captured]
                    for name, delta in zip(("api", "db"), deltas):
                        cpu = 100 * (current[name + "_cpu"] - previous[name + "_cpu"]) / delta
                        row.extend([round(cpu, 2), round(current[name + "_memory"] / 2**20, 2)])
                    rows.append(row + counts)
                    raw_readings.append(dict(captured=captured, **current, connections=counts[0], active=counts[1]))
                    previous = current
                if profile and profiler is None and time.monotonic() - started >= 5:
                    profiler = subprocess.Popen(
                        COMPOSE + ["exec", "-T", "api", "py-spy", "record", "--pid", "1", "--rate", "50",
                                   "--duration", "18", "--format", "raw", "--output", "/tmp/cadvisor-profile.txt"],
                        env=env, stdout=spy_log, stderr=subprocess.STDOUT)
                time.sleep(max(0.05, 1 - (time.time() - captured)))
        if k6.returncode not in (0, 99):
            raise RuntimeError(f"k6 exit {k6.returncode}: {logfile}")
        if profile:
            if profiler is None or profiler.wait(timeout=25):
                raise RuntimeError(f"py-spy failed: {(WORK / 'profiler.log').read_text()}")
            (out / "profile.txt").write_text(output("exec", "-T", "api", "cat", "/tmp/cadvisor-profile.txt") + "\n", encoding="utf8")
            (out / "profile.log").write_bytes((WORK / "profiler.log").read_bytes())
        samples, summary = parse_k6(raw, logfile)
        zero = min(epoch - ms / 1000 for epoch, ms, _ in samples)
        csv_file(out / (tag + "-resources.csv"), FIELDS,
                 [[round(row[0] - zero, 3), *row[1:]] for row in rows])
        (out / (tag + "-cadvisor.json")).write_text(json.dumps(raw_readings, indent=2), encoding="utf8")
        csv_file(out / (tag + "-requests.csv"), ["epoch", "ms", "operation"], samples)
        summary.update(tag=tag, rate=rate)
        (out / (tag + ".json")).write_text(json.dumps(summary, indent=2), encoding="utf8")
        print(summary, flush=True)
        return summary
    finally:
        for process in (k6, profiler):
            if process is not None and process.poll() is None:
                process.terminate()
                process.wait(timeout=15)
        with (out / (tag + "-server.log")).open("w", encoding="utf8") as log:
            compose("logs", "--no-color", "api", env=env, stdout=log, stderr=subprocess.STDOUT, check=False)
        compose("stop", "api", env=env)
        if background:
            compose("stop", *background, env=env)
        sql(f"DROP DATABASE {trial} WITH (FORCE)")


def idle():
    def reading():
        values = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
        return sum(values), values[3] + values[4]

    total, inactive = reading()
    quiet = 0
    for _ in range(90):
        time.sleep(1)
        now, idle_now = reading()
        busy = 1 - (idle_now - inactive) / max(now - total, 1)
        quiet = quiet + 1 if busy < .30 else 0
        if quiet >= 3:
            return
        total, inactive = now, idle_now
    raise RuntimeError("Host did not return to idle")


def run():
    WORK.mkdir(parents=True, exist_ok=True)
    os.environ.update(RUN_UID=str(os.getuid()), RUN_GID=str(os.getgid()))
    out = Path(os.environ.get("CADVISOR_OUTPUT", "artifacts/stage2-cadvisor"))
    out.mkdir(parents=True, exist_ok=True)
    reference = "dz2_seed_" + uuid.uuid4().hex[:10]
    compose("up", "-d", "--wait", "db", "cadvisor")
    sql(f"CREATE DATABASE {reference}")
    env = env_for(reference)
    try:
        url = f"postgresql+psycopg://postgres:stage2-local@db/{reference}"
        for module, extra in (("scripts.init_db", []), ("scripts.seed", ["work"])):
            compose("run", "--rm", "--no-deps", "-e", f"DATABASE_URL={url}", "api", "python", "-m", module, *extra)
        (out / "environment.json").write_text(json.dumps(dict(
            started=dt.datetime.now(dt.timezone.utc).isoformat(),
            k6=output("run", "--rm", "--no-deps", "k6", "version").splitlines()[-1],
            postgres=sql("SHOW server_version"), kernel=os.uname().release,
            logical_cpus=os.cpu_count(), memory=Path("/proc/meminfo").read_text().splitlines()[0],
            cadvisor=urlopen("http://127.0.0.1:28180/api/v2.0/version", timeout=5).read().decode().strip()),
            indent=2), encoding="utf8")
        for query in (
            "SELECT count(*) FROM timur_kuzin.tickets WHERE status='new' AND category_id=1",
            "SELECT * FROM timur_kuzin.tickets ORDER BY created_at DESC,id DESC LIMIT 20",
            "SELECT * FROM timur_kuzin.comments WHERE ticket_id=1",
        ):
            with (out / "plans.txt").open("a", encoding="utf8") as log:
                log.write(query + "\n" + sql("EXPLAIN (ANALYZE,BUFFERS) " + query, reference) + "\n\n")
        start_api(env)
        try:
            with (out / "smoke.log").open("w", encoding="utf8") as log:
                compose("run", "--rm", "--no-deps", "k6", "run", "--quiet", "/test/smoke.js",
                        env=env, stdout=log, stderr=subprocess.STDOUT)
        finally:
            compose("stop", "api", env=env)
        mix_rates = []
        for rate in (1, 2, 4, 8, 16, 32, 64, 128):
            idle()
            result = collect_step(out, reference, "mixed", rate)
            mix_rates.append(rate)
            if not result["passed"]:
                break
        for rate in sorted(set(mix_rates[:2] + mix_rates[-2:])):
            idle()
            collect_step(out / "repeat", reference, "mixed", rate)
        heavy = []
        for rate in (1, 2, 4, 8, 16):
            idle()
            result = collect_step(out, reference, "heavy", rate)
            heavy.append(result)
            if len(heavy) >= 3 and result["drop"] > 0:
                break
        idle()
        collect_step(out, reference, "heavy", max(1, round(heavy[-1]["actual"])), profile=True)
        idle()
        collect_step(out, reference, "mixed", mix_rates[-1], workers=2)
    finally:
        sql(f"DROP DATABASE {reference} WITH (FORCE)")


if __name__ == "__main__":
    run()
