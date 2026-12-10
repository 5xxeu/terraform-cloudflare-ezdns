output "records" {
  description = "Sensitive (content and data of a proxied record are its origin address). The records as the wrappers would create them, keyed by their record key (the key of the Terraform address): name (as written, relative to the zone), fqdn (the name sent to Cloudflare), type, content, ttl (1 for proxied records), proxied, comment, tags, settings, private_routing, priority and data"
  # Proxied records get TTL 1 (automatic), like in the resources of the wrappers
  value     = { for key, r in module.checks.flat_records : key => merge(r, { ttl = r.proxied ? 1 : r.ttl }) }
  sensitive = true

  # The precondition of the resources of the v5 wrapper: Cloudflare routes privately
  # only to the origin of a proxied record. With ignore_changes = ["proxied"] the v5
  # wrapper takes proxied from the zone, which this module does not read
  precondition {
    condition     = alltrue([for r in module.checks.flat_records : r.private_routing != true || r.proxied || contains(r.ignore_changes, "proxied")])
    error_message = "private_routing needs a proxied record (set proxied = true, or remove private_routing):\n${join("\n", [for r in module.checks.flat_records : "${r.type} ${r.fqdn}" if r.private_routing == true && !r.proxied && !contains(r.ignore_changes, "proxied")])}"
  }
}
