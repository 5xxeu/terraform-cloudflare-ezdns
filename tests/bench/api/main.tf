# API calls, time and state size of import_existing and report_unmanaged on a large zone,
# against a local imitation of the Cloudflare API (scripts/bench-api.py starts it and runs
# this configuration; see docs/testing.md): `hosts` hosts with an A, a TXT and an MX
# record each. The zone has the same records and one stray record per host, so every
# configured record is imported and the strays are reported as unmanaged

# The API token comes from CLOUDFLARE_API_TOKEN, which scripts/bench-api.py sets to a
# placeholder: the imitation does not check it
provider "cloudflare" {
  base_url = var.base_url
  # Pacing off: the script counts the requests and computes the time at the default rate
  rps = 0
}

locals {
  # range() returns at most 1,024 elements: the indices are built from blocks of 1,000
  indices = flatten([
    for block in range(ceil(var.hosts / 1000)) : [for i in range(min(1000, var.hosts - block * 1000)) : block * 1000 + i]
  ])
  records = {
    for i in local.indices : "h${i}" => {
      A   = [{ content = "10.${floor(i / 65536) % 256}.${floor(i / 256) % 256}.${i % 256}" }]
      TXT = [{ content = "v=spf1 -all h${i}" }]
      MX  = [{ content = "mx${i}.example.net", priority = 10 }]
    }
  }
}

module "dns" {
  source = "../../.."

  zone_id          = var.zone_id
  zone_name        = "example.com"
  minimum_ttl      = 60
  records          = local.records
  import_existing  = var.lookups
  report_unmanaged = var.lookups
  default_ttl      = 300
}

import {
  for_each = module.dns.import_ids
  to       = module.dns.module.v5.cloudflare_dns_record.record[each.key]
  id       = each.value
}
