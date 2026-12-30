#!/usr/bin/env python3
"""Check a saved Terraform plan for risky DNS record changes before it is applied.

The module validates the records it is given, but it cannot see what a plan does to the
records that are already in the state: a lost YAML file, a renamed key or a removed
module call deletes records, and the configuration is still valid. This script reads the
JSON form of a saved plan and fails when the plan deletes or replaces records, turns off
the Cloudflare proxy, or leaves a required record set (such as the MX records of the
zone) empty, unless the change is allowed explicitly. With --unmanaged, it also fails
on records of the zone that the module reports and that the state does not hold.

    terraform plan -out=tfplan
    terraform show -json tfplan > tfplan.json
    python3 plan-guard.py tfplan.json --zone example.com --require @:MX --require @:A

Only DNS record resources (cloudflare_dns_record, cloudflare_record) are checked; the
other resources of the plan are ignored. Exit status: 0 when the plan passes, 1 when it
does not, 2 when the plan cannot be read, has errored, uses an unsupported format or is
incomplete (unless --allow-incomplete is given). Python 3.8 or later, standard library only.
"""

import argparse
import ipaddress
import json
import re
import sys

RECORD_TYPES = ("cloudflare_dns_record", "cloudflare_record")
# The actions of a change in a plan (terraform show -json)
ACTIONS = {
    ("no-op",), ("create",), ("read",), ("update",), ("delete",), ("forget",),
    ("delete", "create"), ("create", "delete"), ("forget", "create"), ("create", "forget"),
}


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Check a saved Terraform plan (terraform show -json) for risky DNS record changes.",
    )
    parser.add_argument("plan", help="JSON plan from terraform show -json, or - for standard input")
    parser.add_argument("--allow-incomplete", action="store_true",
                        help="check incomplete plans (including plans made with -target); rejected by default")
    parser.add_argument("--max-deletes", type=int, default=0, metavar="N",
                        help="records the plan may delete (default 0; replacements are counted separately)")
    parser.add_argument("--max-replacements", type=int, default=0, metavar="N",
                        help="records the plan may replace, deleting and creating them again (default 0)")
    parser.add_argument("--allow-proxy-disable", action="store_true",
                        help="allow records that are proxied now to become unproxied, which publishes their origin address")
    parser.add_argument("--strict-proxy", action="store_true",
                        help="fail on every unproxied A, AAAA or CNAME record that is new or gets a new name, type or value (and HTTPS or SVCB record "
                             "with address hints) of a plan that has proxied records, whatever its value; "
                             "--allow or --allow-proxy-disable allows them")
    parser.add_argument("--allow", action="append", default=[], metavar="ADDRESS",
                        help="resource address whose changes are not checked, * matches any characters "
                             "(e.g. 'module.dns.*[\"www A *\"]'); repeat for more")
    parser.add_argument("--allow-exact", action="append", default=[], metavar="ADDRESS",
                        help="exempt a literal address, including any DNS wildcard * in its key; repeat for more")
    parser.add_argument("--require", action="append", default=[], metavar="NAME:TYPE[:MIN]",
                        help="record set that must have at least MIN records (default 1) after the apply, "
                             "e.g. @:MX or www:CNAME; NAME as in the records input; needs --zone; repeat for more")
    parser.add_argument("--zone", metavar="NAME", help="zone name, to qualify the names of --require and of the records")
    parser.add_argument("--zone-id", metavar="ID",
                        help="only count records of this zone for --require; needed when the plan has records of several zones")
    parser.add_argument("--module", metavar="ADDRESS",
                        help="only check records of this module call and the modules in it (e.g. module.dns)")
    parser.add_argument("--unmanaged", action="append", default=[], metavar="OUTPUT",
                        help="root module output with records of the zone (unmanaged_records, presumed_previous_records "
                             "and matched_records of the module, passed through); fail on those whose IDs are not in the state and not imported "
                             "by the plan; repeat for more")
    args = parser.parse_args(argv)
    if args.require and not args.zone:
        parser.error("--require needs --zone")
    return args


def load_plan(path):
    try:
        if path == "-":
            return json.load(sys.stdin)
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        fail(f"cannot read the plan {path}: {e}")


