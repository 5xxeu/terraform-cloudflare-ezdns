# Checking Plans Before Apply

Part of the documentation of [ezdns](../README.md).

The module validates the records it is given, but it cannot see what a plan does to the records already in the state: a deleted or renamed YAML file, a changed name form or a removed module call deletes records, and the configuration is still valid. `tools/plan-guard.py` (Python 3.8 or later, no packages) reads a saved plan and fails when the plan deletes or replaces records, turns off the proxy of a record (which publishes its origin address), or leaves a required record set empty:

```sh
terraform plan -out=tfplan &&
  terraform show -json tfplan > tfplan.json &&
  python3 tools/plan-guard.py tfplan.json --zone example.com --require @:MX --require @:A &&
  terraform apply tfplan
```

The commands are chained with `&&`, so a failed step stops the rest: as separate lines in a shell without `set -e`, `terraform apply` would run after a failed check. A saved plan and its JSON hold the values of the records in plain text, including the origin addresses of proxied records: keep `tfplan` and `tfplan.json` out of git (`.gitignore`) and out of shared storage.

> **A best-effort check.** The script reads the plan, not the zone, the order in which Terraform applies the changes, or values known only after apply. It catches the usual ways to delete records or to publish the origin address of a proxied record, and when it cannot rule out an exposure at plan it fails rather than passes, but it does not prove that no plan can expose an origin. Keep reviewing plans, limit who can change proxied records, and protect origins also outside DNS (firewall rules that accept only Cloudflare addresses, Cloudflare Tunnel).

A plan after the YAML file with the MX records was deleted, the address of `app` changed without a `key`, and `proxied` removed from `www`:

```console
$ python3 tools/plan-guard.py tfplan.json --zone example.com --require @:MX
The plan deletes 3 records (allowed: 0):
  module.dns.module.v5.cloudflare_dns_record.record["@ MX mx1.mail.example.net"]
  module.dns.module.v5.cloudflare_dns_record.record["@ MX mx2.mail.example.net"]
  module.dns.module.v5.cloudflare_dns_record.record["app A 192.0.2.10"]
The plan turns off the proxy of records, which publishes their origin address (--allow-proxy-disable allows it):
  module.dns.module.v5.cloudflare_dns_record.record["www CNAME"]
MX records of example.com: 0 after the apply, at least 1 required
$ echo $?
1
```

A plan without such changes prints `plan-guard: the plan passes` and exits with 0. In CI, run it between `plan` and `apply`:

```yaml
# GitHub Actions
- run: terraform plan -out=tfplan
- run: terraform show -json tfplan > tfplan.json
- run: python3 .terraform/modules/dns/tools/plan-guard.py tfplan.json --zone example.com --require @:MX
- run: terraform apply tfplan
```

