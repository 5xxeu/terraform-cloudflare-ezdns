# Records with ignore_changes get the listed attributes from the record in the zone.
# The mocked provider cannot return the nested result list of cloudflare_dns_records,
# so the core is overridden; finding the record in the zone is tested in
# modules/dns/records.

mock_provider "cloudflare" {}

override_module {
  target = module.records
  outputs = {
    flat_records = {
      "_acme-challenge TXT acme" = {
        name           = "_acme-challenge", fqdn = "_acme-challenge.example.com", type = "TXT", content = "init", ttl = 300, proxied = false,
        comment        = "managed", tags = ["team:web"], settings = null, private_routing = null, priority = null, data = null,
        ignore_changes = ["content", "tags"]
      }
      "_sip._tcp SRV sip" = {
        name    = "_sip._tcp", fqdn = "_sip._tcp.example.com", type = "SRV", content = null, ttl = 300, proxied = false,
        comment = null, tags = [], settings = null, private_routing = null, priority = 10,
        data    = { priority = "10", weight = "5", port = "5060", target = "sip.example.com" }, ignore_changes = ["content"]
      }
      "www A 192.0.2.1" = {
        name           = "www", fqdn = "www.example.com", type = "A", content = "192.0.2.1", ttl = 300, proxied = false,
        comment        = null, tags = [], settings = null, private_routing = null, priority = null, data = null,
        ignore_changes = []
      }
    }
    live_records = {
      "_sip._tcp SRV sip" = {
        id   = "id-srv", name = "_sip._tcp.example.com", type = "SRV", content = "5 5061 sip2.example.com", priority = null, ttl = 300, proxied = false, comment = null, tags = null,
        data = { priority = "20", weight = "5", port = "5061", target = "sip2.example.com" }
      }
      "_acme-challenge TXT acme" = {
        id  = "id-acme", name = "_acme-challenge.example.com", type = "TXT", content = "token", priority = null, data = null,
        ttl = 120, proxied = false, comment = "changed in the dashboard", tags = null
      }
    }
    state_migration = {}
    diagnostics = {
      duplicates  = [], same_values = [], low_ttls = [], missing_keys = [], misplaced_wildcards = [], long_names = [],
      self_cnames = [], not_owned = [], cname_conflicts = [], ns_conflicts = [], apex_only = [], owned_include = ["example.com"], owned_exclude = [], minimum_ttl = 60
    }
    import_record_ids         = {}
    import_duplicates         = {}
    ambiguous_matches         = {}
    unmanaged_records         = []
    presumed_previous_records = []
    matched_records           = []
  }
}

variables {
  zone_id   = "z"
  zone_name = "example.com"
  records   = {}
}

run "listed_attributes_come_from_the_zone" {
  command = plan

  assert {
    condition     = cloudflare_dns_record.record["_acme-challenge TXT acme"].content == "token" && length(local.effective_records["_acme-challenge TXT acme"].tags) == 0
    error_message = "content and tags are taken from the record in the zone"
  }

  assert {
    condition     = cloudflare_dns_record.record["_acme-challenge TXT acme"].ttl == 300 && cloudflare_dns_record.record["_acme-challenge TXT acme"].comment == "managed"
    error_message = "Attributes not listed in ignore_changes stay as configured"
  }

  assert {
    condition     = length(output.records["_acme-challenge TXT acme"].tags) == 0 && output.records["_acme-challenge TXT acme"].comment == "managed"
    error_message = "The records output has the listed attributes as in the zone, the others as configured"
  }

  assert {
    condition     = local.effective_records["_sip._tcp SRV sip"].content == null && cloudflare_dns_record.record["_sip._tcp SRV sip"].priority == 20 && cloudflare_dns_record.record["_sip._tcp SRV sip"].data.priority == 20 && cloudflare_dns_record.record["_sip._tcp SRV sip"].data.port == 5061
    error_message = "An SRV record takes data and its priority from the zone together"
  }

  assert {
    condition     = cloudflare_dns_record.record["www A 192.0.2.1"].content == "192.0.2.1"
    error_message = "Records without ignore_changes are as configured"
  }
}

run "only_the_records_with_ignore_changes_are_read" {
  command = plan

  # By name, one lookup each; an empty ignore_changes reads nothing, and the lookups by
  # type stay off without import_existing and report_unmanaged
  assert {
    condition     = toset(keys(data.cloudflare_dns_records.live)) == toset(["_acme-challenge TXT acme", "_sip._tcp SRV sip"]) && length(data.cloudflare_dns_records.existing) == 0
    error_message = "Only the records with ignore_changes are read, by name"
  }
}