def fail(message):
    """Stops with exit code 2: the input or the arguments are wrong (1 means the plan fails)."""
    print(f"plan-guard: {message}", file=sys.stderr)
    raise SystemExit(2)


def fqdn(name, zone):
    """The fully qualified name in lower case, without a trailing dot."""
    name = (name or "").rstrip(".").lower()
    zone = (zone or "").rstrip(".").lower()
    if not zone:
        return name
    if name in ("@", ""):
        return zone
    if name == zone or name.endswith("." + zone):
        return name
    return f"{name}.{zone}"


def in_module(address, module):
    """Whether the resource is in the module call or in a module in it; a call with count
    or for_each has an instance key (module.dns[0], module.dns["prod"]), which matches
    unless the instance is given (module.dns["prod"] matches only that instance)."""
    return module is None or address.startswith(module + ".") or (not module.endswith("]") and address.startswith(module + "["))


def allowed(address, patterns):
    """Whether an address matches one of the patterns, where * stands for any characters
    (brackets and quotes match themselves, as they are in every resource address)."""
    return any(re.fullmatch(".*".join(re.escape(part) for part in p.split("*")), address) for p in patterns)


def same_name(a, b, zone):
    """Whether two record names may be the same name: fully qualified with --zone; without
    it, a name as written (www) also matches the fully qualified one (www.example.com),
    and the apex (@) matches every name, as the zone name is not known."""
    a, b = fqdn(a, zone), fqdn(b, zone)
    if not zone and (a in ("@", "") or b in ("@", "")):
        return True
    return a == b or (not zone and (a.startswith(b + ".") or b.startswith(a + ".")))


def moved(before, after, after_unknown, zone):
    """Whether a record that existed is on another name or zone after the apply (or may be)."""
    return bool(after_unknown.get("name") or after_unknown.get("zone_id")
                or before.get("zone_id") != after.get("zone_id")
                or fqdn(before.get("name"), zone) != fqdn(after.get("name"), zone))


def hidden_value(record):
    """The value of an A, AAAA or CNAME record in a normal form (addresses canonical,
    names in lower case without the trailing dot), or None for other records."""
    rtype, content = str(record.get("type", "")).upper(), record.get("content")
    if rtype not in ("A", "AAAA", "CNAME") or not isinstance(content, str):
        return None
    if rtype == "CNAME":
        return "CNAME " + content.rstrip(".").lower()
    try:
        address = ipaddress.ip_address(content)
        # An IPv4-mapped IPv6 address (::ffff:192.0.2.1) publishes the IPv4 address in it
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return "IP " + address.compressed
    except ValueError:
        return "IP " + content.lower()


# One word of the text of service parameters: a key with an optional value, in quotes or
# not (the priority and the target in content are words without a value)
SVC_PARAM = re.compile(r'\s*([^\s="]+)(?:=("(?:[^"\\]|\\.)*"|[^\s"]*))?')
LOOSE_HINT = re.compile(r'(?:ipv4hint|ipv6hint)="?([^"\s]*)', re.IGNORECASE)


def legacy_value(record, unknown=None):
    """A cloudflare_record of provider 4.x written with value (deprecated) has its value
    there and content empty: the record as if written with content, and its unknown
    values the same way."""
    unknown = unknown or {}
    if "value" not in record and "value" not in unknown or (isinstance(record.get("content"), str) and record["content"]):
        return record, unknown
    if unknown.get("content") and not unknown.get("value") and not isinstance(record.get("value"), str):
        return record, unknown
    return {**record, "content": record.get("value")}, {**unknown, "content": bool(unknown.get("value"))}


def data_items(data):
    """The data of a record as a list: an object in provider 5.x, a list of one in 4.x."""
    return data if isinstance(data, list) else [data]


def data_values(record):
    """The texts of service parameters in data.value of a record."""
    return [d.get("value") for d in data_items(record.get("data")) if isinstance(d, dict) and isinstance(d.get("value"), str)]


def svcb_type(record, unknown):
    """Whether a record is (or, with its type known only after apply, may be) HTTPS or SVCB."""
    return bool(unknown.get("type")) or str(record.get("type", "")).upper() in ("HTTPS", "SVCB")


