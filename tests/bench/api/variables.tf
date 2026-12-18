variable "hosts" {
  description = "Number of hosts, with three records each"
  type        = number
  default     = 1000
}

variable "base_url" {
  description = "Base URL of the imitation of the Cloudflare API"
  type        = string
  default     = "http://127.0.0.1:8787/client/v4"
}

variable "zone_id" {
  description = "Zone ID that the imitation serves"
  type        = string
  default     = "0123456789abcdef0123456789abcdef"
}

variable "lookups" {
  description = "import_existing and report_unmanaged (false: the records are only refreshed)"
  type        = bool
  default     = true
}