run "private_routing_with_proxied_from_the_zone" {
  command = plan

  override_module {
    target = module.records
    outputs = {
      flat_records = {
        "on A on" = {
          name           = "on", fqdn = "on.example.com", type = "A", content = "192.0.2.1", ttl = 300, proxied = false,
          comment        = null, tags = [], settings = null, private_routing = true, priority = null, data = null,
          ignore_changes = ["proxied"]
        }
      }
      live_records = {
        "on A on" = {
          id  = "id-on", name = "on.example.com", type = "A", content = "192.0.2.1", priority = null, data = null,
          ttl = 1, proxied = true, comment = null, tags = null
        }
      }
      state_migration = {}
      diagnostics = {
        duplicates  = [], same_values = [], low_ttls = [], missing_keys = [], misplaced_wildcards = [], long_names = [],
        self_cnames = [], not_owned = [], cname_conflicts = [], ns_conflicts = [], apex_only = [], owned_include = ["example.com"], owned_exclude = [], minimum_ttl = 60
      }
      import_record_ids         = {}
      import_duplicates         = {}
      ambiguous_matches         = {}
      unmanaged_records         = []
      presumed_previous_records = []
      matched_records           = []
    }
  }

  assert {
    condition     = cloudflare_dns_record.record["on A on"].proxied == true
    error_message = "With ignore_changes = [\"proxied\"], private_routing is checked against proxied from the zone"
  }
}

run "private_routing_with_unproxied_record_in_the_zone" {
  command = plan

  override_module {
    target = module.records
    outputs = {
      flat_records = {
        "on A on" = {
          name           = "on", fqdn = "on.example.com", type = "A", content = "192.0.2.1", ttl = 300, proxied = true,
          comment        = null, tags = [], settings = null, private_routing = true, priority = null, data = null,
          ignore_changes = ["proxied"]
        }
      }
      live_records = {
        "on A on" = {
          id  = "id-on", name = "on.example.com", type = "A", content = "192.0.2.1", priority = null, data = null,
          ttl = 1, proxied = false, comment = null, tags = null
        }
      }
      state_migration = {}
      diagnostics = {
        duplicates  = [], same_values = [], low_ttls = [], missing_keys = [], misplaced_wildcards = [], long_names = [],
        self_cnames = [], not_owned = [], cname_conflicts = [], ns_conflicts = [], apex_only = [], owned_include = ["example.com"], owned_exclude = [], minimum_ttl = 60
      }
      import_record_ids         = {}
      import_duplicates         = {}
      ambiguous_matches         = {}
      unmanaged_records         = []
      presumed_previous_records = []
      matched_records           = []
    }
  }

  expect_failures = [cloudflare_dns_record.record]
}

# The effective TTL of a DNS-only record: proxied from the zone, TTL from the configuration
run "low_ttl_with_unproxied_record_in_the_zone" {
  command = plan

  override_module {
    target = module.records
    outputs = {
      flat_records = {
        "on A on" = {
          name           = "on", fqdn = "on.example.com", type = "A", content = "192.0.2.1", ttl = 30, proxied = true,
          comment        = null, tags = [], settings = null, private_routing = null, priority = null, data = null,
          ignore_changes = ["proxied"]
        }
      }
      live_records = {
        "on A on" = {
          id  = "id-on", name = "on.example.com", type = "A", content = "192.0.2.1", priority = null, data = null,
          ttl = 300, proxied = false, comment = null, tags = null
        }
      }
      state_migration = {}
      diagnostics = {
        duplicates  = [], same_values = [], low_ttls = [], missing_keys = [], misplaced_wildcards = [], long_names = [],
        self_cnames = [], not_owned = [], cname_conflicts = [], ns_conflicts = [], apex_only = [], owned_include = ["example.com"], owned_exclude = [], minimum_ttl = 60
      }
      import_record_ids         = {}
      import_duplicates         = {}
      ambiguous_matches         = {}
      unmanaged_records         = []
      presumed_previous_records = []
      matched_records           = []
    }
  }

  expect_failures = [cloudflare_dns_record.record]
}