def hints(record, unknown=None):
    """The addresses in the ipv4hint and ipv6hint parameters of an HTTPS or SVCB record,
    in the form of hidden_value (they are in data.value, and in content in provider 5.x).
    Only whole parameters count, not the text of another one (alpn="ipv4hint=...")."""
    if not svcb_type(record, unknown or {}):
        return set()
    addresses = set()
    for text in data_values(record) + [record.get("content")]:
        pos = 0
        while isinstance(text, str):
            m = SVC_PARAM.match(text, pos)
            if not m or m.end() == pos:
                # Text that does not parse (a quote that is not closed): any hint in the rest
                # counts, as Cloudflare may read it otherwise
                for value in LOOSE_HINT.findall(text[pos:]):
                    addresses.update(hidden_value({"type": "A", "content": a.strip()}) for a in value.split(",") if a.strip())
                break
            pos = m.end()
            if m.group(1).lower() in ("ipv4hint", "ipv6hint") and m.group(2):
                value = re.sub(r"\\(.)", r"\1", m.group(2).strip('"'))
                addresses.update(hidden_value({"type": "A", "content": a.strip()}) for a in value.split(",") if a.strip())
    return addresses


def hints_unknown(record, unknown):
    """Whether the service parameters of an HTTPS or SVCB record are known only after apply:
    data.value is, or content is and the record has no data (provider 5.x computes content
    from data, so a known data is enough to check, also one without a value)."""
    return svcb_type(record, unknown) and (
        any(d is True or (isinstance(d, dict) and d.get("value")) for d in data_items(unknown.get("data")))
        or (bool(unknown.get("content")) and not any(isinstance(d, dict) for d in data_items(record.get("data")))))


def value_kinds(record, unknown):
    """The kinds of value an A, AAAA or CNAME record can have: both when its type is
    known only after apply."""
    if unknown.get("type"):
        return ["IP ", "CNAME "]
    rtype = str(record.get("type", "")).upper()
    return ["CNAME "] if rtype == "CNAME" else ["IP "] if rtype in ("A", "AAAA") else []


def published(before, after, after_unknown, zone):
    """Whether the record published the same unproxied value on the same name before the
    plan, so the apply publishes nothing new (another type, content, name or zone does)."""
    return bool(before) and before.get("proxied") is False and not moved(before, after, after_unknown, zone) \
        and not after_unknown.get("type") and not after_unknown.get("content") \
        and str(before.get("type", "")).upper() == str(after.get("type", "")).upper() \
        and before.get("content") == after.get("content")


def import_id(change):
    """The Cloudflare DNS record ID from an import by ID or by identity."""
    importing = change.get("importing") or {}
    if importing.get("id"):
        return str(importing["id"]).split("/")[-1]
    if importing:
        return ((importing.get("identity") or {}).get("id") or (change.get("after") or {}).get("id")
                or (change.get("before") or {}).get("id"))
    return None


def managed_ids(plan):
    """IDs of the DNS records that the state holds after the apply: the records of the
    prior state (also the ones the plan deletes, which are gone after it) and the ones
    the plan imports, without the ones a removed block forgets (they stay in the zone)."""
    ids = set()
    modules = [(plan.get("prior_state") or {}).get("values", {}).get("root_module") or {}]
    while modules:
        module = modules.pop()
        modules += module.get("child_modules") or []
        for r in module.get("resources") or []:
            if r.get("mode") == "managed" and r.get("type") in RECORD_TYPES and (r.get("values") or {}).get("id"):
                ids.add(r["values"]["id"])
    # Collected apart, so the order of the changes does not matter: a record forgotten at
    # one address and imported at another stays in the state
    forgotten, imported = set(), set()
    for rc in plan.get("resource_changes", []):
        if rc.get("mode") != "managed" or rc.get("type") not in RECORD_TYPES:
            continue
        change = rc.get("change", {})
        if "forget" in change.get("actions", []):
            forgotten.add((change.get("before") or {}).get("id"))
        record_id = import_id(change)
        if record_id:
            imported.add(record_id)
    return (ids - forgotten) | imported


