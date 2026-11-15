#!/usr/bin/env python3
"""vastre - command line client.

Mirrors the shape of the `vastai` CLI: subcommands are two words
(`search offers`, `create instance`, `show instances`), the API key lives in
~/.vastre_api_key, and `--raw` emits the server's JSON untouched.
"""
import argparse
import json
import os
import sys
from pathlib import Path

import requests

KEY_FILE = Path(os.path.expanduser("~/.vastre_api_key"))
DEFAULT_SERVER = os.environ.get("VASTRE_SERVER", "http://localhost:8000")


def api_key(args):
    if args.api_key:
        return args.api_key
    if os.environ.get("VASTRE_API_KEY"):
        return os.environ["VASTRE_API_KEY"]
    if KEY_FILE.exists():
        return KEY_FILE.read_text().strip()
    sys.exit("no API key: use --api-key, VASTRE_API_KEY, or `vastre set api-key <key>`")


def call(args, method, path, payload=None, params=None):
    url = f"{args.server.rstrip('/')}{path}"
    try:
        r = requests.request(
            method,
            url,
            json=payload,
            params=params,
            headers={"Authorization": f"Bearer {api_key(args)}"},
            timeout=60,
        )
    except requests.RequestException as e:
        sys.exit(f"cannot reach {url}: {e}")
    if r.status_code >= 400:
        try:
            sys.exit(f"error {r.status_code}: {r.json().get('detail', r.text)}")
        except ValueError:
            sys.exit(f"error {r.status_code}: {r.text[:300]}")
    return r.json()


def parse_query(terms):
    """Turn `gpu_name=RTX 4090 num_gpus>=2 dph_total<0.5` into the query dict."""
    query = {}
    for term in terms or []:
        for op_text, op in (
            (">=", "gte"),
            ("<=", "lte"),
            ("!=", "neq"),
            (">", "gt"),
            ("<", "lt"),
            ("=", "eq"),
        ):
            if op_text in term:
                field, _, raw = term.partition(op_text)
                field, raw = field.strip(), raw.strip()
                if raw.lower() in ("true", "false"):
                    value = raw.lower() == "true"
                else:
                    try:
                        value = float(raw) if "." in raw else int(raw)
                    except ValueError:
                        value = raw
                query.setdefault(field, {})[op] = value
                break
        else:
            sys.exit(f"cannot parse query term: {term!r}")
    return query


def money(x, places=4):
    return f"${float(x):.{places}f}"


# --------------------------------------------------------------- commands ---
def search_offers(args):
    q = parse_query(args.query)
    if args.order:
        field = args.order.rstrip("+-")
        q["order"] = [[field, "asc" if args.order.endswith("+") else "desc"]]
    q["limit"] = args.limit
    res = call(args, "POST", "/api/v0/bundles/", q)
    offers = res.get("offers", [])
    if args.raw:
        print(json.dumps(offers, indent=2))
        return
    if not offers:
        print("no offers matched")
        return
    print(
        f"{'ID':>7} {'GPU':<15} {'N':>2} {'VRAM':>7} {'DLPERF':>7} "
        f"{'$/HR':>9} {'PERF/$':>8} {'GEO':<14} {'VER':<4}"
    )
    for o in offers:
        print(
            f"{o['id']:>7} {o['gpu_name'][:15]:<15} {o['num_gpus']:>2} "
            f"{o['gpu_ram']:>6}M {o['dlperf']:>7.1f} {o['dph_total']:>9.4f} "
            f"{o['dlperf_per_dphtotal']:>8.1f} {(o['geolocation'] or '')[:14]:<14} "
            f"{'yes' if o['verified'] else 'no':<4}"
        )


def create_instance(args):
    payload = {
        "machine_id": args.machine_id,
        "num_gpus": args.num_gpus,
        "image": args.image,
        "disk_gb": args.disk,
        "ram_gb": args.ram,
        "onstart": args.onstart,
        "label": args.label,
        "ssh": not args.no_ssh,
        "jupyter": args.jupyter,
        "ports": args.port or [],
        "env": dict(kv.split("=", 1) for kv in (args.env or [])),
    }
    if args.template_id:
        payload["template_id"] = args.template_id
    res = call(args, "PUT", "/api/v0/instances/", payload)
    if args.raw:
        print(json.dumps(res, indent=2))
        return
    inst = res["instance"]
    print(f"created instance {res['new_contract']}")
    print(f"  image     {inst['image']}")
    print(f"  gpus      {inst['num_gpus']} (idx {inst['gpu_idxs']})")
    print(f"  rate      {money(inst['dph_total'])}/hr, locked for this contract")


