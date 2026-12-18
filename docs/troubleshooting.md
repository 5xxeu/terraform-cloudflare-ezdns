# Troubleshooting

Part of the documentation of [ezdns](../README.md).

The errors and warnings that come up most often, with the beginning of their text as Terraform prints it, why they happen and what to do. Every error of the module names the records it is about and where they are defined (`records["app"]["A"][0]`, `record_groups["mail"].records[...]`).

- [Errors at plan](#errors-at-plan)
- [Errors at apply](#errors-at-apply)
- [Warnings](#warnings)
- [Unexpected plans](#unexpected-plans)

## Errors at Plan

The checks over all records (duplicates, records with the same value, TTLs below `minimum_ttl`, `require_keys`, wildcards, long names, CNAMEs to their own name, `owned_names`, CNAME conflicts and `A` or `AAAA` records on a name delegated with `NS`) fail as `Error: Invalid value for variable` in `module "checks"` (in 2.x: `Error: Module output value precondition failed`); the text of each message is the same.

### The "for_each" value depends on resource attributes that cannot be determined until apply

A record takes its value from another resource (`content = aws_instance.web.public_ip`), which is known only after apply, and the value is a part of the record key. Give the record a `key`, which takes the place of the value in the address:

```hcl
"web" = {
  A = [
    { content = aws_instance.web.public_ip, key = "web" },
  ]
}
```

Values of other attributes (`ttl`, `comment`) known only after apply need no key. See [Record Keys](record-model.md#record-keys).

### Duplicate records (remove the duplicates or set a unique key for each of them; ...

Two records get the same key, or are the same DNS record written in two forms. The message lists each pair with where both are defined. Common causes:

- The same value twice in one list, or in `records` and in a group of `record_groups`.
- MX records with the same host and different priorities, or CAA records that differ only in flags: neither priority nor flags are a part of the key, so give each record a `key` (`key = "primary"`, `key = "backup"`).
- One name written in two forms (`www` and `www.example.com`, `@` and the zone name): remove one of them.
- An `ALIASES` entry and a `CNAME` record for the same name.

### Records with the same name, type and value under different keys, which Cloudflare rejects as identical records

Two records with different keys (at least one of them set with `key`) are the same DNS record: the same name, type and value, and for MX and URI the same priority. Cloudflare rejects the second one at `apply`. Remove all but one of them. Values are compared as the import compares them: hostnames ignore case and the trailing dot, so `MX.EXAMPLE.COM.` and `mx.example.com` are the same (a short value such as `mx` is not completed with the zone name and differs from `mx.example.com`). When a value is known only after `apply` (computed by another resource), this check runs at `apply`, before the configured records are created or updated; records removed from the configuration may already be deleted by then.

### private_routing needs a proxied record

Cloudflare routes privately only to the origin of a proxied record and rejects `private_routing` on any other at `apply` ("Private routing requires the record to be proxied"). Set `proxied = true` on the record (or `default_proxied`), or remove `private_routing`. Private routing must also be available to the account.

### A CNAME record cannot share its name with other records (except at the zone apex, where only A and AAAA conflict with it), and a name has at most one CNAME.

DNS does not allow a CNAME next to other records of the same name, and Cloudflare rejects it. Remember that `ALIASES` entries are CNAME records too. Put the other records on the target of the CNAME, or replace the CNAME with the records it points to. A zone that already has such names (Cloudflare accepted them for records that are not proxied) can list them in `allowed_cname_conflicts` while they are cleaned up.

### Invalid records (allowed attributes: content, name, ttl, proxied, priority, tag, flags, data, key, comment, tags, settings, private_routing):

A record has an attribute the module does not know, usually a typo (`proxid`, `prority`), or is not an object. Terraform would drop an unknown attribute without a word, so the module stops instead. Fix the attribute named after `unknown attribute`.

### These attributes do not apply to the type of their record

A record sets an attribute its type does not use: `priority` on an A record, `content` on a record with `data`, `tag` outside CAA, or `priority` on SRV (it belongs in `data`). The attribute would have no effect; remove it. In 2.x this was a warning. An attribute whose value is known only after apply (computed by another resource) is checked at apply.

### TTLs below 60 seconds are only available on the Cloudflare Enterprise plan.

A record or `default_ttl` has a TTL below 60 seconds (other than `1`, automatic). Use at least 60, or `1`; on an Enterprise zone, set `minimum_ttl = 30` (or `"auto"`, to take it from the plan of the zone).

### These records are outside owned_names (included: ...; excluded: ...), the part of the zone that this module call manages:

The module call has `owned_names`, and a record is on a name outside it: often a typo in the name, or a record that belongs to another module call. Fix the name, move the record, or widen `owned_names`. See [The Part of the Zone a Module Call Owns](unmanaged-records.md#the-part-of-the-zone-a-module-call-owns).

### zone_name must be in Punycode / The zone "münchen.de" has an internationalized name

Cloudflare returns the names of internationalized zones in Unicode, which cannot be used for the fully qualified names of records. Set `zone_name` in Punycode (`xn--mnchen-3ya.de`), or use the `idna` submodule, which converts names. See [Internationalized Names](recipes.md#internationalized-names).

### These records cannot be imported unambiguously: each matches several existing records, ...

With `import_existing = true`, a configured record matches several records of the zone (copies of one record), or two configured records match the same existing one. Remove the copies from the zone, or give the records distinct values. To import one anyway, set `import_existing = false` and write an `import` block for it. See [Importing Existing Records](importing.md#importing-existing-records).

### The lookup of existing ... records returned ... records (the limit)

The zone has more records of one type than the lookup returns at once (100,000), so `import_existing` and `report_unmanaged` cannot see all of them. Split the zone, or import the records with `import` blocks and leave both options off.

### A record with ignore_changes is found in the zone by its name and type ...

A record with [`ignore_changes`](record-model.md#values-changed-outside-terraform) takes its values from the record of the same name and type in the zone, so it must be the only configured record of its type on its name, and the zone may have only one record of that name and type. Move the other configured records of the type to another name or drop `ignore_changes`, or delete the extra records in the zone.

### ignore_changes needs provider v5

The v4 wrapper has no lookup of the records of a zone, which `ignore_changes` reads. Move to provider v5 (see [Upgrading](upgrading.md#from-provider-v4-to-v5)), or remove `ignore_changes`.

## Errors at Apply

### Record already exists / An identical record already exists

The record is in the zone already, created outside this configuration (in the dashboard, by another tool or another module call). Adopt it into the state instead of creating it: `import_existing = true` and an `import` block, see [Importing Existing Records](importing.md#importing-existing-records). For a whole zone, `tools/zone-to-ezdns.py` writes the configuration of the existing records first.

### An A, AAAA, or CNAME record with that host already exists

A record of the configuration conflicts with a record in the zone that the configuration does not describe (a CNAME on a name that has other records, or the other way round). The module checks conflicts between configured records at `plan`, but cannot see records it does not manage unless `report_unmanaged = true` lists them. Remove or adopt the record in the zone.

## Warnings

### These attributes need provider v5 (the root module) and are ignored by the v4 wrapper

A record of the v4 wrapper sets `settings` (`flatten_cname`, `ipv4_only`, `ipv6_only`) or `private_routing` to `true`. Provider v4 has no such attributes, so the record is created without them. Move to provider v5 (the root module) to apply them, or remove them. `false` is the default and needs no warning.

### Text values given as numbers are written in their canonical form

A text value was given as a number, usually in YAML without quotes (`content: 0123`), and Terraform writes the number (`123`). Quote the value to keep it as written.

### The zone has ... records that the configuration does not describe

`report_unmanaged = true` found records in the zone that are not in the configuration. Add them to `records`, leave expected ones out with `unmanaged_ignore` (the TXT ownership records of external-dns, ACME challenges), or limit the call to its part of the zone with `owned_names`. The module never deletes them. See [Records Not in the Configuration](unmanaged-records.md#records-not-in-the-configuration).

### A name can have one SPF record and one DMARC record

The configuration has two different SPF records (`v=spf1 ...`) on one name, or two DMARC records (`v=DMARC1 ...`) on a `_dmarc` name. Cloudflare accepts both, but receivers do not: with two SPF records every SPF check fails (RFC 7208), with two DMARC records the domain has no DMARC policy (RFC 7489). Merge the mechanisms into one record, for example `v=spf1 include:_spf.google.com include:spf.protection.outlook.com -all`.

### allowed_cname_conflicts lists names where a CNAME shares its name with A or AAAA records

A name in `allowed_cname_conflicts` has a CNAME next to `A` or `AAAA` records. The listing lets the plan through, but Cloudflare [creates no `A` or `AAAA` record next to a CNAME](https://developers.cloudflare.com/dns/manage-dns-records/troubleshooting/records-with-same-name/) and no CNAME next to them, proxied or not, so creating or replacing either record fails at apply ([An A, AAAA, or CNAME record with that host already exists](#an-a-aaaa-or-cname-record-with-that-host-already-exists)). The warning lists the records and where they are defined. Move the `A` or `AAAA` records to another name, or replace the CNAME with them. With `cname_address_policy = "error"` the name fails the plan with the CNAME conflicts instead ([A CNAME record cannot share its name with other records](#a-cname-record-cannot-share-its-name-with-other-records-except-at-the-zone-apex-where-only-a-and-aaaa-conflict-with-it-and-a-name-has-at-most-one-cname)).

### A name with a null MX has other MX records

A null MX (`content = "."`, `priority = 0`, RFC 7505) says that a name takes no mail, and such a name must have no other MX record. Cloudflare accepts both, but senders then see a contradiction and may still deliver to the other records. Keep either the null MX (the name takes no mail) or the other MX records. Names are compared fully qualified, so `@` and the zone name are the same name.

## Unexpected Plans

### The plan deletes and creates a record whose value I changed

A record without a `key` is addressed by its value, so a new value is a new record: Terraform deletes the old one and creates the new one, with a short gap between them. Give records whose values change a `key`, then the change is an update in place. See [Changing Values Without a Gap](record-model.md#changing-values-without-a-gap).

### The plan deletes and creates a record whose name I only rewrote

`www` and `www.example.com` are one DNS name, but the key keeps the short or the fully qualified form, so rewriting one as the other gives the record a new address (the case and a trailing dot do not count). Do not apply such a plan: the delete and the create run in no fixed order, so the name either stops answering for a moment or the create fails as a copy of the record that still exists. Add a `moved` block from the old key to the new one, see [Record Keys](record-model.md#record-keys); the plan then changes nothing.

A rename to another name (`app` to `api`) is a delete and a create too, and the old name stops answering at once, as it should. A `moved` block keeps the Cloudflare record (its ID and comment) and changes its name; to keep both names answering for a while, add the new name in one apply and remove the old one in the next.

### The plan creates records that exist in the zone

The records were created outside this configuration. Without `import_existing`, the apply fails with "record already exists"; see [Record already exists](#record-already-exists--an-identical-record-already-exists).

### The plan replaces every record after an upgrade

Within 2.x the record keys do not change. Check the [upgrade notes](upgrading.md#upgrading-and-migration) of the versions in between, and that the `source` (Registry, local copy, Git) and the module address in the state are the same as before ([From an Earlier Address](upgrading.md#from-an-earlier-address)).
