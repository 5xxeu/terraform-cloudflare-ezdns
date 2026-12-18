output "records" {
  description = "Number of managed records"
  value       = length(module.dns.record_names)
}