def unmanaged(plan, outputs):
    """Problems for the records in root module outputs (lists of records with id, name and
    type) whose IDs the state does not hold after the apply."""
    planned = plan.get("planned_values", {}).get("outputs") or {}
    managed = managed_ids(plan)
    problems, unknown, listed = [], [], {}
    for name in outputs:
        if name not in planned:
            fail(f"--unmanaged {name}: the plan has no root module output {name}; pass the output of the module "
                 f"through, e.g. output \"{name}\" {{ value = module.dns.{name} }}")
        if "value" not in planned[name]:
            unknown.append(name)
            continue
        records = planned[name]["value"]
        if not isinstance(records, list) or not all(isinstance(r, dict) and r.get("id") for r in records):
            fail(f"--unmanaged {name}: the output is not a list of records with an id")
        for r in records:
            if r["id"] not in managed:
                listed[r["id"]] = f"  {r.get('type')} {r.get('name')} ({r['id']})"
    if unknown:
        problems.append(f"These outputs are known only after apply, so the records of the zone cannot be checked: {', '.join(unknown)}")
    if listed:
        problems.append(f"The zone has {len(listed)} records that the state does not hold and the plan does not import "
                        "(add them to the configuration and import them, or delete them):")
        problems += sorted(listed.values())
    return problems