With the module from the Terraform Registry or Git, `terraform init` puts the script into `.terraform/modules/<module name>/tools/`; with a [local copy](sources.md#local-copy), it is in `modules/ezdns/tools/` (full archive).

- `--allow-incomplete` checks a plan with `complete = false`, including every plan made with `-target`. By default, these plans are rejected because they may leave changes out. The usual checks still apply with this flag.
- `--max-deletes N` and `--max-replacements N` allow up to N deletions or replacements (default 0). A changed value without a `key` is a deletion and a creation, so it counts as a deletion.
- `--allow ADDRESS` leaves out the changes of resources whose address matches (`*` matches any characters, e.g. `--allow 'module.dns.*["www A *"]'`), for a change that was reviewed.
- `--allow-exact ADDRESS` matches one literal address. Use this for a DNS wildcard. For example, `--allow-exact 'module.dns.module.v5.cloudflare_dns_record.record["* A web"]'` exempts just that address. With `--allow` the same string also matches `app A web`. Both options can be repeated.
- `--allow-proxy-disable` allows turning off the proxy. Without it, the plan also fails when a proxied record is replaced, deleted, moved or loses its proxy (also one allowed by `--allow`) and an unproxied `A`, `AAAA` or `CNAME` record on its name publishes something new: it is created, moved there, or gets another type or content (a changed value without a `key`, another record type, a renamed record). An unproxied record that stays as it was (or changes in the same plan: deleted, moved, a new value, or the proxy turned on, as the order of the changes is not known) counts too when the name keeps no proxied `A`, `AAAA` or `CNAME` record that exists through the apply: while one is proxied, Cloudflare answers for the whole name (a new proxied record does not count, and neither does one that is replaced: Terraform deletes the old one first, unless the resource has `create_before_destroy`). A new unproxied `A`, `AAAA` or `CNAME` record with the value of a proxied record (an address, also written in another form, such as `::ffff:192.0.2.1` for `192.0.2.1`, or a name), on any name and in any zone, counts as well: it publishes the origin that the proxy hides, for example when a rename drops the proxy. A proxied `A` or `AAAA` hides every `A` and `AAAA` of its name, as Cloudflare treats them all as proxied, so the address of an unproxied `A` or `AAAA` on such a name counts as hidden too (a new unproxied record on a name that keeps a proxied one publishes nothing). So does an address of a proxied record that an `HTTPS` or `SVCB` record gets in `ipv4hint` or `ipv6hint` (service parameters, or the type of a record with them, known only after apply fail like an unknown value). When a match cannot be ruled out at plan, because the value or the type of the new unproxied record, or the value of a proxied record of its kind (addresses for `A` and `AAAA`, names for `CNAME`), is known only after apply, the plan fails too; allow such a record with `--allow` once its source is reviewed. The plan also fails when a proxy status is not known until apply (of an `A`, `AAAA` or `CNAME` record, or of a record of a type known only after apply, also a new one); such a record counts as proxied for the checks above, so its value is hidden, also when it is allowed with `--allow`. Without `--zone`, the apex (`@`) is taken to match every name, as the script cannot tell `@` from the zone name, and a short name (`www`) and its fully qualified form (`www.example.com`) are two names: a record that goes from one form to the other counts as moved. ezdns 3.0.2 and earlier sent short names, which the state holds until the next refresh, so give `--zone` for a plan with `-refresh=false` right after such an apply.
- `--strict-proxy` does not compare values: when the plan has proxied records (or records whose proxy status is known only after apply), every unproxied `A`, `AAAA` or `CNAME` record of the checked records that is new or gets another name, type or content (another TTL or comment publishes nothing new) (and every `HTTPS` or `SVCB` record that gets address hints) fails until it is allowed with `--allow` (or all with `--allow-proxy-disable`). It also covers what the checks above cannot see, such as the origin address in a record of another state, at the cost of an allow for every such record in ordinary plans.
- `--require NAME:TYPE[:MIN]` requires at least MIN records (default 1) of a type on a name after the apply, with names as in `records` and `--zone` to qualify them. When the plan has records of several zones, give `--zone-id ID` to count the records of one zone; `--zone` then qualifies only the names of that zone, and the names of the other zones are compared without it. When the zone of records is known only after apply (a zone created in the same plan), `--require` fails, as such zones cannot be told apart: apply the zone first.
- `--unmanaged OUTPUT` (repeat for more) checks the records of the zone exactly, by Cloudflare IDs instead of values: the records in the root module output `OUTPUT` (a list of records with `id`, `name` and `type`) whose IDs are not in the state before the plan and are not imported by it (an `import` block with an `id`, or with an `identity` on Terraform 1.12 and later) fail the plan. Pass the three outputs of the [report](unmanaged-records.md#records-not-in-the-configuration) through and give all of them: `unmanaged_records`, `presumed_previous_records` and `matched_records`. The second one has the records that the module takes as old values of changed records; a record added by hand on the name and type of a record that the plan creates is among them, and fails here on the same plan, while a real old value is in the state and passes. The third one has the records that configured records match; a copy of a configured record (also in another form of the value, such as a TXT with quotes or a target in another case) and a record that the plan creates again next to the existing one (without `import_existing`) fail here, while the records of the state pass. A record that a `removed` block forgets stays in the zone and fails; one that the plan deletes passes. Every DNS record of the state counts, also of other module calls. Use the module with `unmanaged_policy = "warn"` (with `"error"` the plan stops, and there is no plan file); with `report_unmanaged = false` the outputs are empty and nothing fails. When the outputs are known only after apply (the zone is created in the same plan), the plan fails; a missing output is exit status 2.

  ```hcl
  output "unmanaged_records" {
    value     = module.dns.unmanaged_records
    sensitive = true
  }
  output "presumed_previous_records" {
    value = module.dns.presumed_previous_records
  }
  output "matched_records" {
    value = module.dns.matched_records
  }
  ```

  ```sh
  python3 tools/plan-guard.py tfplan.json --unmanaged unmanaged_records --unmanaged presumed_previous_records \
    --unmanaged matched_records
  ```
- `--module module.dns` checks only the records of one module call, with all its instances when it has `count` or `for_each` (`module.dns[0]`, `module.dns["prod"]`); `--module 'module.dns["prod"]'` checks one instance. A record moved out of the module by a `moved` block is still checked. Records of other module calls on the same names still count for the proxy check, as the proxy hides a whole name.

`--strict-proxy` is opt-in on purpose. Without it, plan-guard compares the values of new unproxied records with the values of proxied records, which finds the origin address that a record or a rename would publish. With it, every new unproxied `A`, `AAAA` or `CNAME` record next to a proxied one needs an `--allow`, and zones always have such records (mail hosts, DKIM, ACME validation), so a CI job that fails on each of them gets `--allow-proxy-disable` added to silence it, and loses the value check as well. Turn `--strict-proxy` on when the origin address can reach a record in a way the comparison cannot see (a record of another state or another zone, an address from a data source) and a short, reviewed list of `--allow` options for the unproxied records of the checked configuration is acceptable; in other jobs leave it off.

Apply the checked plan file (`terraform apply tfplan`), not a new plan: a new plan can differ from the checked one. The script checks `cloudflare_dns_record` and `cloudflare_record` resources of any configuration, also outside the module. A record that a `removed` block forgets (`lifecycle { destroy = false }`) stays in Cloudflare as it is: it is not a deletion, and it still counts for `--require` and as a proxied record of its name. If an import block adopts that ID at another address in the same plan, only its final name and type count. The old module stays in scope for `--module`. Both orders of a replacement with `destroy = false` keep the old record in the zone; the new record is checked as one created next to it. Exit status 1 means the plan has changes that are not allowed, 2 that the plan cannot be read, has an unexpected structure, errored (`errored = true`), uses an unsupported `format_version` (anything other than a string of the form `1.N`), is incomplete (`complete = false`, unless `--allow-incomplete` is given), or the arguments are wrong. Terraform marks targeted plans (`-target`) as incomplete. Missing `errored` and `complete` fields from older Terraform versions are accepted.
