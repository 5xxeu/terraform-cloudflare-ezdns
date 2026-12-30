# Record parsing, aliases and validation are covered by the tests of modules/dns/records.
# These tests cover only how records are mapped to the provider resource.

mock_provider "cloudflare" {
  override_data {
    target = data.cloudflare_zone.this[0]
    values = { name = "looked-up.com" }
  }
}

variables {
  zone_id   = "z"
  zone_name = "example.com"
  records = {
    "app" = {
      A       = [{ content = "30.40.50.60", proxied = true }]
      TXT     = [{ content = "v=spf1 ~all", key = "spf" }]
      MX      = [{ content = "mx.example.com", priority = 5 }]
      CAA     = [{ content = "letsencrypt.org", tag = "issue" }]
      ALIASES = [{ name = "support" }]
      NAPTR   = [{ data = { order = 100, preference = 10, flags = "U", service = "E2U+sip", regex = "!^.*0sip:info@example.com!", replacement = "." } }]
    }
    # Cloudflare accepts DNSKEY only at the zone apex
    "@" = { DNSKEY = [{ data = { flags = 257, protocol = 3, algorithm = 13, public_key = "abc" } }] }
    "_sip._tcp" = {
      SRV = [{ key = "sip", data = { priority = 10, weight = 5, port = 5060, target = "sip.example.com" } }]
    }
  }
}

run "plan" {
  command = plan

  assert {
    condition     = cloudflare_dns_record.record["app A 30.40.50.60"].ttl == 1 && cloudflare_dns_record.record["app A 30.40.50.60"].proxied == true
    error_message = "Proxied records must have automatic TTL"
  }

  assert {
    condition     = cloudflare_dns_record.record["app TXT spf"].ttl == 3600 && cloudflare_dns_record.record["app TXT spf"].priority == null
    error_message = "Default TTL, no priority for TXT"
  }

  assert {
    condition     = cloudflare_dns_record.record["app MX mx.example.com"].priority == 5
    error_message = "MX priority"
  }

  assert {
    condition     = cloudflare_dns_record.record["app CAA issue letsencrypt.org"].data.tag == "issue" && cloudflare_dns_record.record["app CAA issue letsencrypt.org"].data.flags == 0
    error_message = "CAA data"
  }

  assert {
    condition     = cloudflare_dns_record.record["_sip._tcp SRV sip"].priority == 10 && cloudflare_dns_record.record["_sip._tcp SRV sip"].data.port == 5060 && cloudflare_dns_record.record["_sip._tcp SRV sip"].data.target == "sip.example.com"
    error_message = "SRV data and priority"
  }

  assert {
    condition     = cloudflare_dns_record.record["@ DNSKEY ${substr(sha1(jsonencode({ flags = "257", protocol = "3", algorithm = "13", public_key = "abc" })), 0, 12)}"].data.flags == 257
    error_message = "DNSKEY flags"
  }

  assert {
    condition     = one([for k, r in cloudflare_dns_record.record : r.data.flags if r.type == "NAPTR"]) == "U"
    error_message = "NAPTR flags"
  }
}

run "zone_lookup" {
  command = plan

  variables {
    zone_name = null
  }

  assert {
    condition     = cloudflare_dns_record.record["support CNAME"].content == "app.looked-up.com"
    error_message = "Zone lookup"
  }
}

run "naptr_flags_that_look_like_numbers_stay_text" {
  command = plan
  variables {
    records = {
      "sip" = {
        NAPTR = [
          { data = { order = 100, preference = 10, flags = "1", service = "E2U+sip", regex = "!^.*$!sip:a@example.com!", replacement = "." } },
          { data = { order = 100, preference = 20, flags = "01", service = "E2U+sip", regex = "!^.*$!sip:b@example.com!", replacement = "." } },
        ]
      }
    }
  }
  assert {
    condition     = toset([for k, r in cloudflare_dns_record.record : jsonencode(r.data.flags) if r.type == "NAPTR"]) == toset(["\"1\"", "\"01\""])
    error_message = "NAPTR flags are sent as written, as text"
  }
}