def check(plan, args):
    """Returns the list of problems of the plan (empty: the plan passes)."""
    deletes, replacements, proxy_off, unknown_proxy, unknown_value = [], [], [], [], []
    # Record sets after the apply: (fqdn, type) -> number of records
    after_sets = {}
    # Zones of the records of the plan, to catch a --require over several zones
    zones = set()
    # Proxied records that leave their name (deleted, moved by an update, or no longer
    # proxied), and records that arrive on a name (created, or moved there): a new key (a
    # changed value without a key) deletes the record and creates another one, which must
    # stay proxied too
    deleted_proxied, created = [], []
    # Proxied A, AAAA and CNAME records that exist and stay through the apply: while a name
    # has one, Cloudflare answers with its own addresses for the name, also for the
    # unproxied records on it. A created or replaced record does not count: Terraform may
    # delete the old record first, and the name is unhidden until the new one exists
    remaining_proxied = []
    # The values that proxied records hide (the addresses and names of origins), before
    # or after the apply: an unproxied record with one of them publishes the origin
    # under any name, also in another zone
    hidden = {}
    # The kinds of values ("IP ", "CNAME ") that proxied records hide but that are known
    # only after apply, with whether one of them is in the module
    hidden_unknown = {}
    # HTTPS and SVCB records that get new addresses in ipv4hint or ipv6hint (or hints known
    # only after apply): a hidden address there publishes the origin as an unproxied A does
    hinted, hint_leaks = [], []
    # A and AAAA records with a known name, before and after the apply: one proxied A or
    # AAAA hides every A and AAAA of its name (Cloudflare treats them all as proxied), so
    # the addresses of the unproxied ones on that name are hidden too
    addresses = []

    # --zone qualifies the names of one zone: of --zone-id, or of a plan with one zone.
    # Names of other zones are compared without it (a name as written also matches the
    # fully qualified one, the apex every name), which may flag more but misses nothing
    record_changes = [rc for rc in plan.get("resource_changes", [])
                      if rc.get("mode") == "managed" and rc.get("type") in RECORD_TYPES]
    # A removed object imported at a new address is described twice. Only the importing
    # change has its final name, type and proxy status. Keep the old module in scope as
    # for previous_address, regardless of the order of the changes.
    imported_ids = set()
    forgotten_here = set()
    plan_zones = set()
    for rc in record_changes:
        change = rc.get("change", {})
        incoming = import_id(change)
        if incoming:
            imported_ids.add(incoming)
        old_id = (change.get("before") or {}).get("id")
        if old_id and "forget" in change.get("actions", []) and (in_module(rc.get("address", ""), args.module)
                                                               or in_module(rc.get("previous_address") or "", args.module)):
            forgotten_here.add(old_id)
        for side in (change.get("before") or {}, change.get("after") or {}):
            plan_zones.add(side.get("zone_id"))
        if (change.get("after_unknown") or {}).get("zone_id"):
            plan_zones.add("unknown")
    plan_zones.discard(None)

    def zone_of(record):
        if args.zone_id is not None:
            return args.zone if record.get("zone_id") == args.zone_id else None
        return args.zone if len(plan_zones) <= 1 else None

    exact = set(args.allow_exact)
    for rc in record_changes:
        address = rc.get("address", "")
        exempt = address in exact or allowed(address, args.allow)
        change = rc.get("change", {})
        actions = change.get("actions", [])
        before, _ = legacy_value(change.get("before") or {})
        after, after_unknown = legacy_value(change.get("after") or {}, change.get("after_unknown") or {})
        # A forgotten record (a removed block with destroy = false) stays in Cloudflare as it
        # is and only leaves the state, so for the checks it does not change
        if actions == ["forget"]:
            if before.get("id") in imported_ids:
                continue
            actions, after, after_unknown = ["no-op"], before, {}
        # destroy = false on a replaced record (["forget", "create"]): the old record stays
        # in Cloudflare as it is (kept), and the new one is a record created next to it
        kept = None
        if actions in (["forget", "create"], ["create", "forget"]):
            kept = None if before.get("id") in imported_ids else before
            before, actions = {}, ["create"]

        # Records outside --module are checked only as neighbours on the names of the
        # records of the module (and the other way round): the proxy hides a whole name,
        # whichever module call manages its records
        # A record moved out of the module (a moved block) still belongs to it
        own = (in_module(address, args.module) or in_module(rc.get("previous_address") or "", args.module)
               or import_id(change) in forgotten_here)
        # A replacement that deletes first (["delete", "create"]; create_before_destroy gives
        # ["create", "delete"]) leaves the name unhidden until the new record exists
        if before.get("proxied") is True and (actions in (["delete"], ["delete", "create"]) or (after and (
                moved(before, after, after_unknown, zone_of(before)) or after_unknown.get("proxied") or after.get("proxied") is not True))):
            deleted_proxied.append((before, own))
        # A proxy status known only after apply may turn out proxied: the value counts as
        # hidden, so a new unproxied record with it (or any, with --strict-proxy) fails
        maybe_proxied = after.get("proxied") is True or bool(after_unknown.get("proxied"))
        for side, proxied in ((before, before.get("proxied") is True), (after, maybe_proxied),
                              (kept or {}, (kept or {}).get("proxied") is True)):
            if proxied and hidden_value(side):
                hidden[hidden_value(side)] = hidden.get(hidden_value(side), False) or own
        for when, side, proxied, unknown in (("before", before, before.get("proxied") is True, {}),
                                             ("after", after, maybe_proxied, after_unknown),
                                             ("before", kept or {}, (kept or {}).get("proxied") is True, {}),
                                             ("after", kept or {}, (kept or {}).get("proxied") is True, {})):
            if str(side.get("type", "")).upper() in ("A", "AAAA") and side.get("name") and hidden_value(side) \
                    and not any(unknown.get(k) for k in ("name", "zone_id", "type")):
                addresses.append((when, side, proxied, own))
        if maybe_proxied and after_unknown.get("content"):
            for kind in value_kinds(after, after_unknown):
                hidden_unknown[kind] = hidden_unknown.get(kind, False) or own
        elif maybe_proxied and after_unknown.get("type"):
            # The type is known only after apply: the value hides an address or a name
            for value in {hidden_value({**after, "type": t}) for t in ("A", "CNAME")} - {None}:
                hidden[value] = hidden.get(value, False) or own
        if actions in (["no-op"], ["update"]) and before.get("proxied") is True and after.get("proxied") is True \
                and not after_unknown.get("proxied") and not moved(before, after, after_unknown, zone_of(before)) \
                and str(after.get("type", "")).upper() in ("A", "AAAA", "CNAME"):
            remaining_proxied.append(after)
        if kept and kept.get("proxied") is True and str(kept.get("type", "")).upper() in ("A", "AAAA", "CNAME"):
            remaining_proxied.append(kept)
        # An unproxied kept record stays as it is: a neighbour like a record without changes
        if kept and kept.get("proxied") is not True and str(kept.get("type", "")).upper() in ("A", "AAAA", "CNAME") \
                and not exempt:
            created.append((address, kept, {}, False, own))
        # An unproxied record that changes (deleted, moved, replaced, a new value, or the
        # proxy turned on) keeps its old value until Terraform gets to it, which may be
        # after the proxied records of the name are gone: that value is a neighbour too
        if before.get("proxied") is False and str(before.get("type", "")).upper() in ("A", "AAAA", "CNAME") \
                and actions not in (["no-op"], ["read"]) \
                and not (after and after.get("proxied") is False and not after_unknown.get("proxied")
                         and published(before, after, after_unknown, zone_of(after))) \
                and not exempt:
            created.append((address, before, {}, False, own))
        if actions not in (["no-op"], ["read"], ["delete"]) and after and not exempt:
            new_hints = hints(after, after_unknown) - hints(kept or before)
            if new_hints or hints_unknown(after, after_unknown):
                hinted.append((address, new_hints, hints_unknown(after, after_unknown), own))
        if not own:
            if actions != ["delete"] and after and not exempt:
                created.append((address, after, after_unknown, not published(before, after, after_unknown, zone_of(after)), False))
            continue

        # A record counts for its set only if its name and type are known at plan: a name
        # computed at apply could end up anywhere (and a missing name is not the apex)
        for rec, unk in ([(after, after_unknown)] if actions != ["delete"] and after else []) + ([(kept, {})] if kept else []):
            if not unk.get("name") and not unk.get("type") and rec.get("name") and rec.get("type") \
                    and (args.zone_id is None or (rec.get("zone_id") == args.zone_id and not unk.get("zone_id"))):
                key = (fqdn(rec.get("name"), args.zone), str(rec.get("type")).upper())
                after_sets[key] = after_sets.get(key, 0) + 1
        zones.update(v.get("zone_id") for v in (before, after, kept or {}) if v.get("zone_id"))
        if after_unknown.get("zone_id"):
            zones.add("unknown")

        # deleted_proxied and remaining_proxied are collected above, before the exceptions:
        # allowing a delete (or turning off the proxy of one record) does not allow the
        # other records of the name to be published
        if exempt:
            continue
        if actions != ["delete"] and after:
            created.append((address, after, after_unknown, not published(before, after, after_unknown, zone_of(after)), True))
        if actions == ["delete"]:
            deletes.append(address)
        elif "delete" in actions and "create" in actions:
            replacements.append(address)
        # Also a replacement: the record that is created again must stay proxied
        if before.get("proxied") is True and actions != ["delete"]:
            if after_unknown.get("proxied"):
                unknown_proxy.append(address)
            elif after.get("proxied") is not True:
                proxy_off.append(address)
        # A record that can be proxied and whose proxy status is known only after apply
        # (a new one too) either hides its value or publishes it
        elif after_unknown.get("proxied") and actions != ["delete"] \
                and (after_unknown.get("type") or str(after.get("type", "")).upper() in ("A", "AAAA", "CNAME")):
            unknown_proxy.append(address)

    # Any type that can point at the origin counts: a proxied CNAME replaced by an
    # unproxied A on the same name publishes the address just the same. A record that
    # stays as it was publishes its address only if the name keeps no proxied record
    # (exactly the same name: a name in another form does not count)
    def still_proxied(before):
        return any(r.get("zone_id") == before.get("zone_id") and fqdn(r.get("name"), zone_of(before)) == fqdn(before.get("name"), zone_of(before))
                   for r in remaining_proxied)

    def name_of(record):
        return record.get("zone_id"), fqdn(record.get("name"), zone_of(record))

    # The addresses hidden only because a proxied A or AAAA shares their name, with those
    # names: a record on such a name publishes nothing while the name stays proxied
    direct, by_name = set(hidden), {}
    for when in ("before", "after"):
        proxied_names = {}
        for side, record, proxied, own in addresses:
            if side == when and proxied:
                proxied_names[name_of(record)] = proxied_names.get(name_of(record), False) or own
        for side, record, proxied, own in addresses:
            if side == when and not proxied and name_of(record) in proxied_names:
                value = hidden_value(record)
                hidden[value] = hidden.get(value, False) or own or proxied_names[name_of(record)]
                if value not in direct:
                    by_name.setdefault(value, set()).add(name_of(record))

    for address, after, after_unknown, new, own in created:
        if after.get("proxied") is True or address in proxy_off or address in unknown_proxy:
            continue
        if not after_unknown.get("type") and str(after.get("type", "")).upper() not in ("A", "AAAA", "CNAME"):
            continue
        # A new unproxied record with the value of a proxied one (a rename that drops the
        # proxy, an origin name next to the proxied one). When the type or a value is known
        # only after apply, a match cannot be ruled out: the record fails as well
        if new:
            kinds = value_kinds(after, after_unknown)
            values = [] if after_unknown.get("content") else [
                hidden_value({**after, "type": "CNAME" if kind == "CNAME " else "A"}) for kind in kinds]
            # An address hidden only by its name stays hidden on a name that keeps a proxied record
            if any(v in hidden and (own or hidden[v]) and not (name_of(after) in by_name.get(v, ()) and still_proxied(after))
                   for v in values):
                (unknown_proxy if after_unknown.get("proxied") else proxy_off).append(address)
                continue
            if any(kind in hidden_unknown and (own or hidden_unknown[kind]) for kind in kinds) \
                    or (after_unknown.get("content") and any(v.startswith(tuple(kinds)) and (own or o) for v, o in hidden.items())):
                unknown_value.append(address)
                continue
        for before, before_own in deleted_proxied:
            if (own or before_own) and (after_unknown.get("zone_id") or before.get("zone_id") == after.get("zone_id")) \
                    and (after_unknown.get("name") or same_name(before.get("name"), after.get("name"), zone_of(before))) \
                    and (new or not still_proxied(before)):
                (unknown_proxy if after_unknown.get("proxied") else proxy_off).append(address)
                break

    for address, new_hints, unknown, own in hinted:
        if address in proxy_off or address in unknown_proxy or address in unknown_value:
            continue
        if any(v in hidden and (own or hidden[v]) for v in new_hints):
            hint_leaks.append(address)
        elif ("IP " in hidden_unknown and (own or hidden_unknown["IP "])) \
                or (unknown and any(v.startswith("IP ") and (own or o) for v, o in hidden.items())):
            unknown_value.append(address)

    # --strict-proxy does not compare values: any new unproxied value next to proxied
    # records needs a review, which also covers values that the checks above cannot see
    # (records of other states, values known only after apply that turn out the same)
    strict = []
    if args.strict_proxy and (hidden or hidden_unknown):
        listed = set(proxy_off + unknown_proxy + unknown_value + hint_leaks)
        for address, after, after_unknown, new, own in created:
            if own and new and address not in listed and after.get("proxied") is not True \
                    and (after_unknown.get("type") or str(after.get("type", "")).upper() in ("A", "AAAA", "CNAME")):
                strict.append(address)
                listed.add(address)
        strict += [address for address, _, _, own in hinted if own and address not in listed]

    problems = []
    if len(deletes) > args.max_deletes:
        problems.append(f"The plan deletes {len(deletes)} records (allowed: {args.max_deletes}):")
        problems += [f"  {a}" for a in deletes]
    if len(replacements) > args.max_replacements:
        problems.append(f"The plan replaces {len(replacements)} records, deleting them before they are created "
                        f"again (allowed: {args.max_replacements}); give records whose value changes a key:")
        problems += [f"  {a}" for a in replacements]
    if proxy_off and not args.allow_proxy_disable:
        problems.append("The plan turns off the proxy of records, which publishes their origin address "
                        "(--allow-proxy-disable allows it):")
        problems += [f"  {a}" for a in proxy_off]
    if hint_leaks and not args.allow_proxy_disable:
        problems.append("These HTTPS or SVCB records publish the origin address of a proxied record in "
                        "ipv4hint or ipv6hint (--allow-proxy-disable or --allow allows it):")
        problems += [f"  {a}" for a in hint_leaks]
    if unknown_proxy and not args.allow_proxy_disable:
        problems.append("The proxy status of these records is not known until apply:")
        problems += [f"  {a}" for a in unknown_proxy]
    if strict and not args.allow_proxy_disable:
        problems.append("--strict-proxy: the plan has proxied records, and these unproxied records are new or "
                        "change their value; review them (--allow or --allow-proxy-disable allows them):")
        problems += [f"  {a}" for a in strict]
    if unknown_value and not args.allow_proxy_disable:
        problems.append("These unproxied records may get the hidden origin of a proxied record, as a value or "
                        "a type is known only after apply (--allow-proxy-disable or --allow allows it):")
        problems += [f"  {a}" for a in unknown_value]

    if args.require and args.zone_id is None and len(zones) > 1:
        problems.append("The plan has records of several zones, so --require cannot tell them apart: give --zone-id")
    # Zones known only after apply cannot be told from each other (several new zones are
    # all "unknown"), so the records may belong to any of them
    elif args.require and args.zone_id is None and "unknown" in zones:
        problems.append("The zone of some records is known only after apply, so --require cannot tell which "
                        "zone they are in: apply the zone first, or run without --require")
    for spec in args.require:
        parts = spec.split(":")
        if len(parts) not in (2, 3) or not parts[0] or not parts[1]:
            fail(f"--require {spec!r} is not NAME:TYPE[:MIN]")
        try:
            minimum = int(parts[2]) if len(parts) == 3 else 1
        except ValueError:
            fail(f"--require {spec!r}: MIN is not a number")
        key = (fqdn(parts[0], args.zone), parts[1].upper())
        count = after_sets.get(key, 0)
        if count < minimum:
            problems.append(f"{key[1]} records of {key[0]}: {count} after the apply, at least {minimum} required")
    if args.unmanaged:
        problems += unmanaged(plan, args.unmanaged)
    return problems


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    plan = load_plan(args.plan)
    # planned_values is in every plan, also one without changes (which has no
    # resource_changes); the state (terraform show -json without a plan file) has values
    if not isinstance(plan, dict) or "format_version" not in plan or "planned_values" not in plan:
        print(f"plan-guard: {args.plan} is not a plan in the JSON format of terraform show -json", file=sys.stderr)
        return 2
    if plan.get("errored") is True:
        print(f"plan-guard: {args.plan}: the plan errored, so it cannot be checked", file=sys.stderr)
        return 2
    version = plan["format_version"]
    if not isinstance(version, str) or re.fullmatch(r"[0-9]+\.[0-9]+", version) is None or version.split(".")[0] != "1":
        print(f"plan-guard: {args.plan}: unsupported format_version {version!r}, expected 1.N", file=sys.stderr)
        return 2
    if plan.get("complete") is False and not args.allow_incomplete:
        print(f"plan-guard: {args.plan}: the plan is incomplete (including plans made with -target); "
              "use --allow-incomplete to check it anyway", file=sys.stderr)
        return 2
    changes = plan.get("resource_changes", [])
    if not isinstance(changes, list) or not all(isinstance(rc, dict) for rc in changes):
        print(f"plan-guard: {args.plan}: resource_changes is not a list of changes", file=sys.stderr)
        return 2
    # The changes of records must have the shape of a plan: a wrong one (actions as a
    # string) would not fail below, but skip the change
    for rc in changes:
        if rc.get("type") not in RECORD_TYPES:
            continue
        change = rc.get("change")
        actions = change.get("actions") if isinstance(change, dict) else None
        if rc.get("mode") not in ("managed", "data") or not isinstance(rc.get("address"), str) or not rc["address"] \
                or not isinstance(actions, list) or not all(isinstance(a, str) for a in actions) or tuple(actions) not in ACTIONS \
                or not all(isinstance(change.get(side), (dict, type(None))) for side in ("before", "after", "after_unknown")):
            print(f"plan-guard: {args.plan}: the change of {rc.get('address')!r} does not have the shape of a plan", file=sys.stderr)
            return 2
    # Any other unexpected shape (a name that is not text, a change that is not an
    # object) is a broken input too, not a failing plan
    try:
        problems = check(plan, args)
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        print(f"plan-guard: {args.plan} has an unexpected structure: {e!r}", file=sys.stderr)
        return 2
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    print("plan-guard: the plan passes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
