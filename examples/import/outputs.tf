# The IDs only: the keys of import_ids and import_duplicates are record keys, which hold
# the value of a record without a key (the origin address of a proxied record)
output "import_ids" {
  description = "Import IDs of the records found in the zone and imported"
  value       = sort(values(module.dns.import_ids))
}

output "import_duplicates" {
  description = "Cloudflare IDs of the records that cannot be imported unambiguously (the plan stops while there are any)"
  value       = sort(distinct(flatten(values(module.dns.import_duplicates))))
}