run "comments_and_tags" {
  command = plan

  variables {
    default_comment = "Managed by Terraform"
    default_tags    = ["managed-by:terraform"]
    records = {
      "app" = {
        A    = [{ content = "192.0.2.1", comment = "Web", tags = ["role:web"] }]
        AAAA = [{ content = "2001:db8::1" }]
      }
    }
  }

  assert {
    condition     = cloudflare_dns_record.record["app A 192.0.2.1"].comment == "Web" && cloudflare_dns_record.record["app AAAA 2001:db8::1"].comment == "Managed by Terraform"
    error_message = "Comments are passed to the resource"
  }

  assert {
    condition     = toset(cloudflare_dns_record.record["app A 192.0.2.1"].tags) == toset(["managed-by:terraform", "role:web"])
    error_message = "Tags are passed to the resource"
  }

  assert {
    condition     = output.records["app A 192.0.2.1"].comment == "Web" && toset(output.records["app A 192.0.2.1"].tags) == toset(["managed-by:terraform", "role:web"])
    error_message = "records has the comment and the tags as configured"
  }

  assert {
    condition = (
      [for r in output.record_metadata : "${r.fqdn} ${r.type} ${r.comment}"] == ["app.example.com A Web", "app.example.com AAAA Managed by Terraform"]
      && alltrue([for r in output.record_metadata : !contains(keys(r), "content") && !contains(keys(r), "data")])
      && toset(output.record_metadata[0].tags) == toset(["managed-by:terraform", "role:web"])
    )
    error_message = "record_metadata has the records in the order of their keys, with comments and tags but without values"
  }
}

run "settings" {
  command = plan

  variables {
    records = { "app" = { AAAA = [{ content = "2001:db8::1", settings = { ipv6_only = true } }] } }
  }

  assert {
    condition     = cloudflare_dns_record.record["app AAAA 2001:db8::1"].settings.ipv6_only == true
    error_message = "Settings are passed to the resource"
  }

  assert {
    condition     = output.records["app AAAA 2001:db8::1"].settings.ipv6_only == true
    error_message = "records has the settings as configured"
  }
}

run "unknown_attribute" {
  command = plan

  variables {
    records = { "app" = { A = [{ content = "192.0.2.1", proxid = true }] } }
  }

  expect_failures = [var.records]
}

run "private_routing" {
  command = plan

  variables {
    records = { "app" = { A = [{ content = "192.0.2.1", proxied = true, private_routing = true }] } }
  }

  assert {
    condition     = cloudflare_dns_record.record["app A 192.0.2.1"].private_routing == true && output.records["app A 192.0.2.1"].private_routing == true
    error_message = "private_routing is passed to the resource and is in the records output"
  }
}

run "private_routing_needs_proxied" {
  command = plan

  variables {
    records = { "app" = { A = [{ content = "192.0.2.1", private_routing = true }] } }
  }

  expect_failures = [cloudflare_dns_record.record]
}

run "private_routing_proxied_by_default" {
  command = plan

  variables {
    default_proxied = true
    records = {
      "app" = { A = [{ content = "192.0.2.1", private_routing = true }] }
      "db"  = { A = [{ content = "192.0.2.2", proxied = false, private_routing = false }] }
    }
  }

  assert {
    condition     = cloudflare_dns_record.record["app A 192.0.2.1"].proxied == true
    error_message = "private_routing on a record proxied by default_proxied is fine, and false needs no proxy"
  }
}

run "unknown_settings_attribute" {
  command = plan

  variables {
    records = { "app" = { AAAA = [{ content = "2001:db8::1", settings = { ipv6_onyl = true } }] } }
  }

  expect_failures = [var.records]
}

run "record_is_not_an_object" {
  command = plan

  variables {
    records = { "app" = { A = ["192.0.2.1"] } }
  }

  expect_failures = [var.records]
}

# An empty list or map in place of the types of a name or of a list of records is no
# records, like an empty one of the right kind
run "empty_containers" {
  command = plan

  variables {
    records = {
      "app" = []
      "db"  = { A = {} }
      "www" = { A = [{ content = "192.0.2.1" }] }
    }
  }

  assert {
    condition     = keys(cloudflare_dns_record.record) == ["www A 192.0.2.1"]
    error_message = "Empty containers of either kind must be names and types without records"
  }
}

