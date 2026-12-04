# The outputs below leave out the instances of the state that the configuration no longer
# has: terraform console reads the outputs against the state, e.g. one with the keys of
# 2.x before the moved blocks of state_migration are applied

output "record_names" {
  description = "Fully qualified names of all managed records (lower case, from the configuration, so known at plan; one per record)"
  value       = [for key, r in cloudflare_dns_record.record : module.checks.flat_records[key].fqdn if lookup(local.configured_keys, key, false)]
}

output "records" {
  description = "Managed records keyed by their stable identifier: id, zone_id, name (the fully qualified name, lower case, the same as fqdn), fqdn (from the configuration, so known at plan), type, content, ttl, proxied, priority, data (structured records), comment, tags, settings and private_routing, the last five as configured (for a record with ignore_changes, the listed attributes as in the zone), e.g. for monitoring or certificates of these names. Sensitive: content and data of a proxied record show its origin address that Cloudflare hides, and a key without an explicit key holds the value; use record_metadata for values that are not secret, or nonsensitive(...) where you accept that"
  value = {
    for key, r in cloudflare_dns_record.record : key => {
      id              = r.id
      zone_id         = r.zone_id
      name            = module.checks.flat_records[key].fqdn
      fqdn            = module.checks.flat_records[key].fqdn
      type            = r.type
      content         = r.content
      ttl             = r.ttl
      proxied         = r.proxied
      priority        = r.priority
      data            = local.effective_records[key].data
      comment         = local.effective_records[key].comment
      tags            = local.effective_records[key].tags
      settings        = module.checks.flat_records[key].settings
      private_routing = module.checks.flat_records[key].private_routing
    } if lookup(local.configured_keys, key, false)
  }
  sensitive = true
}

output "record_metadata" {
  description = "Managed records without their values, in the order of their keys: id, zone_id, name (the fully qualified name, the same as fqdn), fqdn, type, ttl, proxied, priority, comment and tags (as in records). Unlike records, it holds no content, data or keys, so it does not show the origin address of a proxied record"
  value = [
    for key, r in cloudflare_dns_record.record : {
      id       = r.id
      zone_id  = r.zone_id
      name     = module.checks.flat_records[key].fqdn
      fqdn     = module.checks.flat_records[key].fqdn
      type     = r.type
      ttl      = r.ttl
      proxied  = r.proxied
      priority = r.priority
      comment  = local.effective_records[key].comment
      tags     = local.effective_records[key].tags
    } if lookup(local.configured_keys, key, false)
  ]
}

output "state_migration" {
  description = "Map of the record keys of module versions 2.x to the current keys, for the records whose key changed in 3.0 (a name or a value written in another form), to generate moved blocks. Sensitive: a key without an explicit key holds the value, such as the origin address of a proxied record; read it with nonsensitive(...) in terraform console (docs/upgrading.md)"
  value       = module.records.state_migration
  sensitive   = true
}

output "import_ids" {
  description = "Import IDs (<zone_id>/<record_id>) of records that already exist in the zone, keyed by record key. Empty unless import_existing is true; records with no match are left out, and ambiguous matches stop the plan. The keys are record keys: a key without an explicit key holds the value, such as the origin address of a proxied record, so pass this output through as a root module output only with keys on such records (require_keys)"
  value       = { for key, id in module.records.import_record_ids : key => "${var.zone_id}/${id}" }
}

output "import_duplicates" {
  description = "Cloudflare record IDs of existing records that a configured record cannot be matched to unambiguously, keyed by record key. Empty unless import_existing is true; while there are any, the plan stops with this list. The keys are record keys: a key without an explicit key holds the value, such as the origin address of a proxied record, so pass this output through as a root module output only with keys on such records (require_keys)"
  value       = module.records.import_duplicates
}

output "presumed_previous_records" {
  description = "Existing records without a match taken as the old values of records that get a new value in this apply (left out of unmanaged_records), with id, name and type. The module cannot see the state, so a record added by hand may be among them. Empty unless report_unmanaged is true"
  value       = [for r in module.records.presumed_previous_records : r if var.report_unmanaged]
}

output "matched_records" {
  description = "Existing records that configured records match (by value, or by name and type with ignore_changes), with id, name and type, left out of unmanaged_records. A record of the zone that the state does not hold may be among them, such as a copy of a configured record or one that the plan creates again; tools/plan-guard.py --unmanaged finds those. Empty unless report_unmanaged is true"
  value       = [for r in module.records.matched_records : r if var.report_unmanaged]
}

output "unmanaged_records" {
  description = "Records in the zone that the configuration does not describe (id, name, type, content, priority, data). Empty unless report_unmanaged is true. Sensitive: the content of a proxied record is the origin address that Cloudflare hides"
  value       = [for r in module.records.unmanaged_records : r if var.report_unmanaged]
  sensitive   = true

  # unmanaged_policy = "error": the report stops the plan instead of the warning of
  # check.unmanaged_records (import.tf), with the same list
  precondition {
    condition     = !var.report_unmanaged || var.unmanaged_policy != "error" || length(local.unmanaged_summary) + length(local.ambiguous_summary) == 0
    error_message = join("\n\n", compact([local.unmanaged_message, local.ambiguous_message, "unmanaged_policy is \"error\", so the plan stops."]))
  }
}