def show_instances(args):
    res = call(args, "GET", "/api/v0/instances/")
    rows = res.get("instances", [])
    if args.raw:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        print("no instances")
        return
    print(
        f"{'ID':>5} {'STATUS':<9} {'GPU':<14} {'IMAGE':<26} "
        f"{'$/HR':>8} {'SPENT':>11} {'PORTS':<22}"
    )
    for i in rows:
        ports = ",".join(f"{k}->{v}" for k, v in (i.get("port_map") or {}).items())
        print(
            f"{i['id']:>5} {str(i['actual_status'] or 'pending'):<9} "
            f"{(i['gpu_name'] or '')[:14]:<14} {i['image'][:26]:<26} "
            f"{i['dph_total']:>8.4f} {i['cost_total']:>11.8f} {ports[:22]:<22}"
        )


def show_instance(args):
    res = call(args, "GET", f"/api/v0/instances/{args.id}/")
    inst = res["instances"]
    if args.raw:
        print(json.dumps(inst, indent=2))
        return
    for k in (
        "id", "actual_status", "intended_status", "status_msg", "gpu_name",
        "num_gpus", "gpu_idxs", "image", "disk_gb", "ssh_host", "ssh_port",
        "port_map", "dph_total", "cost_compute", "cost_storage", "cost_total",
    ):
        print(f"  {k:<16} {inst.get(k)}")


def ssh_url(args):
    inst = call(args, "GET", f"/api/v0/instances/{args.id}/")["instances"]
    if not inst.get("ssh_port"):
        sys.exit("instance has no mapped SSH port yet")
    print(f"ssh://root@{inst['ssh_host']}:{inst['ssh_port']}")


def manage(args, state):
    call(args, "PUT", f"/api/v0/instances/{args.id}/", {"state": state})
    print(f"instance {args.id} -> {state}")


def destroy_instance(args):
    res = call(args, "DELETE", f"/api/v0/instances/{args.id}/")
    print(f"destroyed instance {res['destroyed']}")


def show_charges(args):
    res = call(args, "GET", f"/api/v0/instances/{args.id}/charges/")
    rows = res["charges"]
    if args.raw:
        print(json.dumps(rows, indent=2))
        return
    from collections import defaultdict

    tot = defaultdict(float)
    for r in rows:
        tot[r["party"]] += r["amount"]
    print(f"  {len(rows)} ledger rows")
    for party, v in sorted(tot.items()):
        print(f"    {party:<9} {v:>+15.8f}")
    print(f"    {'SUM':<9} {sum(tot.values()):>+15.8f}")


def show_user(args):
    d = call(args, "GET", "/api/v0/users/current/")
    if args.raw:
        print(json.dumps(d, indent=2))
        return
    print(f"  email     {d['email']}")
    print(f"  credit    {money(d['credit'], 8)}")
    print(f"  earnings  {money(d['earnings'], 8)}")
    print(f"  host      {d['is_host']}")


def add_credit(args):
    d = call(args, "POST", "/api/v0/users/current/credit/", {"amount": args.amount})
    print(f"added {money(d['added'])}; credit now {money(d['credit'], 8)}")


def show_machines(args):
    res = call(args, "GET", "/api/v0/machines/")
    rows = res.get("machines", [])
    if args.raw:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        print("no machines")
        return
    print(f"{'ID':>4} {'GPU':<15} {'N':>2} {'DLPERF':>7} {'$/HR':>8} {'VER':<4} {'LIST':<5} {'ON':<4} HOSTNAME")
    for m in rows:
        print(
            f"{m['id']:>4} {m['gpu_name'][:15]:<15} {m['num_gpus']:>2} "
            f"{m['dlperf']:>7.1f} {m['dph_base']:>8.4f} "
            f"{'yes' if m['verified'] else 'no':<4} "
            f"{'yes' if m['listed'] else 'no':<5} "
            f"{'yes' if m['online'] else 'no':<4} {m['hostname'] or ''}"
        )
        for r in m.get("unmet_requirements") or []:
            print(f"       blocked: {r}")