run "types_not_a_map" {
  command = plan

  variables {
    records = { "app" = "192.0.2.1" }
  }

  expect_failures = [var.records]
}

# A record written without its list is not taken for a list of its attribute values
run "record_without_a_list" {
  command = plan

  variables {
    records = { "app" = { A = { content = "192.0.2.1" } } }
  }

  expect_failures = [var.records]
}

run "names_in_lower_case_and_allowed_cname_conflicts" {
  command = plan

  variables {
    records = {
      "Community" = {
        CNAME = [{ content = "forum.example.net" }]
        MX    = [{ content = "mx.example.net", priority = 10 }]
      }
    }
    allowed_cname_conflicts = ["community.example.com"]
  }

  assert {
    condition     = cloudflare_dns_record.record["community CNAME"].name == "community.example.com" && cloudflare_dns_record.record["community MX mx.example.net"].name == "community.example.com"
    error_message = "The resource gets the fully qualified name in lower case, and the listed CNAME conflict is accepted"
  }
}

# Fully qualified names: provider 5.30 and later warn on a relative name or "@"
run "fully_qualified_names" {
  command = plan

  variables {
    records = {
      "@"   = { A = [{ content = "192.0.2.1" }] }
      "Web" = { ALIASES = [{ name = "www" }] }
    }
  }

  assert {
    condition     = cloudflare_dns_record.record["@ A 192.0.2.1"].name == "example.com" && cloudflare_dns_record.record["www CNAME"].name == "www.example.com"
    error_message = "The resources must get the fully qualified names"
  }
}

run "string_tags_of_a_grouped_record" {
  command = plan

  variables {
    record_groups = { web = { records = { "app" = { A = [{ content = "192.0.2.1", tags = "team:web" }] } } } }
  }

  expect_failures = [var.record_groups]
}

# A map of tags would give its values only ({ role = "web" } as ["web"])
run "map_tags_of_a_grouped_record" {
  command = plan

  variables {
    record_groups = { web = { records = { "app" = { A = [{ content = "192.0.2.1", tags = { role = "web" } }] } } } }
  }

  expect_failures = [var.record_groups]
}

run "map_tags_in_group_defaults" {
  command = plan

  variables {
    record_groups = { web = { defaults = { tags = { role = "web" } }, records = { "app" = { A = [{ content = "192.0.2.1" }] } } } }
  }

  expect_failures = [var.record_groups]
}

run "set_tags_of_a_grouped_record" {
  command = plan

  variables {
    records       = {}
    record_groups = { web = { defaults = { tags = toset(["team:web"]) }, records = { "app" = { A = [{ content = "192.0.2.1", tags = toset(["role:web"]) }] } } } }
  }

  assert {
    condition     = join(",", cloudflare_dns_record.record["app A 192.0.2.1"].tags) == "role:web,team:web"
    error_message = "Tags given as sets are taken"
  }
}

# The core takes tags as a list of strings: a map or a single string fails with the path of
# the record instead of the type error of the core
run "map_tags_of_a_record" {
  command = plan

  variables {
    records = { "app" = { A = [{ content = "192.0.2.1", tags = { role = "web" } }] } }
  }

  expect_failures = [var.records]
}

run "string_tags_of_a_record" {
  command = plan

  variables {
    records = { "app" = { A = [{ content = "192.0.2.1", tags = "role:web" }] } }
  }

  expect_failures = [var.records]
}

run "set_tags_of_a_record" {
  command = plan

  variables {
    records = { "app" = { A = [{ content = "192.0.2.1", tags = toset(["role:web"]) }] } }
  }

  assert {
    condition     = join(",", cloudflare_dns_record.record["app A 192.0.2.1"].tags) == "role:web"
    error_message = "Tags given as a set are taken"
  }
}

