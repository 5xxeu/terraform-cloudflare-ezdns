output "records" {
  description = "Records of the fixture: 20 of the 21 record types (not DNSKEY) and ALIASES"
  value = {
    (local.p) = {
      A = [{ content = var.a_value }, { content = "192.0.2.11", ttl = 600 }]
      # Not in the canonical form (2001:db8::10, ::ffff:192.0.2.10), which Cloudflare
      # stores: no drift and a match on import show that the module sends and compares
      # the canonical form
      AAAA          = [{ content = "2001:0DB8:0:0:0:0:0:10" }, { content = "::FFFF:C000:20A" }]
      TXT           = [{ content = "v=spf1 -all" }, { key = "rotating", content = var.txt_value }]
      MX            = [{ content = "mx.${local.z}", priority = 10 }]
      CAA           = [{ content = "letsencrypt.org", tag = "issue" }]
      "_dmarc.TXT"  = [{ content = "v=DMARC1; p=none" }]
      ALIASES       = [{ name = "alias.${local.p}" }]
      "www.ALIASES" = [{ name = "inline.${local.p}" }]
    }
    "proxied.${local.p}" = { CNAME = [{ content = "example.com", proxied = true }] }
    # "@" as a target is sent as the zone name: no drift, and the import matches it
    "apex.${local.p}" = { CNAME = [{ content = "@" }] }
    "mail.${local.p}" = { MX = [{ content = "@", priority = 10 }] }
    # Its content is changed outside Terraform by run.sh: the plan stays empty, and the
    # import scenario adopts it by name and type
    "acme.${local.p}" = { TXT = [{ key = "acme", content = "init", ignore_changes = ["content"] }] }
    # Its priority and port are changed outside Terraform: data and the top-level
    # priority of SRV are taken from the zone together
    "_xmpp._tcp.${local.p}" = {
      SRV = [{ key = "xmpp", data = { priority = 10, weight = 5, port = 5269, target = "xmpp.${local.z}" }, ignore_changes = ["content"] }]
    }
    "_sip._tcp.${local.p}" = {
      SRV = [{ data = { priority = 10, weight = 5, port = 5060, target = "sip.${local.z}" } }]
    }
    "_ftp._tcp.${local.p}" = {
      URI = [{ priority = 10, data = { weight = 1, target = "ftp://ftp.example.com/" } }]
    }
    "svc.${local.p}" = {
      HTTPS = [{ data = { priority = 1, target = ".", value = "alpn=\"h2\"" } }]
      SVCB  = [{ data = { priority = 1, target = "svc.example.com", value = "port=\"8443\"" } }]
    }
    # Service parameters as fields: Cloudflare must store the value the module writes,
    # or the second plan and the import of this record fail
    "svc2.${local.p}" = {
      HTTPS = [{ data = { priority = 1, target = ".", alpn = "h3,h2", port = 443, ipv4hint = "192.0.2.1,192.0.2.2", ipv6hint = "2001:db8::1" } }]
    }
    "_25._tcp.${local.p}" = {
      TLSA = [{ data = { usage = 3, selector = 1, matching_type = 1, certificate = "0000000000000000000000000000000000000000000000000000000000000001" } }]
    }
    "ssh.${local.p}" = {
      SSHFP = [{ data = { algorithm = 4, type = 2, fingerprint = "0000000000000000000000000000000000000000000000000000000000000002" } }]
    }
    "naptr.${local.p}" = {
      NAPTR = [{ data = { order = 100, preference = 10, flags = "U", service = "E2U+sip", regex = "!^.*$!sip:info@example.com!", replacement = "." } }]
    }
    "loc.${local.p}" = {
      LOC = [{ data = { lat_degrees = 59, lat_minutes = 26, lat_seconds = 14, lat_direction = "N", long_degrees = 24, long_minutes = 44, long_seconds = 43, long_direction = "E", altitude = 30, size = 1, precision_horz = 10, precision_vert = 10 } }]
    }
    # A delegated name: NS takes no other type on its name except DS, and Cloudflare
    # accepts the DS only once the NS exists (error 9210), so run.sh adds it in a second
    # apply. Hex values are digits only, so the case Cloudflare stores them in does not
    # matter. DNSKEY is not here: Cloudflare accepts it only at the zone apex
    "deleg.${local.p}" = {
      NS = [{ content = "ns1.example.com" }]
      DS = var.with_ds ? [{ data = { key_tag = 12345, algorithm = 13, digest_type = 2, digest = "0000000000000000000000000000000000000000000000000000000000000003" } }] : []
    }
    "ptr.${local.p}" = { PTR = [{ content = "host.example.com" }] }
    "cert.${local.p}" = {
      CERT = [{ data = { type = 1, key_tag = 0, algorithm = 0, certificate = "ZXpkbnMgZTJlIGNlcnRpZmljYXRl" } }]
    }
    # The first label is the SHA-224 of the local part "e2e" (RFC 7929, RFC 8162).
    # Cloudflare checks that the content is an OpenPGP key: this one is the public key
    # of a throwaway Ed25519 key of "e2e@example.com" (the private key was not kept)
    "0cf16565a6b9d72f5f40bb26bac1f8e2d2f580c83cb6138cc3f49e0a._openpgpkey.${local.p}" = {
      OPENPGPKEY = [{ content = "mDMEazVcdxYJKwYBBAHaRw8BAQdAhBXFG7wHIeZ058JQxWDforBwJ8eweZfXxRiFi8sRYKa0G2V6ZG5zIGUyZSA8ZTJlQGV4YW1wbGUuY29tPoivBBMWCgBXFiEEG/cV87WsvfNfUWZDjnrxLEbhJBUFAms1XHcbFIAAAAAABAAObWFudTIsMi41KzEuMTIsMCwzAhsBBQsJCAcCAiICBhUKCQgLAgQWAgMBAh4HAheAAAoJEI568SxG4SQVayQBAI02pPjHL2GeMAOquJYkVILv2zGI/7HQRuGwgWfdqHiGAQCWsPhRi1i0+FNUha6fDGo61JBqfNVaPaUaNKOo7nn3Dg==" }]
    }
    "0cf16565a6b9d72f5f40bb26bac1f8e2d2f580c83cb6138cc3f49e0a._smimecert.${local.p}" = {
      SMIMEA = [{ data = { usage = 3, selector = 1, matching_type = 1, certificate = "0000000000000000000000000000000000000000000000000000000000000004" } }]
    }
  }
}

output "group_records" {
  description = "Records passed in record_groups, with a TTL default of the group"
  value = {
    "grp.${local.p}" = {
      A   = [{ content = "192.0.2.40" }]
      TXT = [{ content = "group" }]
    }
  }
}