run "effective_ttls_that_pass" {
  command = plan

  override_module {
    target = module.records
    outputs = {
      flat_records = {
        # TTL 30 stays proxied in the zone
        "a A a" = {
          name           = "a", fqdn = "a.example.com", type = "A", content = "192.0.2.1", ttl = 30, proxied = false,
          comment        = null, tags = [], settings = null, private_routing = null, priority = null, data = null,
          ignore_changes = ["proxied"]
        }
        # TTL 1 (automatic) and 60 are DNS-only TTLs the zone takes
        "b A b" = {
          name           = "b", fqdn = "b.example.com", type = "A", content = "192.0.2.2", ttl = 1, proxied = true,
          comment        = null, tags = [], settings = null, private_routing = null, priority = null, data = null,
          ignore_changes = ["proxied"]
        }
        "c A c" = {
          name           = "c", fqdn = "c.example.com", type = "A", content = "192.0.2.3", ttl = 60, proxied = true,
          comment        = null, tags = [], settings = null, private_routing = null, priority = null, data = null,
          ignore_changes = ["proxied"]
        }
        # A TTL from the zone: the check of the configuration does not see it
        "d A d" = {
          name           = "d", fqdn = "d.example.com", type = "A", content = "192.0.2.4", ttl = 300, proxied = false,
          comment        = null, tags = [], settings = null, private_routing = null, priority = null, data = null,
          ignore_changes = ["ttl"]
        }
        # No record in the zone yet: the configuration as it is
        "e A e" = {
          name           = "e", fqdn = "e.example.com", type = "A", content = "192.0.2.5", ttl = 30, proxied = true,
          comment        = null, tags = [], settings = null, private_routing = null, priority = null, data = null,
          ignore_changes = ["proxied"]
        }
      }
      live_records = {
        "a A a" = {
          id  = "id-a", name = "a.example.com", type = "A", content = "192.0.2.1", priority = null, data = null,
          ttl = 1, proxied = true, comment = null, tags = null
        }
        "b A b" = {
          id  = "id-b", name = "b.example.com", type = "A", content = "192.0.2.2", priority = null, data = null,
          ttl = 1, proxied = false, comment = null, tags = null
        }
        "c A c" = {
          id  = "id-c", name = "c.example.com", type = "A", content = "192.0.2.3", priority = null, data = null,
          ttl = 60, proxied = false, comment = null, tags = null
        }
        "d A d" = {
          id  = "id-d", name = "d.example.com", type = "A", content = "192.0.2.4", priority = null, data = null,
          ttl = 120, proxied = false, comment = null, tags = null
        }
      }
      state_migration = {}
      diagnostics = {
        duplicates  = [], same_values = [], low_ttls = [], missing_keys = [], misplaced_wildcards = [], long_names = [],
        self_cnames = [], not_owned = [], cname_conflicts = [], ns_conflicts = [], apex_only = [], owned_include = ["example.com"], owned_exclude = [], minimum_ttl = 60
      }
      import_record_ids         = {}
      import_duplicates         = {}
      ambiguous_matches         = {}
      unmanaged_records         = []
      presumed_previous_records = []
      matched_records           = []
    }
  }

  assert {
    condition     = cloudflare_dns_record.record["a A a"].ttl == 1 && cloudflare_dns_record.record["b A b"].ttl == 1 && cloudflare_dns_record.record["c A c"].ttl == 60 && cloudflare_dns_record.record["d A d"].ttl == 120 && cloudflare_dns_record.record["e A e"].ttl == 1
    error_message = "DNS-only TTLs of 1 or at least the minimum, and proxied records, pass"
  }
}

run "null_mx_from_the_zone_with_the_configured_priority" {
  command = plan

  override_module {
    target = module.records
    outputs = {
      flat_records = {
        "@ MX mx" = {
          name           = "@", fqdn = "example.com", type = "MX", content = "mx.example.net", ttl = 300, proxied = false,
          comment        = null, tags = [], settings = null, private_routing = null, priority = 10, data = null,
          ignore_changes = ["content"]
        }
      }
      live_records = {
        "@ MX mx" = {
          id  = "id-mx", name = "example.com", type = "MX", content = ".", priority = 0, data = null,
          ttl = 300, proxied = false, comment = null, tags = null
        }
      }
      state_migration = {}
      diagnostics = {
        duplicates  = [], same_values = [], low_ttls = [], missing_keys = [], misplaced_wildcards = [], long_names = [],
        self_cnames = [], not_owned = [], cname_conflicts = [], ns_conflicts = [], apex_only = [], owned_include = ["example.com"], owned_exclude = [], minimum_ttl = 60
      }
      import_record_ids         = {}
      import_duplicates         = {}
      ambiguous_matches         = {}
      unmanaged_records         = []
      presumed_previous_records = []
      matched_records           = []
    }
  }

  expect_failures = [cloudflare_dns_record.record]
}