# zone_name must be the zone of zone_id: the records get their fully qualified names from it
run "zone_name_of_another_zone" {
  command = plan

  override_data {
    target = data.cloudflare_zone.this[0]
    values = { name = "example.com", plan = { legacy_id = "free", name = "Free Website" } }
  }

  variables {
    zone_name   = "dev.example.com"
    minimum_ttl = "auto"
    records     = { "www" = { A = [{ content = "192.0.2.1" }] } }
  }

  expect_failures = [data.cloudflare_zone.this]
}

run "zone_name_in_another_form" {
  command = plan

  override_data {
    target = data.cloudflare_zone.this[0]
    values = { name = "example.com", plan = { legacy_id = "free", name = "Free Website" } }
  }

  variables {
    zone_name   = "EXAMPLE.com."
    minimum_ttl = "auto"
    records     = { "www" = { A = [{ content = "192.0.2.1" }] } }
  }

  assert {
    condition     = length(cloudflare_dns_record.record) == 1
    error_message = "zone_name in another case and with a trailing dot is the same zone"
  }
}

run "minimum_ttl_from_the_plan_of_the_zone" {
  command = plan

  override_data {
    target = data.cloudflare_zone.this[0]
    values = { name = "example.com", plan = { legacy_id = "enterprise", name = "Enterprise Website" } }
  }

  variables {
    minimum_ttl = "auto"
    records     = { "fast" = { A = [{ content = "192.0.2.9", ttl = 30 }] } }
  }

  assert {
    condition     = cloudflare_dns_record.record["fast A 192.0.2.9"].ttl == 30 && length(data.cloudflare_zone.this) == 1
    error_message = "minimum_ttl = \"auto\" reads the zone and allows 30 seconds on Enterprise zones"
  }
}

run "plan_lookup_of_an_internationalized_zone_with_zone_name" {
  command = plan

  # The zone is read for its plan only: its name in Unicode does not matter
  override_data {
    target = data.cloudflare_zone.this[0]
    values = { name = "münchen.de", plan = { legacy_id = "free", name = "Free Website" } }
  }

  variables {
    zone_name   = "xn--mnchen-3ya.de"
    minimum_ttl = "auto"
    records     = { "www" = { A = [{ content = "192.0.2.1" }] } }
  }

  assert {
    condition     = output.records["www A 192.0.2.1"].fqdn == "www.xn--mnchen-3ya.de"
    error_message = "With zone_name set, the zone name of the lookup is not checked"
  }
}

run "explicit_null_minimum_ttl_is_the_default" {
  command = plan

  # As before 2.14: null is the default 60, and the zone is not read
  variables {
    minimum_ttl = null
    records     = { "app" = { A = [{ content = "192.0.2.9", ttl = 60 }] } }
  }

  assert {
    condition     = local.minimum_ttl == 60 && length(data.cloudflare_zone.this) == 0
    error_message = "An explicit null minimum_ttl is 60 without a lookup of the zone"
  }
}

run "minimum_ttl_passed_to_the_core" {
  command = plan

  variables {
    minimum_ttl = 30
    records     = { "fast" = { A = [{ content = "192.0.2.9", ttl = 30 }] } }
  }

  assert {
    condition     = cloudflare_dns_record.record["fast A 192.0.2.9"].ttl == 30
    error_message = "minimum_ttl must reach the core module"
  }
}

run "yaml_booleans_in_text_values" {
  command = plan

  variables {
    records = yamldecode(<<-YAML
      "@":
        TXT:
          - content: off
          - content: "quoted"
            comment: yes
    YAML
    )
  }

  expect_failures = [var.records]
}

# name of ALIASES is text too: unquoted off would become the name "false"
run "yaml_booleans_in_alias_names" {
  command = plan

  variables {
    records = yamldecode(<<-YAML
      "@":
        ALIASES:
          - name: off
    YAML
    )
  }

  expect_failures = [var.records]
}

run "yaml_booleans_in_alias_names_of_groups" {
  command = plan

  variables {
    records = {}
    record_groups = yamldecode(<<-YAML
      web:
        records:
          "@":
            ALIASES:
              - name: off
    YAML
    )
  }

  expect_failures = [var.record_groups]
}

