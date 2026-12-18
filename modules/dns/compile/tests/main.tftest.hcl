# The compile module runs the checks of the wrappers (the same inputs, see
# scripts/check-sync.sh, and the same modules/dns/prepare and modules/dns/records) and
# returns the records without a provider.

variables {
  zone_name = "example.com"
  records = {
    "@"    = { MX = [{ content = "mx.example.com", priority = 10 }], A = [{ content = "192.0.2.1", proxied = true }] }
    "mail" = { A = [{ content = "192.0.2.2" }] }
  }
  record_groups = {
    web = { defaults = { ttl = 300 }, records = { "www" = { CNAME = [{ content = "@" }] } } }
  }
}

run "records" {
  command = plan

  assert {
    condition     = toset(keys(output.records)) == toset(["@ MX mx.example.com", "@ A 192.0.2.1", "mail A 192.0.2.2", "www CNAME"])
    error_message = "Records and grouped records must be returned by their keys"
  }

  assert {
    condition     = output.records["www CNAME"].ttl == 300 && output.records["www CNAME"].fqdn == "www.example.com"
    error_message = "Group defaults and fully qualified names must be applied"
  }

  assert {
    condition     = output.records["@ A 192.0.2.1"].ttl == 1 && output.records["mail A 192.0.2.2"].ttl == 3600
    error_message = "Proxied records get TTL 1, like in the wrappers"
  }

  # The kind of assertion a user's test can make about a zone
  assert {
    condition     = length([for r in output.records : r if r.type == "MX"]) > 0 && !anytrue([for r in output.records : r.proxied if r.fqdn == "mail.example.com"])
    error_message = "The zone must keep its MX records, and the mail host must not be proxied"
  }
}

run "unknown_attribute" {
  command = plan

  variables {
    records = { "@" = { A = [{ content = "192.0.2.1", proxid = true }] } }
  }

  expect_failures = [var.records]
}

run "boolean_text" {
  command = plan

  variables {
    records = { "@" = { TXT = [{ content = false }] } }
  }

  expect_failures = [var.records]
}

run "zone_name_required_in_punycode" {
  command = plan

  variables {
    zone_name = "münchen.de"
  }

  expect_failures = [var.zone_name]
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
    require_keys  = ["A"]
    records       = { "app" = { A = [{ content = "192.0.2.9", key = "web" }] } }
    record_groups = {}
  }

  assert {
    condition     = toset(keys(output.records)) == toset(["app A web"])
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

# Tags of a grouped record that are not a list fail like in records, instead of being dropped
run "string_tags_of_a_grouped_record" {
  command = plan

  variables {
    record_groups = { web = { records = { "app" = { A = [{ content = "192.0.2.1", tags = "team:web" }] } } } }
  }

  expect_failures = [var.record_groups]
}

# The precondition of the resources of the v5 wrapper, without a provider
run "private_routing_without_proxied" {
  command = plan

  variables {
    records       = { "app" = { A = [{ content = "192.0.2.1", private_routing = true }] } }
    record_groups = {}
  }

  expect_failures = [output.records]
}

run "private_routing_with_proxied" {
  command = plan

  variables {
    records = {
      "app" = { A = [{ content = "192.0.2.1", private_routing = true, proxied = true }] }
      # proxied as in the zone, which compile does not read
      "api" = { A = [{ content = "192.0.2.2", private_routing = true, ignore_changes = ["proxied"] }] }
    }
    record_groups = {}
  }

  assert {
    condition     = output.records["app A 192.0.2.1"].private_routing && output.records["api A 192.0.2.2"].private_routing
    error_message = "private_routing on a proxied record, or with proxied from the zone, must pass"
  }
}

# owned_names is not typed: a misspelled attribute must not leave the whole zone
run "owned_names_with_a_misspelled_attribute" {
  command = plan

  variables {
    owned_names = { includes = ["apps"] }
  }

  expect_failures = [var.owned_names]
}