def list_machine(args):
    payload = {
        "dph_base": args.price,
        "storage_cost": args.storage,
        "inet_up_cost": args.inet_up,
        "inet_down_cost": args.inet_down,
        "min_gpu": args.min_gpu,
    }
    res = call(args, "PUT", f"/api/v0/machines/{args.id}/asks/", payload)
    m = res["machine"]
    print(f"machine {m['id']} listed at {money(m['dph_base'])}/GPU-hr (min_gpu={m['min_gpu']})")


def unlist_machine(args):
    res = call(args, "DELETE", f"/api/v0/machines/{args.id}/asks/")
    print(f"machine {res['machine_id']} unlisted; {res['active_contracts']} GPUs still under contract")


def set_api_key(args):
    KEY_FILE.write_text(args.key.strip())
    KEY_FILE.chmod(0o600)
    print(f"saved to {KEY_FILE}")


def show_templates(args):
    res = call(args, "GET", "/api/v0/template/")
    for t in res["templates"]:
        print(f"  [{t['id']:>2}] {t['name']:<28} {t['image']}")


# ------------------------------------------------------------------ parser --
def build_parser():
    p = argparse.ArgumentParser(prog="vastre", description="vastre GPU marketplace client")
    p.add_argument("--server", default=DEFAULT_SERVER)
    p.add_argument("--api-key")
    p.add_argument("--raw", action="store_true", help="emit raw JSON")
    sub = p.add_subparsers(dest="cmd", required=True)

    def two_word(first, second, fn, help_text):
        a = sub.add_parser(f"{first}-{second}", help=help_text, aliases=[])
        a.set_defaults(func=fn)
        return a

    s = two_word("search", "offers", search_offers, "search the marketplace")
    s.add_argument("query", nargs="*", help="e.g. gpu_name=GB10 num_gpus>=1 dph_total<1.0")
    s.add_argument("--limit", type=int, default=64)
    s.add_argument("--order", default=None, help="field with +/- suffix, e.g. dph_total+")

    c = two_word("create", "instance", create_instance, "rent an offer")
    c.add_argument("machine_id", type=int)
    c.add_argument("--num-gpus", type=int, default=1)
    c.add_argument("--image", default=None)
    c.add_argument("--template-id", type=int, default=None)
    c.add_argument("--disk", type=float, default=10.0)
    c.add_argument("--ram", type=float, default=None, help="host RAM ceiling in GB")
    c.add_argument("--onstart", default=None)
    c.add_argument("--label", default=None)
    c.add_argument("--env", action="append", help="KEY=VALUE")
    c.add_argument("--port", action="append", help="e.g. 8080/tcp")
    c.add_argument("--no-ssh", action="store_true")
    c.add_argument("--jupyter", action="store_true")

    two_word("show", "instances", show_instances, "list your instances")
    si = two_word("show", "instance", show_instance, "show one instance")
    si.add_argument("id", type=int)
    sc = two_word("show", "charges", show_charges, "ledger for one instance")
    sc.add_argument("id", type=int)
    su = two_word("show", "user", show_user, "show your account")
    sm = two_word("show", "machines", show_machines, "list your machines (host)")
    two_word("show", "templates", show_templates, "list templates")

    d = two_word("destroy", "instance", destroy_instance, "destroy an instance")
    d.add_argument("id", type=int)
    st = two_word("stop", "instance", lambda a: manage(a, "stopped"), "stop an instance")
    st.add_argument("id", type=int)
    sr = two_word("start", "instance", lambda a: manage(a, "running"), "start an instance")
    sr.add_argument("id", type=int)
    su2 = two_word("ssh", "url", ssh_url, "print the ssh URL for an instance")
    su2.add_argument("id", type=int)

    ac = two_word("add", "credit", add_credit, "top up prepaid credit")
    ac.add_argument("amount", type=float)

    lm = two_word("list", "machine", list_machine, "list a machine on the market (host)")
    lm.add_argument("id", type=int)
    lm.add_argument("--price", type=float, required=True, help="USD per GPU-hour")
    lm.add_argument("--storage", type=float, default=0.10, help="USD per GB-month")
    lm.add_argument("--inet-up", type=float, default=0.0)
    lm.add_argument("--inet-down", type=float, default=0.0)
    lm.add_argument("--min-gpu", type=int, default=1)

    um = two_word("unlist", "machine", unlist_machine, "stop accepting new rentals")
    um.add_argument("id", type=int)

    sk = two_word("set", "api-key", set_api_key, "save your API key")
    sk.add_argument("key")
    return p


def main():
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