run "yaml_quoted_text_values" {
  command = plan

  variables {
    records = yamldecode(<<-YAML
      "@":
        TXT:
          - content: "off"
          - content: "0123"
            key: "n"
    YAML
    )
  }

  assert {
    condition     = length([for r in cloudflare_dns_record.record : r if r.content == "off" || r.content == "0123"]) == 2
    error_message = "Quoted values must stay as written"
  }
}

# Import through the wrapper: one lookup per record type of the configuration, ALIASES
# looked up as CNAME. Matching is tested in modules/dns/records (tests/import.tftest.hcl)
# and against a real zone in tests/e2e: the mocked provider cannot return a list for the
# nested result attribute of cloudflare_dns_records
run "import_lookups_per_type" {
  command = plan

  variables {
    import_existing = true
  }

  assert {
    condition     = toset(keys(data.cloudflare_dns_records.existing)) == toset(["A", "CAA", "CNAME", "DNSKEY", "MX", "NAPTR", "SRV", "TXT"])
    error_message = "One lookup per record type, ALIASES as CNAME"
  }

  assert {
    condition     = output.import_ids == {} && output.import_duplicates == {}
    error_message = "No matches in an empty zone"
  }
}

run "no_lookups_without_import_existing" {
  command = plan

  assert {
    condition     = length(data.cloudflare_dns_records.existing) == 0
    error_message = "The zone is only read with import_existing"
  }
}

run "empty_zone_name" {
  command = plan

  variables {
    zone_name = ""
  }

  expect_failures = [var.zone_name]
}

run "unicode_zone_name" {
  command = plan

  variables {
    zone_name = "münchen.de"
  }

  expect_failures = [var.zone_name]
}

run "zone_name_with_a_trailing_dot" {
  command = plan

  variables {
    zone_name = "Example.com."
    records   = { "app" = { A = [{ content = "192.0.2.1" }], ALIASES = [{ name = "www" }] }, "api.example.com" = { A = [{ content = "192.0.2.2" }] } }
  }

  assert {
    condition     = sort([for r in values(module.records.flat_records) : r.fqdn]) == tolist(["api.example.com", "app.example.com", "www.example.com"])
    error_message = "A trailing dot and the case of zone_name do not change the names"
  }
}

# Cloudflare returns the name of an internationalized zone in Unicode (checked against
# the API on a pending zone münchen.de); the lookup then fails with what to set
run "unicode_zone_lookup" {
  command = plan

  override_data {
    target = data.cloudflare_zone.this[0]
    values = { name = "münchen.de" }
  }

  variables {
    zone_name = null
  }

  expect_failures = [data.cloudflare_zone.this]
}

run "punycode_zone_name" {
  command = plan

  variables {
    zone_name = "xn--mnchen-3ya.de"
    records   = { "www" = { A = [{ content = "192.0.2.1" }] } }
  }

  assert {
    condition     = module.records.flat_records["www A 192.0.2.1"].fqdn == "www.xn--mnchen-3ya.de"
    error_message = "A zone name in Punycode gives fully qualified names in Punycode"
  }
}

run "yaml_booleans_in_data" {
  command = plan

  variables {
    records = yamldecode(<<-YAML
      svc:
        SVCB:
          - data: { priority: 1, target: ".", value: off }
    YAML
    )
  }

  expect_failures = [var.records]
}

run "yaml_booleans_in_tags" {
  command = plan

  variables {
    records = yamldecode(<<-YAML
      app:
        A:
          - content: 192.0.2.1
            tags: [N]
    YAML
    )
  }

  expect_failures = [var.records]
}

run "yaml_unquoted_n_as_loc_lat_direction" {
  command = plan

  variables {
    records = yamldecode(<<-YAML
      office:
        LOC:
          - data: { lat_degrees: 52, lat_minutes: 22, lat_seconds: 23, lat_direction: N, long_degrees: 4, long_minutes: 53, long_seconds: 32, long_direction: E, altitude: 0, size: 1, precision_horz: 10000, precision_vert: 10 }
    YAML
    )
  }

  assert {
    condition     = one([for r in module.records.flat_records : r.data.lat_direction if r.type == "LOC"]) == "N"
    error_message = "An unquoted N is north in a LOC lat_direction"
  }
}

