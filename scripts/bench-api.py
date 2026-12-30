#!/usr/bin/env python3
"""Counts the API requests, the time and the state size of import_existing and
report_unmanaged on a large zone, without Cloudflare: tests/bench/api runs against a
local imitation of the DNS records API that serves a zone of `hosts` hosts (an A, a TXT
and an MX record each, as configured, plus a stray record per host).

Three steps, in a copy of tests/bench/api in a temporary directory:
  1. plan, with the lookups and an import block for every configured record
  2. apply of that plan (the imports)
  3. a plan with nothing to change (a later run), with the lookups, and with
     --no-lookups-plan also without them; it fails if it plans a change

For each step it prints the requests by kind, the pages of the lookups, the wall time
with pacing off, and the time the requests take at the default pacing of the provider
(4 requests per second, the API limit of 1,200 requests per 5 minutes). After the apply
it prints the size of the state, by data sources and resources.

    python3 scripts/bench-api.py                    # 1,000 hosts
    python3 scripts/bench-api.py --hosts 5000 --no-lookups-plan
    python3 scripts/bench-api.py --json results.json

Needs Terraform and the provider (terraform init downloads it). The imitation answers
only what this configuration asks: listing records by type (and by name), reading a
record; anything else is answered with an error and counted, so the step fails."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "tests/bench/api"
ZONE_ID = "0123456789abcdef0123456789abcdef"
ZONE = "example.com"
PREFIX = f"/client/v4/zones/{ZONE_ID}/dns_records"
DEFAULT_RPS = 4
STAMP = "2026-01-01T00:00:00.000000Z"


def zone(hosts):
    """The records of the zone, by ID: the configured ones and a stray per host."""
    records = []
    for i in range(hosts):
        address = f"10.{i // 65536 % 256}.{i // 256 % 256}.{i % 256}"
        name = f"h{i}.{ZONE}"
        records += [
            {"id": f"a{i:031x}", "name": name, "type": "A", "content": address},
            {"id": f"t{i:031x}", "name": name, "type": "TXT", "content": f"v=spf1 -all h{i}"},
            {"id": f"m{i:031x}", "name": name, "type": "MX", "content": f"mx{i}.example.net", "priority": 10},
            {"id": f"s{i:031x}", "name": f"stray{i}.{ZONE}", "type": "A", "content": "192.0.2.9"},
        ]
    for r in records:
        r.update({
            "zone_id": ZONE_ID, "zone_name": ZONE, "ttl": 300, "proxied": False,
            "proxiable": r["type"] == "A", "comment": None, "tags": [], "settings": {}, "meta": {},
            "created_on": STAMP, "modified_on": STAMP,
        })
    return {r["id"]: r for r in records}


class Api(BaseHTTPRequestHandler):
    records = {}
    counts = Counter()
    pages = Counter()
    lock = threading.Lock()

    def log_message(self, *args):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def count(self, kind, per_page=None):
        with self.lock:
            self.counts[kind] += 1
            if per_page is not None:
                self.pages[per_page] += 1

    def do_GET(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == PREFIX:
            matches = [
                r for r in self.records.values()
                if r["type"] == query.get("type", r["type"])
                and r["name"] == query.get("name.exact", query.get("name", r["name"]))
            ]
            per_page = int(query.get("per_page", 100))
            page = int(query.get("page", 1))
            self.count("list by name" if "name.exact" in query or "name" in query else "list by type", per_page)
            chunk = matches[(page - 1) * per_page:page * per_page]
            self.reply(200, {
                "success": True, "errors": [], "messages": [], "result": chunk,
                "result_info": {"page": page, "per_page": per_page, "count": len(chunk), "total_count": len(matches), "total_pages": max(1, -(-len(matches) // per_page))},
            })
        elif url.path.startswith(PREFIX + "/") and url.path[len(PREFIX) + 1:] in self.records:
            self.count("read record")
            self.reply(200, {"success": True, "errors": [], "messages": [], "result": self.records[url.path[len(PREFIX) + 1:]]})
        else:
            self.unexpected()

    def unexpected(self):
        self.count(f"unexpected {self.command} {urlparse(self.path).path}")
        self.reply(400, {"success": False, "errors": [{"code": 1000, "message": "not imitated"}], "messages": [], "result": None})

    do_POST = do_PUT = do_PATCH = do_DELETE = unexpected


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # A client that closes its connection early (the provider retries) is not an error
        # of the imitation
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


def run(args, cwd, env):
    started = time.monotonic()
    result = subprocess.run(["terraform", *args], cwd=cwd, env=env, capture_output=True, text=True)
    # With -detailed-exitcode, 2 is a plan with changes: after the apply nothing may change
    if result.returncode == 2 and "-detailed-exitcode" in args:
        sys.exit(f"terraform {' '.join(args)} plans changes after the apply, the timing is not of a plan without changes:\n{result.stdout[-3000:]}")
    if result.returncode != 0:
        sys.exit(f"terraform {' '.join(args)} failed:\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}")
    return time.monotonic() - started


def state_sizes(path):
    state = json.loads(path.read_text())
    sizes = Counter()
    for resource in state.get("resources", []):
        sizes[f"{resource['mode']} {resource['type']}.{resource['name']}"] += len(json.dumps(resource))
    return path.stat().st_size, dict(sizes)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--hosts", type=int, default=1000)
    parser.add_argument("--no-lookups-plan", action="store_true", help="also plan without import_existing and report_unmanaged")
    parser.add_argument("--json", help="write the results as JSON")
    parser.add_argument("--keep", action="store_true", help="keep the temporary directory (to read a failed step)")
    args = parser.parse_args()

    Api.records = zone(args.hosts)
    server = Server(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{server.server_port}/client/v4"

    work = Path(tempfile.mkdtemp(prefix="bench-api-"))
    results = {"hosts": args.hosts, "configured": 3 * args.hosts, "zone": len(Api.records), "steps": []}
    try:
        config = work / "tests/bench/api"
        shutil.copytree(ROOT, work, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", ".terraform", "*.tfstate*", "tfplan"))
        # A placeholder token of the length the provider expects: the imitation does not check it
        env = {**os.environ, "CLOUDFLARE_API_TOKEN": "0" * 40, "TF_IN_AUTOMATION": "1", "TF_INPUT": "0", "CHECKPOINT_DISABLE": "1"}
        tf_vars = ["-var", f"hosts={args.hosts}", "-var", f"base_url={base_url}"]
        run(["init", "-input=false"], config, env)

        steps = [
            ("plan with imports", ["plan", "-out=tfplan", "-lock=false", *tf_vars]),
            ("apply (imports)", ["apply", "-lock=false", "-auto-approve", "tfplan"]),
            ("plan, nothing to change", ["plan", "-lock=false", "-detailed-exitcode", *tf_vars]),
        ]
        if args.no_lookups_plan:
            steps.append(("plan without lookups", ["plan", "-lock=false", *tf_vars, "-var", "lookups=false"]))
        for name, command in steps:
            Api.counts.clear()
            Api.pages.clear()
            seconds = run(command, config, env)
            requests = sum(Api.counts.values())
            results["steps"].append({
                "step": name, "seconds": round(seconds, 1), "requests": requests,
                "by_kind": dict(Api.counts), "per_page": dict(Api.pages),
                "seconds_at_default_rps": round(requests / DEFAULT_RPS),
            })
            if name.startswith("apply"):
                size, by_resource = state_sizes(config / "terraform.tfstate")
                results["state_bytes"] = size
                results["state_by_resource"] = by_resource
    finally:
        server.shutdown()
        if args.keep:
            print(f"Kept {work}", file=sys.stderr)
        else:
            shutil.rmtree(work, ignore_errors=True)

    print(f"{args.hosts} hosts: {results['configured']} configured records, {results['zone']} records in the zone\n")
    print("| Step | Requests | By kind | Page size | Time, pacing off (s) | At 4 requests/s (s) |")
    print("| --- | ---: | --- | --- | ---: | ---: |")
    for s in results["steps"]:
        kinds = ", ".join(f"{k}: {v}" for k, v in sorted(s["by_kind"].items()))
        pages = ", ".join(str(p) for p in sorted(s["per_page"])) or "-"
        print(f"| {s['step']} | {s['requests']} | {kinds} | {pages} | {s['seconds']} | {s['seconds_at_default_rps']} |")
    if "state_bytes" in results:
        print(f"\nState after the imports: {results['state_bytes'] / 1048576:.2f} MiB")
        for name, size in sorted(results["state_by_resource"].items(), key=lambda item: -item[1]):
            print(f"  {name}: {size / 1048576:.2f} MiB")
        print(f"  the rest (indentation, check results, outputs): {(results['state_bytes'] - sum(results['state_by_resource'].values())) / 1048576:.2f} MiB")
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=2) + "\n")
    unexpected = [k for s in results["steps"] for k in s["by_kind"] if k.startswith("unexpected")]
    return 1 if unexpected else 0


if __name__ == "__main__":
    sys.exit(main())
