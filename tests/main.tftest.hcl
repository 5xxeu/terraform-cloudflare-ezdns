# The root module passes everything to the v5 wrapper; the wrapper and the core
# have their own tests.

mock_provider "cloudflare" {}

variables {
  zone_id   = "z"
  zone_name = "example.com"
  records = {
    "@"   = { A = [{ content = "192.0.2.1" }], ALIASES = [{ name = "www" }] }
    "app" = { TXT = [{ content = "v=spf1 -all", key = "spf" }] }
  }
}

run "plan" {
  command = plan

  assert {
    condition     = length(output.record_names) == 3
    error_message = "All records must be planned through the v5 wrapper"
  }

  assert {
    condition     = output.import_ids == {} && output.import_duplicates == {}
    error_message = "No import lookup unless import_existing is true"
  }
}

# state_migration: the 2.x keys of the records whose key changed, passed through
run "state_migration" {
  command = plan

  variables {
    records = { "WEB" = { A = [{ content = "192.0.2.2" }] }, "app" = { A = [{ content = "192.0.2.3" }] } }
  }

  assert {
    condition     = output.state_migration == { "WEB A 192.0.2.2" = "web A 192.0.2.2" } && module.v5.state_migration == output.state_migration
    error_message = "The keys of the records written in another form must be mapped from their 2.x keys"
  }
}

run "records_are_sensitive" {
  command = plan

  assert {
    condition     = issensitive(output.records) && !issensitive(output.record_metadata) && output.records["app TXT spf"].name == "app.example.com"
    error_message = "records must be sensitive and have the fully qualified name, record_metadata must not be sensitive"
  }
}

run "unknown_attribute" {
  command = plan

  variables {
    records = { "app" = { A = [{ content = "192.0.2.1", proxid = true }] } }
  }

  expect_failures = [var.records]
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

run "unicode_zone_name" {
  command = plan

  variables {
    zone_name = "münchen.de"
  }

  expect_failures = [var.zone_name]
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

# A module call may pass optional inputs through as null; null means the default
run "null_defaults" {
  command = plan

  variables {
    default_ttl     = null
    default_proxied = null
    default_tags    = null
  }

  assert {
    condition     = length(output.record_names) == 3
    error_message = "null defaults are passed to the v5 wrapper as the defaults"
  }
}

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

# A smoke test: in an empty mocked zone the output is [] either way, and the internals
# of module.v5 cannot be referenced here. That every input reaches module.v5 and every
# output comes from it is checked by scripts/check-sync.sh
run "report_unmanaged_passed_to_the_wrapper" {
  command = plan

  variables {
    report_unmanaged = true
  }

  assert {
    condition     = output.unmanaged_records == []
    error_message = "report_unmanaged reaches the v5 wrapper and its output comes back"
  }
}

# The same document as the schema tests, through yamldecode like a dns.yaml
run "yaml_all_types" {
  command = plan

  variables {
    records = yamldecode(file("tests/fixtures/all-types.yaml")).records
  }

  assert {
    condition     = length(output.record_names) == 25
    error_message = "All records of the fixture must be planned"
  }

  assert {
    condition     = one([for k, r in module.v5.records : k if startswith(k, "office LOC")]) != null
    error_message = "The LOC record with an unquoted N must be accepted"
  }
}

run "record_groups" {
  command = plan

  variables {
    record_groups = { web = { defaults = { ttl = 300 }, records = { "web" = { A = [{ content = "192.0.2.1" }] } } } }
  }

  assert {
    condition     = contains(keys(output.records), "web A 192.0.2.1") && length(output.records) == 4
    error_message = "record_groups must be passed to the v5 wrapper"
  }
}

run "unmanaged_inputs_passed_to_the_v5_wrapper" {
  command = plan

  variables {
    unmanaged_policy = "fail"
  }

  expect_failures = [var.unmanaged_policy]
}

# An emptied YAML file decodes to null: it must stop the plan, not delete every record
run "null_records" {
  command = plan

  variables {
    records = null
  }

  expect_failures = [var.records]
}

run "null_record_groups" {
  command = plan

  variables {
    record_groups = null
  }

  expect_failures = [var.record_groups]
}

run "only_groups" {
  command = plan

  variables {
    records       = {}
    record_groups = { web = { records = { "@" = { A = [{ content = "192.0.2.1" }] } } } }
  }

  assert {
    condition     = length(output.record_names) == 1
    error_message = "Records only in groups must be planned"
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
    condition     = toset(keys(module.v5.records)) == toset(["app A web"])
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

# A wrapper that passes an optional input through gives null: the default applies
run "import_existing_null" {
  command = plan

  variables {
    import_existing = null
  }

  assert {
    condition     = output.import_ids == {} && output.import_duplicates == {}
    error_message = "import_existing = null must be taken as false"
  }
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

run "unmanaged_ignore_with_a_misspelled_attribute" {
  command = plan

  variables {
    unmanaged_ignore = [{ name_regexp = "^_acme-challenge[.]", types = ["TXT"] }]
  }

  expect_failures = [var.unmanaged_ignore]
}