# A module call may pass optional inputs through as null; null means the default
run "null_defaults" {
  command = plan

  variables {
    default_ttl     = null
    default_proxied = null
    default_tags    = null
    records         = { "app" = { A = [{ content = "192.0.2.1" }] } }
  }

  assert {
    condition     = module.records.flat_records["app A 192.0.2.1"].ttl == 3600 && module.records.flat_records["app A 192.0.2.1"].proxied == false && length(module.records.flat_records["app A 192.0.2.1"].tags) == 0
    error_message = "null defaults mean 3600, false and no tags"
  }
}

# tags given as a set in HCL: a set has no index, so the values are checked
run "booleans_in_a_set_of_tags" {
  command = plan

  variables {
    records = { "app" = { A = [{ content = "192.0.2.1", tags = toset([false]) }] } }
  }

  expect_failures = [var.records]
}

run "fractional_default_ttl" {
  command = plan

  variables {
    default_ttl = 3600.5
  }

  expect_failures = [var.default_ttl]
}

run "ipv6_sent_in_canonical_form" {
  command = plan

  variables {
    records = { "app" = { AAAA = [{ content = "2001:0DB8:0:0:0:0:0:1" }] } }
  }

  assert {
    condition     = cloudflare_dns_record.record["app AAAA 2001:db8::1"].content == "2001:db8::1"
    error_message = "IPv6 addresses are sent in the canonical form"
  }
}

# The report reads every record type; the import only the types of the configuration
run "report_unmanaged_lookups_all_types" {
  command = plan

  variables {
    report_unmanaged = true
  }

  assert {
    condition     = length(data.cloudflare_dns_records.existing) == 21 && contains(keys(data.cloudflare_dns_records.existing), "PTR")
    error_message = "One lookup for each record type"
  }

  assert {
    condition     = output.unmanaged_records == [] && output.import_ids == {}
    error_message = "An empty zone has no unmanaged records, and nothing is imported without import_existing"
  }
}

run "report_unmanaged_with_import_existing" {
  command = plan

  variables {
    report_unmanaged = true
    import_existing  = true
  }

  assert {
    condition     = length(data.cloudflare_dns_records.existing) == 21
    error_message = "The lookups of the import and the report are shared"
  }
}

run "no_report_without_report_unmanaged" {
  command = plan

  variables {
    import_existing = true
  }

  assert {
    condition     = output.unmanaged_records == []
    error_message = "unmanaged_records is empty unless report_unmanaged is true"
  }
}

run "records_output" {
  command = plan

  assert {
    condition     = output.records["app MX mx.example.com"].fqdn == "app.example.com" && output.records["_sip._tcp SRV sip"].data.port == "5060"
    error_message = "records must have the fully qualified name and the data from the configuration, known at plan"
  }

  assert {
    condition     = issensitive(output.records) && !issensitive(output.record_metadata)
    error_message = "records (content and data of proxied records) must be sensitive, record_metadata must not"
  }

  assert {
    condition     = output.records["app MX mx.example.com"].name == "app.example.com" && output.record_metadata[0].name == output.record_metadata[0].fqdn && alltrue([for r in output.record_metadata : r.name == r.fqdn && r.name == lower(r.name)])
    error_message = "name must be the fully qualified name in lower case, as fqdn, before and after apply"
  }
}

run "unmanaged_policy_error_with_an_empty_report" {
  command = plan

  variables {
    report_unmanaged = true
    unmanaged_policy = "error"
  }

  assert {
    condition     = output.unmanaged_records == []
    error_message = "unmanaged_policy = error passes when the zone has no unmanaged records"
  }
}

run "unmanaged_policy_unknown" {
  command = plan

  variables {
    unmanaged_policy = "fail"
  }

  expect_failures = [var.unmanaged_policy]
}

run "owned_names_and_unmanaged_ignore_passed_to_the_core" {
  command = plan

  variables {
    owned_names      = { include = ["app"] }
    unmanaged_ignore = [{ types = ["TXT"] }]
    records          = { "app" = { A = [{ content = "192.0.2.1" }] } }
  }

  assert {
    condition     = length(cloudflare_dns_record.record) == 1
    error_message = "Records in owned_names must be planned"
  }
}

