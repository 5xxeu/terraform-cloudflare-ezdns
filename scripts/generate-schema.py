#!/usr/bin/env python3
"""Generates schema/records.schema.json, a JSON Schema for records written in YAML
or JSON (e.g. a dns.yaml passed through yamldecode), for completion and validation
in editors.

The data fields of structured records are read from the validation of the records
module, and the record attributes are checked against its typed records, so the
schema cannot drift from the module."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE = ROOT / "modules/dns/records/variables.tf"
OUT = ROOT / "schema/records.schema.json"

LABEL = r"[A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"
NAME = rf"(\*|{LABEL})(\.{LABEL})*"


def hostname(description, *special):
    """A DNS name like the module checks it: labels, at most 253 characters without the
    trailing dot, not an IPv4 address; special values (\"@\", \".\") are allowed as well."""
    name = {
        "pattern": rf"^{LABEL}(\.{LABEL})*\.?$",
        "not": {"pattern": r"^([0-9]{1,3}\.){3}[0-9]{1,3}\.?$"},
        "anyOf": [{"maxLength": 253}, {"maxLength": 254, "pattern": r"\.$"}],
    }
    return {"description": description, "type": "string", "anyOf": [{"enum": list(special)}, name] if special else [name]}


# Data fields that hold a hostname, checked like CNAME targets; "." is the root
DATA_HOSTNAMES = {("SRV", "target"), ("HTTPS", "target"), ("SVCB", "target"), ("NAPTR", "replacement")}

# Data fields with numeric values; Terraform also accepts them as strings
NUMERIC = {
    "priority", "weight", "port", "usage", "selector", "matching_type", "algorithm", "type",
    "key_tag", "digest_type", "protocol", "order", "preference", "lat_degrees", "lat_minutes",
    "lat_seconds", "long_degrees", "long_minutes", "long_seconds", "altitude", "size",
    "precision_horz", "precision_vert",
}
ENUMS = {"lat_direction": ["N", "S"], "long_direction": ["E", "W"]}


def core_text():
    return CORE.read_text()


def data_fields():
    """Returns ({type: allowed fields}, {type: required fields}) from the core validation."""
    text = core_text()

    def parse(marker):
        start = text.index(marker) + len(marker)
        block = text[start:text.index("}, kind, [])", start)]
        fields = {}
        for name, values in re.findall(r"([A-Z]+)\s*=\s*\[([^\]]*)\]", block):
            fields[name] = re.findall(r'"([a-z_0-9]+)"', values)
        return fields

    allowed = parse("[for field in setsubtract(keys(coalesce(rec.data, {})), lookup({")
    required = parse("[for field in setsubtract(lookup({")
    return allowed, required


def data_ranges():
    """Returns {type: {field: (minimum, maximum, whole)}} from the range validation of the
    records module."""
    text = core_text()
    marker = "for field, range in lookup({"
    start = text.index(marker) + len(marker)
    block = text[start:text.index("}, kind, {})", start)]
    ranges = {}
    for record_type, body in re.findall(r"([A-Z]+)\s*=\s*\{([^}]*)\}", block):
        ranges[record_type] = {
            field: (float(low), float(high), whole == "true")
            for field, low, high, whole in re.findall(r"([a-z_]+)\s*=\s*\[(-?[0-9.]+),\s*(-?[0-9.]+),\s*(true|false)\]", body)
        }
    return ranges


def number(value):
    return int(value) if value.is_integer() else value


def core_attributes(indent):
    """Attributes of the typed records of the module, except source, which the wrappers
    set for grouped records (not an input)."""
    block = re.search(r'variable "records" \{.*?\n\}', core_text(), re.S).group(0)
    return sorted(a for a in re.findall(rf"^ {{{indent}}}([a-z0-9_]+) +=.*optional\(", block, re.M) if a != "source")


def nullable(prop):
    """An optional attribute or data field may be null, as the module takes null as not
    set (an object with optional attributes in YAML or HCL gives null for the left out ones)."""
    rest = {k: v for k, v in prop.items() if k != "description"}
    return {**({"description": prop["description"]} if "description" in prop else {}), "anyOf": [rest, {"type": "null"}]}


# A number written as a string, in the forms tonumber reads ("5060", "+5060", "5060.",
# ".5", "5.06e3"; not with spaces, hex digits or underscores)
NUMERIC_STRING = {"type": "string", "pattern": r"^[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?$"}


def number_or_string():
    return {"anyOf": [{"type": "number"}, NUMERIC_STRING]}


def schema():
    allowed, required = data_fields()
    ranges = data_ranges()

    def numeric(record_type, field):
        """A number or a string (Terraform accepts both); numbers in the range of the
        module, a whole number where it requires one."""
        if field not in ranges.get(record_type, {}):
            return number_or_string()
        low, high, whole = ranges[record_type][field]
        bounds = {"minimum": number(low), "maximum": number(high), **({"multipleOf": 1} if whole else {})}
        return {"anyOf": [{"type": "number", **bounds}, NUMERIC_STRING]}

    common = {
        "ttl": {
            "description": "TTL in seconds, 1 for automatic (default: default_ttl)",
            "anyOf": [{"const": 1}, {"type": "integer", "minimum": 30, "maximum": 86400}],
        },
        "key": {
            "description": "Stable key instead of the value in the record key, so changing the value updates the record in place",
            "type": "string", "pattern": r"^\S+$",
        },
        "comment": {"description": "Comment shown in the Cloudflare dashboard (default: default_comment)", "type": "string"},
        "tags": {"description": "Tags, added to default_tags", "type": "array", "items": {"type": "string"}},
        "settings": {
            "description": "Record settings (provider v5 only)",
            "type": "object",
            "additionalProperties": False,
            "properties": {
                # optional(bool) in the module, so null too
                "flatten_cname": nullable({"type": "boolean"}),
                "ipv4_only": nullable({"type": "boolean"}),
                "ipv6_only": nullable({"type": "boolean"}),
            },
        },
        "ignore_changes": {
            "description": "Attributes taken from the record in the zone instead of the configuration, for values changed outside Terraform (provider v5 only; the record is found by name and type)",
            "type": "array",
            "uniqueItems": True,
            "items": {"enum": ["content", "ttl", "proxied", "comment", "tags"]},
        },
    }
    proxied = {
        "proxied": {"description": "Proxied by Cloudflare (default: default_proxied)", "type": "boolean"},
    }
    # Cloudflare routes privately only to the origin of a proxied A or AAAA record
    address = {
        **proxied,
        "private_routing": {"description": "Private network routing to the origin of a proxied record (provider v5 only)", "type": "boolean"},
    }

    def record(properties, required_fields, description):
        return {
            "description": description,
            "type": "object",
            "additionalProperties": False,
            "required": required_fields,
            "properties": {
                name: prop if name in required_fields else nullable(prop)
                for name, prop in {**common, **properties}.items()
            },
        }

    types = {
        "A": record({**address, "content": {"description": "IPv4 address", "type": "string", "format": "ipv4", "pattern": r"^(0|[1-9][0-9]{0,2})(\.(0|[1-9][0-9]{0,2})){3}$"}}, ["content"], "A record"),
        "AAAA": record({**address, "content": {"description": "IPv6 address", "type": "string", "format": "ipv6"}}, ["content"], "AAAA record"),
        "CNAME": record({**proxied, "content": hostname("Target hostname, @ for the zone apex", "@")}, ["content"], "CNAME record"),
        "ALIASES": record(
            {**proxied, "name": {"description": "Name of a CNAME pointing to this name", "type": "string", "pattern": f"^{NAME}$"}},
            ["name"], "CNAMEs pointing to this name (or to the prefixed name)",
        ),
        "NS": record({"content": hostname("Name server hostname", "@")}, ["content"], "NS record"),
        "PTR": record({"content": hostname("Hostname", "@")}, ["content"], "PTR record"),
        "TXT": record({"content": {"description": "Text value", "type": "string", "minLength": 1, "maxLength": 2048}}, ["content"], "TXT record"),
        "OPENPGPKEY": record({"content": {"description": "Public key", "type": "string", "minLength": 1}}, ["content"], "OPENPGPKEY record (provider v5 only)"),
        "MX": {
            **record(
                {"content": hostname("Mail server hostname, . for a null MX (RFC 7505)", "@", "."), "priority": {"description": "Priority, lower is preferred (0 for a null MX)", "type": "integer", "minimum": 0, "maximum": 65535}},
                ["content", "priority"], "MX record",
            ),
            # A null MX (RFC 7505) has preference 0
            "if": {"properties": {"content": {"const": "."}}, "required": ["content"]},
            "then": {"properties": {"priority": {"const": 0}}},
        },
        "CAA": record(
            {
                "content": {"description": "Value, e.g. letsencrypt.org", "type": "string", "minLength": 1},
                "tag": {"description": "Property", "enum": ["issue", "issuewild", "iodef"]},
                "flags": {"description": "Flags (default: 0)", "type": "integer", "minimum": 0, "maximum": 255},
            },
            ["content", "tag"], "CAA record",
        ),
    }
    for record_type, fields in sorted(allowed.items()):
        data = {
            "description": f"{record_type} fields",
            "type": "object",
            "additionalProperties": False,
            "required": required.get(record_type, []),
            "properties": {
                field: ENUMS.get(field) and {"enum": ENUMS[field]}
                or ((record_type, field) in DATA_HOSTNAMES and hostname("Hostname, . for none", "."))
                or (numeric(record_type, field) if field in NUMERIC and not (record_type == "NAPTR" and field == "flags") else {"type": "string"})
                for field in fields
            },
        }
        if record_type == "DNSKEY":
            data["properties"]["flags"] = numeric(record_type, "flags")
        data["properties"] = {
            field: prop if field in data["required"] else nullable(prop)
            for field, prop in data["properties"].items()
        }
        properties = {"data": data}
        required_fields = ["data"]
        if record_type == "URI":
            properties["priority"] = {"description": "Priority, lower is preferred", "type": "integer", "minimum": 0, "maximum": 65535}
            required_fields.append("priority")
        types[record_type] = record(properties, required_fields, f"{record_type} record")

    # The schema must describe exactly the attributes of the typed records of the module
    attributes = sorted({a for t in types.values() for a in t["properties"]})
    if attributes != core_attributes(10):
        sys.exit(f"Record attributes {attributes} differ from the module: {core_attributes(10)}")
    if sorted(common["settings"]["properties"]) != core_attributes(12):
        sys.exit("Settings attributes differ from the module")

    record_types = {
        rf"^({NAME}\.)?{name}$": {"type": "array", "items": {"$ref": f"#/definitions/{name}"}}
        for name in sorted(types)
    }
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "$id": "https://raw.githubusercontent.com/5xxeu/terraform-cloudflare-ezdns/main/schema/records.schema.json",
        "title": "ezdns records",
        "description": "DNS records of the ezdns Terraform module: a document with a records key, as passed through yamldecode",
        "type": "object",
        "properties": {"records": {"$ref": "#/definitions/records"}},
        # Other keys are allowed (anchors, notes of the file), but records must be there:
        # a misspelled records key would otherwise pass as a document without records
        "required": ["records"],
        "definitions": {
            "records": {
                "description": "records[NAME][TYPE] = [RECORD, ...]; NAME is a name within the zone (@ for the apex)",
                "type": "object",
                "propertyNames": {"pattern": f"^(@|{NAME})$"},
                "additionalProperties": {
                    "description": "Record types, optionally with a prefix, e.g. _acme-challenge.TXT",
                    "type": "object",
                    "patternProperties": record_types,
                    "additionalProperties": False,
                },
            },
            **types,
        },
    }


if __name__ == "__main__":
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(schema(), indent=2) + "\n")
    print(f"Generated {OUT.relative_to(ROOT)}")