run "owned_names_in_the_wrapper" {
  command = plan

  variables {
    owned_names = { include = ["*"] }
  }

  expect_failures = [var.owned_names]
}

# owned_names and unmanaged_ignore are not typed in the wrapper: Terraform would drop a
# misspelled attribute when it converts the value, and the defaults would cover the
# whole zone (owned_names) or every record of a type (unmanaged_ignore)
run "owned_names_with_a_misspelled_attribute" {
  command = plan

  variables {
    owned_names = { includes = ["apps"] }
  }

  expect_failures = [var.owned_names]
}

# A map would give its values, and { apps = "@" } the whole zone
# Explicit nulls keep the defaults (Terraform 1.9 evaluates both sides of ||)
run "owned_names_with_explicit_nulls" {
  command = plan

  variables {
    owned_names = { include = null, exclude = null }
  }

  assert {
    condition     = join(",", module.records.diagnostics.owned_include) == "example.com" && length(module.records.diagnostics.owned_exclude) == 0
    error_message = "include = null is the whole zone, exclude = null excludes nothing"
  }
}

run "owned_names_with_a_null_include" {
  command = plan

  variables {
    owned_names = { include = null, exclude = ["k8s"] }
  }

  assert {
    condition     = join(",", module.records.diagnostics.owned_exclude) == "k8s.example.com"
    error_message = "A null include keeps the default next to an exclude"
  }
}

run "owned_names_with_a_map_instead_of_a_list" {
  command = plan

  variables {
    owned_names = { include = { apps = "@" } }
  }

  expect_failures = [var.owned_names]
}

run "owned_names_with_a_name_instead_of_a_list" {
  command = plan

  variables {
    owned_names = { include = "apps" }
  }

  expect_failures = [var.owned_names]
}

run "unmanaged_ignore_with_a_misspelled_attribute" {
  command = plan

  variables {
    unmanaged_ignore = [{ name_regexp = "^_acme-challenge[.]", types = ["TXT"] }]
  }

  expect_failures = [var.unmanaged_ignore]
}

run "unmanaged_ignore_as_a_map" {
  command = plan

  variables {
    unmanaged_ignore = { name_regex = "^_acme-challenge[.]" }
  }

  expect_failures = [var.unmanaged_ignore]
}

run "policies_in_every_accepted_form" {
  command = plan

  variables {
    owned_names      = { exclude = ["k8s"] }
    unmanaged_ignore = [{ types = ["TXT"] }, { name_regex = "^_acme-challenge[.]" }, { name_regex = "^x[.]", types = null }]
    records          = { "app" = { A = [{ content = "192.0.2.1" }] } }
  }

  assert {
    condition     = join(",", module.records.diagnostics.owned_include) == "example.com" && join(",", module.records.diagnostics.owned_exclude) == "k8s.example.com" && length(cloudflare_dns_record.record) == 1
    error_message = "An owned_names without include covers the zone apex, as before, and entries of unmanaged_ignore may have different attributes"
  }
}

# records: [] or record_groups: [] in YAML is a list: it must stop the plan, not pass
# the validations as no records and delete them
run "list_records" {
  command = plan

  variables {
    records = []
  }

  expect_failures = [var.records]
}

run "list_record_groups" {
  command = plan

  variables {
    record_groups = []
  }

  expect_failures = [var.record_groups]
}

run "require_keys_passed_to_the_core" {
  command = plan

  variables {
    require_keys = ["A"]
    records      = { "app" = { A = [{ content = "192.0.2.9", key = "web" }] } }
  }

  assert {
    condition     = length(cloudflare_dns_record.record) == 1 && cloudflare_dns_record.record["app A web"].content == "192.0.2.9"
    error_message = "Records with a key are planned with require_keys"
  }
}

run "require_keys_in_the_wrapper" {
  command = plan

  variables {
    require_keys = ["CNAME"]
  }

  expect_failures = [var.require_keys]
}
