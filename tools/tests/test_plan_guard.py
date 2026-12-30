"""Tests of plan-guard.py with plans in the JSON format of terraform show -json.

    python3 -m unittest discover -s tools/tests
"""

import contextlib
import importlib.util
import io
import json
import pathlib
import tempfile
import unittest
import unittest.mock

spec = importlib.util.spec_from_file_location("plan_guard", pathlib.Path(__file__).parent.parent / "plan-guard.py")
plan_guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plan_guard)


def record(address, actions, before=None, after=None, after_unknown=None, rtype="cloudflare_dns_record"):
    return {
        "address": address,
        "mode": "managed",
        "type": rtype,
        "change": {"actions": actions, "before": before, "after": after, "after_unknown": after_unknown or {}},
    }


def plan(*changes):
    return {"format_version": "1.2", "planned_values": {}, "resource_changes": list(changes)}


MX = {"name": "@", "type": "MX", "content": "mx.example.com", "proxied": False}
WEB = {"name": "web", "type": "A", "content": "192.0.2.1", "proxied": True}
BASE = 'module.dns.module.v5.cloudflare_dns_record.record["{}"]'


def run(p, *argv):
    args = plan_guard.parse_args(["-", *argv])
    return plan_guard.check(p, args)


class PlanGuardTest(unittest.TestCase):
    def test_require_forget_and_import_uses_final_record_once(self):
        old = {**MX, "id": "m", "zone_id": "z"}
        forget = record(BASE.format("@ MX old"), ["forget"], old, None)
        for importing in ({"id": "z/m"}, {"identity": {"zone_id": "z", "id": "m"}}):
            for name in ("@", "new"):
                new = record(BASE.format(name + " MX new"), ["update"], old, {**old, "name": name, "priority": 20})
                new["change"]["importing"] = importing
                for changes in ((forget, new), (new, forget)):
                    p = plan(*changes)
                    self.assertEqual(run(p, "--zone", "example.com", "--require", name + ":MX"), [])
                    self.assertTrue(run(p, "--zone", "example.com", "--require", "@:MX:2" if name == "@" else "@:MX"))

    def test_require_reimport_out_of_scope_does_not_keep_stale_name(self):
        old = {**MX, "id": "m", "zone_id": "z"}
        forget = record(BASE.format("@ MX old"), ["forget"], old, None)
        new = record("module.other.cloudflare_dns_record.new", ["update"], old, {**old, "name": "new"})
        new["change"]["importing"] = {"id": "z/m"}
        self.assertTrue(run(plan(forget, new), "--module", "module.dns", "--zone", "example.com", "--require", "@:MX"))

    def test_reimport_protects_the_old_module_proxy(self):
        old = {**WEB, "id": "m", "zone_id": "z"}
        forget = record(BASE.format("app A old"), ["forget"], old, None)
        new = record("module.other.cloudflare_dns_record.new", ["update"], old, {**old, "proxied": False})
        new["change"]["importing"] = {"id": "z/m"}
        self.assertIn("turns off the proxy", run(plan(new, forget), "--module", "module.dns")[0])

    def test_create_and_forget_keeps_old_name_in_both_orders(self):
        for actions in (["forget", "create"], ["create", "forget"]):
            p = plan(record(BASE.format("app"), actions, WEB, {**WEB, "name": "other", "content": "192.0.2.2"}))
            self.assertEqual(run(p, "--zone", "example.com", "--require", "web:A", "--require", "other:A"), [])

    def test_literal_dns_wildcard_exempts_only_that_address(self):
        star = record(BASE.format("* A web"), ["delete"], {**WEB, "name": "*"}, None)
        other = record(BASE.format("app A web"), ["delete"], {**WEB, "name": "app"}, None)
        p = plan(star, other)
        problems = run(p, "--allow-exact", star["address"])
        self.assertEqual(problems[1:], ["  " + other["address"]])
        self.assertEqual(run(p, "--allow", star["address"]), [])

    def test_no_changes_pass(self):
        p = plan(record(BASE.format("@ MX mx.example.com"), ["no-op"], MX, MX))
        self.assertEqual(run(p, "--zone", "example.com", "--require", "@:MX"), [])

    def test_delete_fails(self):
        p = plan(record(BASE.format("@ MX mx.example.com"), ["delete"], MX, None))
        problems = run(p)
        self.assertIn("deletes 1 records", problems[0])

    def test_delete_within_limit_passes(self):
        p = plan(record(BASE.format("@ MX mx.example.com"), ["delete"], MX, None))
        self.assertEqual(run(p, "--max-deletes", "1"), [])

    def test_replacement_fails_in_both_orders(self):
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete", "create"], WEB, WEB),
            record(BASE.format("app A 192.0.2.2"), ["create", "delete"], WEB, WEB),
        )
        problems = run(p)
        self.assertIn("replaces 2 records", problems[0])

    def test_value_change_without_key_is_a_delete(self):
        # A changed value gives the record a new key: one delete and one create
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], WEB, None),
            record(BASE.format("web A 192.0.2.9"), ["create"], None, {**WEB, "content": "192.0.2.9"}),
        )
        self.assertIn("deletes 1 records", run(p)[0])

    def test_allow_pattern(self):
        p = plan(record(BASE.format("web A 192.0.2.1"), ["delete"], WEB, None))
        self.assertEqual(run(p, "--allow", 'module.dns.*["web A *"]'), [])

    def test_proxy_disable_fails(self):
        p = plan(record(BASE.format("web A 192.0.2.1"), ["update"], WEB, {**WEB, "proxied": False}))
        self.assertIn("turns off the proxy", run(p)[0])
        self.assertEqual(run(p, "--allow-proxy-disable"), [])

    def test_proxy_disable_in_a_replacement_fails(self):
        # Allowing the replacement does not allow the record to come back unproxied
        p = plan(record(BASE.format("web A 192.0.2.1"), ["delete", "create"], WEB, {**WEB, "proxied": False}))
        problems = run(p, "--max-replacements", "1")
        self.assertIn("turns off the proxy", problems[0])

    def test_proxy_disable_through_a_new_key_fails(self):
        # A changed value without a key: the proxied record is deleted, an unproxied one
        # is created on the same name
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z", "name": "web.example.com"}, None),
            record(BASE.format("web A 192.0.2.9"), ["create"], None, {**WEB, "zone_id": "z", "content": "192.0.2.9", "proxied": False}),
        )
        problems = run(p, "--max-deletes", "1")
        self.assertIn("turns off the proxy", problems[0])
        self.assertIn("192.0.2.9", problems[1])
        self.assertEqual(run(p, "--max-deletes", "1", "--allow-proxy-disable"), [])

    def test_proxy_disable_through_another_type_fails(self):
        # A proxied CNAME deleted, an unproxied A created on the same name
        cname = {"name": "web", "type": "CNAME", "content": "lb.example.net", "proxied": True, "zone_id": "z"}
        p = plan(
            record(BASE.format("web CNAME"), ["delete"], cname, None),
            record(BASE.format("web A 192.0.2.9"), ["create"], None, {**WEB, "zone_id": "z", "content": "192.0.2.9", "proxied": False}),
        )
        self.assertIn("turns off the proxy", run(p, "--max-deletes", "1")[0])

    def test_allowed_delete_does_not_allow_an_unproxied_successor(self):
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web A 192.0.2.9"), ["create"], None, {**WEB, "zone_id": "z", "content": "192.0.2.9", "proxied": False}),
        )
        problems = run(p, "--allow", BASE.format("web A 192.0.2.1"))
        self.assertIn("turns off the proxy", problems[0])

    def test_unknown_zone_of_an_unproxied_successor_fails(self):
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web A 192.0.2.9"), ["create"], None, {**WEB, "content": "192.0.2.9", "proxied": False}, {"zone_id": True}),
        )
        self.assertIn("turns off the proxy", run(p, "--max-deletes", "1")[0])

    def test_unproxied_record_moved_onto_the_name_fails(self):
        # An existing unproxied record renamed by an update onto the name of a deleted proxied one
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("old A 192.0.2.9"), ["update"], {**WEB, "zone_id": "z", "name": "old", "proxied": False},
                   {**WEB, "zone_id": "z", "content": "192.0.2.9", "proxied": False}),
        )
        self.assertIn("turns off the proxy", run(p, "--max-deletes", "1")[0])

    def test_unproxied_record_left_without_proxied_neighbours_fails(self):
        # While a proxied A was on the name, Cloudflare answered for the whole name; without
        # it the unproxied AAAA (unchanged, no-op) publishes its address
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web AAAA 2001:db8::1"), ["no-op"], aaaa, aaaa),
        )
        self.assertIn("turns off the proxy", run(p, "--max-deletes", "1")[0])

    def test_allowed_proxy_disable_does_not_allow_the_neighbours(self):
        # The proxy of the A is turned off and allowed by --allow; the unchanged unproxied
        # AAAA of the name is published with it
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["update"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z", "proxied": False}),
            record(BASE.format("web AAAA 2001:db8::1"), ["no-op"], aaaa, aaaa),
        )
        problems = run(p, "--allow", BASE.format("web A 192.0.2.1"))
        self.assertIn("turns off the proxy", problems[0])
        self.assertIn("AAAA", problems[1])

    def test_new_proxied_record_does_not_hide_the_name_during_the_apply(self):
        # The old A may be deleted before the new one is created: the AAAA is unhidden then
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web A 192.0.2.2"), ["create"], None, {**WEB, "zone_id": "z", "content": "192.0.2.2"}),
            record(BASE.format("web AAAA 2001:db8::1"), ["no-op"], aaaa, aaaa),
        )
        self.assertIn("turns off the proxy", run(p, "--max-deletes", "1")[0])

    def test_unproxied_address_of_a_proxied_name_published_elsewhere_fails(self):
        # One proxied A hides every A and AAAA of its name: the unproxied neighbour's
        # address is hidden too, and an unproxied record or a hint elsewhere publishes it
        web = {**WEB, "zone_id": "z"}
        for neighbour in ({**web, "content": "192.0.2.2", "proxied": False},
                          {**web, "type": "AAAA", "content": "2001:db8::2", "proxied": False}):
            keep = (record(BASE.format("web A 192.0.2.1"), ["no-op"], web, web),
                    record(BASE.format("web neighbour"), ["no-op"], neighbour, neighbour))
            files = {**neighbour, "name": "files"}
            hint = {"name": "files", "type": "HTTPS", "zone_id": "z", "proxied": False,
                    "data": {"priority": 1, "target": ".", "value": f'ipv4hint="{neighbour["content"]}"'}}
            for new in (files, hint):
                p = plan(*keep, record(BASE.format("files new"), ["create"], None, new))
                self.assertTrue(run(p, "--zone", "example.com"), (neighbour["type"], new["type"]))
            # The same name in another module: still hidden
            other = (record('module.other.cloudflare_dns_record.web', ["no-op"], web, web), keep[1])
            p = plan(*other, record(BASE.format("files new"), ["create"], None, files))
            self.assertTrue(run(p, "--zone", "example.com", "--module", "module.dns"))

    def test_v4_record_written_with_value(self):
        # A cloudflare_record of provider 4.x written with value has an empty content
        v4 = 'module.dns.cloudflare_record.record["{}"]'
        web = {**WEB, "zone_id": "z", "content": "", "value": "192.0.2.1"}
        files = {"name": "files", "type": "A", "zone_id": "z", "proxied": False, "content": "", "value": "192.0.2.1"}
        keep = record(v4.format("web"), ["no-op"], web, web, rtype="cloudflare_record")
        p = plan(keep, record(v4.format("files"), ["create"], None, files, rtype="cloudflare_record"))
        self.assertTrue(run(p, "--zone", "example.com"))
        # Another address is not hidden: the empty contents are not one value
        p = plan(keep, record(v4.format("files"), ["create"], None, {**files, "value": "192.0.2.2"}, rtype="cloudflare_record"))
        self.assertEqual(run(p, "--zone", "example.com"), [])
        # The proxy turned off on a value-only record, also when the plan moves it to content
        for after in ({**web, "proxied": False}, {**web, "proxied": False, "content": "192.0.2.1", "value": None}):
            p = plan(record(v4.format("web"), ["update"], web, after, rtype="cloudflare_record"))
            self.assertIn("turns off the proxy", run(p, "--zone", "example.com", "--max-deletes", "1")[0])
        # A value known only after apply is unknown content
        p = plan(keep, record(v4.format("files"), ["create"], None, {**files, "value": None}, {"value": True}, rtype="cloudflare_record"))
        self.assertTrue(run(p, "--zone", "example.com"))

    def test_unproxied_record_on_a_proxied_name_passes(self):
        # A new unproxied A on a name that keeps its proxied A is proxied by Cloudflare too
        web = {**WEB, "zone_id": "z"}
        new = {**web, "content": "192.0.2.2", "proxied": False}
        p = plan(record(BASE.format("web A 192.0.2.1"), ["no-op"], web, web),
                 record(BASE.format("web A 192.0.2.2"), ["create"], None, new))
        self.assertEqual(run(p, "--zone", "example.com"), [])
        # Unless the proxied A is new as well: it may be created after the unproxied one
        p = plan(record(BASE.format("web A 192.0.2.1"), ["create"], None, web),
                 record(BASE.format("web A 192.0.2.2"), ["create"], None, new))
        self.assertTrue(run(p, "--zone", "example.com"))

    def test_neighbours_outside_the_module_are_checked(self):
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        p = plan(
            record('module.web.cloudflare_dns_record.record["web A 192.0.2.1"]', ["delete"], {**WEB, "zone_id": "z"}, None),
            record('module.ipv6.cloudflare_dns_record.record["web AAAA 2001:db8::1"]', ["no-op"], aaaa, aaaa),
        )
        problems = run(p, "--module", "module.web", "--max-deletes", "1")
        self.assertIn("turns off the proxy", problems[0])
        self.assertIn("module.ipv6", problems[1])
        # The other module alone: its records are checked against the names of the first
        self.assertIn("turns off the proxy", run(p, "--module", "module.ipv6")[0])

    def test_record_moved_out_of_the_module_is_checked(self):
        rc = record('module.other.cloudflare_dns_record.record["web A 192.0.2.1"]', ["update"], WEB, {**WEB, "proxied": False})
        rc["previous_address"] = 'module.dns.cloudflare_dns_record.record["web A 192.0.2.1"]'
        self.assertIn("turns off the proxy", run(plan(rc), "--module", "module.dns")[0])
        rc["change"]["actions"] = ["delete", "create"]
        problems = run(plan(rc), "--module", "module.dns")
        self.assertIn("replaces 1 records", problems[0])
        self.assertIn("turns off the proxy", problems[2])

    def test_zone_qualifies_only_the_names_of_its_zone(self):
        # --zone example.com is the zone of --zone-id primary; in zone "other" (other.com)
        # the name web.other.com is the name web, so the unproxied web there is a successor
        p = plan(
            record(BASE.format("web.other.com A 192.0.2.1"), ["delete"], {**WEB, "name": "web.other.com", "zone_id": "other"}, None),
            record(BASE.format("web A 192.0.2.9"), ["create"], None, {**WEB, "zone_id": "other", "content": "192.0.2.9", "proxied": False}),
            record(BASE.format("@ MX mx.example.com"), ["no-op"], {**MX, "zone_id": "primary"}, {**MX, "zone_id": "primary"}),
        )
        problems = run(p, "--zone", "example.com", "--zone-id", "primary", "--require", "@:MX", "--max-deletes", "1")
        self.assertIn("turns off the proxy", problems[0])
        # Without --zone-id the plan has several zones, so --zone is not applied either
        self.assertIn("turns off the proxy", run(p, "--zone", "example.com", "--max-deletes", "1")[0])

    def test_require_with_zones_known_only_after_apply_fails(self):
        # Two new zones: both zone IDs are unknown, the MX may be in the other zone
        p = plan(
            record(BASE.format("@ A 192.0.2.1"), ["create"], None, {**WEB, "name": "@", "proxied": False}, {"zone_id": True}),
            record(BASE.format("@ MX mx.example.com"), ["create"], None, MX, {"zone_id": True}),
        )
        self.assertIn("known only after apply", run(p, "--zone", "example.com", "--require", "@:MX")[0])

    def test_records_outside_the_module_on_other_names_pass(self):
        other = {"name": "api", "type": "A", "content": "192.0.2.5", "proxied": False, "zone_id": "z"}
        p = plan(
            record('module.web.cloudflare_dns_record.record["web A 192.0.2.1"]', ["delete"], {**WEB, "zone_id": "z"}, None),
            record('module.api.cloudflare_dns_record.record["api A 192.0.2.5"]', ["no-op"], other, other),
        )
        self.assertEqual(run(p, "--module", "module.web", "--max-deletes", "1", "--zone", "example.com"), [])

    def test_replacement_of_a_proxied_record_unhides_the_name(self):
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        a = {**WEB, "zone_id": "z"}
        p = plan(
            record('module.web.cloudflare_dns_record.record["web A 192.0.2.1"]', ["delete", "create"], a, {**a, "ttl": 300}),
            record('module.ipv6.cloudflare_dns_record.record["web AAAA 2001:db8::1"]', ["no-op"], aaaa, aaaa),
        )
        self.assertIn("turns off the proxy", run(p, "--max-replacements", "1")[0])
        self.assertIn("turns off the proxy", run(p, "--module", "module.ipv6")[0])
        # create_before_destroy: the new record exists before the old one is deleted
        p["resource_changes"][0]["change"]["actions"] = ["create", "delete"]
        self.assertEqual(run(p, "--max-replacements", "1"), [])

    def test_unproxied_record_deleted_with_the_proxied_one_fails(self):
        # The order of the deletes is not known: the A may go first, the AAAA is then
        # published until it is deleted too (or for good if its delete fails)
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web AAAA 2001:db8::1"), ["delete"], aaaa, None),
        )
        problems = run(p, "--max-deletes", "2")
        self.assertIn("turns off the proxy", problems[0])
        self.assertIn("AAAA", problems[1])
        # Moved away instead of deleted: the same
        p["resource_changes"][1]["change"].update(actions=["update"], after={**aaaa, "name": "old"})
        self.assertIn("turns off the proxy", run(p, "--max-deletes", "1")[0])

    def test_unproxied_record_that_turns_on_the_proxy_fails(self):
        # The A may be deleted before the AAAA is updated: the old, unproxied AAAA is
        # published until then
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web AAAA 2001:db8::1"), ["update"], aaaa, {**aaaa, "proxied": True}),
        )
        self.assertIn("turns off the proxy", run(p, "--max-deletes", "1")[0])

    def test_proxy_turned_on_next_to_a_remaining_proxied_record_passes(self):
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        other = {**WEB, "zone_id": "z", "content": "192.0.2.2"}
        p = plan(
            record(BASE.format("web A 192.0.2.2"), ["no-op"], other, other),
            record(BASE.format("web AAAA 2001:db8::1"), ["update"], aaaa, {**aaaa, "proxied": True}),
        )
        self.assertEqual(run(p), [])

    def test_unproxied_record_deleted_next_to_a_remaining_proxied_one_passes(self):
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        other = {**WEB, "zone_id": "z", "content": "192.0.2.2"}
        p = plan(
            record(BASE.format("web A 192.0.2.2"), ["no-op"], other, other),
            record(BASE.format("web AAAA 2001:db8::1"), ["delete"], aaaa, None),
        )
        self.assertEqual(run(p, "--max-deletes", "1"), [])

    def test_unproxied_record_next_to_a_remaining_proxied_one_passes(self):
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        other = {**WEB, "zone_id": "z", "content": "192.0.2.2"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web A 192.0.2.2"), ["no-op"], other, other),
            record(BASE.format("web AAAA 2001:db8::1"), ["update"], aaaa, {**aaaa, "ttl": 300}),
        )
        self.assertEqual(run(p, "--max-deletes", "1"), [])

    def test_apex_in_another_form_without_zone_fails(self):
        apex = {**WEB, "name": "example.com", "zone_id": "z"}
        p = plan(
            record(BASE.format("example.com A 192.0.2.1"), ["delete"], apex, None),
            record(BASE.format("@ A 192.0.2.9"), ["create"], None, {**apex, "name": "@", "content": "192.0.2.9", "proxied": False}),
        )
        self.assertIn("turns off the proxy", run(p, "--max-deletes", "1")[0])

    def test_record_turned_into_an_unproxied_address_fails(self):
        # The same resource replaced from TXT into an unproxied AAAA, next to a deleted proxied A
        txt = {"name": "web", "type": "TXT", "content": "x", "proxied": False, "zone_id": "z"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web x"), ["delete", "create"], txt, {**txt, "type": "AAAA", "content": "2001:db8::9"}),
        )
        problems = run(p, "--allow", BASE.format("web A 192.0.2.1"), "--max-replacements", "1")
        self.assertIn("turns off the proxy", problems[0])

    def test_new_content_of_an_unproxied_record_fails(self):
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": False, "zone_id": "z"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web AAAA"), ["update"], aaaa, {**aaaa, "content": "2001:db8::9"}),
        )
        self.assertIn("turns off the proxy", run(p, "--max-deletes", "1")[0])

    def test_rename_that_drops_the_proxy_fails(self):
        # web is deleted, origin gets its address without the proxy: the origin is public
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("origin A 192.0.2.1"), ["create"], None, {**WEB, "zone_id": "z", "name": "origin", "proxied": False}),
        )
        self.assertIn("turns off the proxy", run(p, "--max-deletes", "1", "--zone", "example.com")[0])
        self.assertIn("turns off the proxy", run(p, "--allow", BASE.format("web A 192.0.2.1"), "--zone", "example.com")[0])

    def test_address_of_a_proxied_record_on_another_name_fails(self):
        # The proxied record stays; an IPv6 address in another form is the same address
        aaaa = {"name": "web", "type": "AAAA", "content": "2001:db8::1", "proxied": True, "zone_id": "z"}
        p = plan(
            record(BASE.format("web AAAA 2001:db8::1"), ["no-op"], aaaa, aaaa),
            record(BASE.format("direct AAAA 2001:db8:0:0::1"), ["create"], None, {**aaaa, "name": "direct", "content": "2001:db8:0:0::1", "proxied": False}),
        )
        self.assertIn("turns off the proxy", run(p, "--zone", "example.com")[0])
        self.assertEqual(run(p, "--zone", "example.com", "--allow-proxy-disable"), [])

    def test_unknown_value_next_to_proxied_addresses_fails(self):
        # The address of origin is known only after apply: it may be the one web hides
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"}),
            record(BASE.format("origin A ip"), ["create"], None, {"name": "origin", "type": "A", "proxied": False, "zone_id": "z"}, {"content": True}),
        )
        self.assertIn("known only after apply", run(p)[0])
        self.assertEqual(run(p, "--allow-proxy-disable"), [])
        self.assertEqual(run(p, "--allow", BASE.format("origin A ip")), [])

    def test_same_computed_address_proxied_and_not_fails(self):
        # Both get the address of a server created in the same apply
        p = plan(
            record(BASE.format("web A ip"), ["create"], None, {"name": "web", "type": "A", "proxied": True, "zone_id": "z"}, {"content": True}),
            record(BASE.format("origin A 192.0.2.1"), ["create"], None, {**WEB, "zone_id": "z", "name": "origin", "proxied": False}),
        )
        self.assertIn("known only after apply", run(p)[0])

    def test_unknown_type_with_a_hidden_address_fails(self):
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"}),
            record(BASE.format("origin x"), ["create"], None, {"name": "origin", "content": "192.0.2.1", "proxied": False, "zone_id": "z"}, {"type": True}),
        )
        self.assertIn("turns off the proxy", run(p)[0])

    def test_unknown_name_next_to_proxied_addresses_passes(self):
        # A CNAME cannot have the value of an A record
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"}),
            record(BASE.format("lb CNAME"), ["create"], None, {"name": "lb", "type": "CNAME", "proxied": False, "zone_id": "z"}, {"content": True}),
        )
        self.assertEqual(run(p), [])

    def test_other_address_on_another_name_passes(self):
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"}),
            record(BASE.format("mail A 192.0.2.25"), ["create"], None, {**WEB, "zone_id": "z", "name": "mail", "content": "192.0.2.25", "proxied": False}),
        )
        self.assertEqual(run(p, "--zone", "example.com"), [])

    def test_text_record_on_the_name_of_a_proxied_record_passes(self):
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web TXT x"), ["create"], None, {"name": "web", "type": "TXT", "content": "x", "proxied": False, "zone_id": "z"}),
        )
        self.assertEqual(run(p, "--max-deletes", "1"), [])

    def test_new_key_that_stays_proxied_passes(self):
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web A 192.0.2.9"), ["create"], None, {**WEB, "zone_id": "z", "content": "192.0.2.9"}),
            record(BASE.format("other A 192.0.2.8"), ["create"], None, {**WEB, "zone_id": "z", "name": "other", "content": "192.0.2.8", "proxied": False}),
        )
        self.assertEqual(run(p, "--max-deletes", "1", "--zone", "example.com"), [])

    def test_forgotten_records_stay(self):
        # A removed block with destroy = false: the records stay in Cloudflare as they are,
        # and the forgotten proxied record still hides its name
        direct = {**WEB, "zone_id": "z", "content": "192.0.2.5", "proxied": False}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["forget"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("@ MX mx.example.com"), ["forget"], {**MX, "zone_id": "z"}, None),
            record(BASE.format("web A 192.0.2.5"), ["no-op"], direct, direct),
        )
        self.assertEqual(run(p, "--zone", "example.com", "--require", "@:MX"), [])

    def test_forget_and_create_is_not_a_delete(self):
        # destroy = false on a record that is replaced: the old record stays in Cloudflare
        p = plan(record(BASE.format("web A 192.0.2.1"), ["forget", "create"], WEB, WEB))
        self.assertEqual(run(p), [])
        # The old MX counts for its set, and the old proxied record still hides its name
        direct = {**WEB, "zone_id": "z", "content": "192.0.2.5", "proxied": False}
        p = plan(
            record(BASE.format("@ MX mx.example.com"), ["forget", "create"], {**MX, "zone_id": "z"}, {**MX, "zone_id": "z", "name": "new"}),
            record(BASE.format("web A 192.0.2.1"), ["forget", "create"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z", "content": "192.0.2.9"}),
            record(BASE.format("web A 192.0.2.5"), ["no-op"], direct, direct),
        )
        self.assertEqual(run(p, "--zone", "example.com", "--require", "@:MX", "--require", "new:MX"), [])

    def test_forget_and_create_of_an_unproxied_record(self):
        # The old proxied record stays: a new unproxied record with another address
        # publishes nothing hidden, one with the old address publishes the origin
        old = {**WEB, "zone_id": "z"}
        p = plan(record(BASE.format("web A 192.0.2.1"), ["forget", "create"], old, {**old, "name": "public", "content": "192.0.2.9", "proxied": False}))
        self.assertEqual(run(p, "--zone", "example.com"), [])
        p = plan(record(BASE.format("web A 192.0.2.1"), ["forget", "create"], old, {**old, "name": "public", "proxied": False}))
        self.assertIn("turns off the proxy", run(p, "--zone", "example.com")[0])

    def test_forget_and_create_keeps_an_unproxied_neighbour(self):
        # The old unproxied record stays as it is: deleting the last proxied record of its
        # name publishes its address, as with a record without changes
        direct = {**WEB, "zone_id": "z", "content": "192.0.2.5", "proxied": False}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["delete"], {**WEB, "zone_id": "z"}, None),
            record(BASE.format("web A 192.0.2.5"), ["forget", "create"], direct, {**direct, "name": "other", "proxied": True}),
        )
        problems = run(p, "--zone", "example.com", "--max-deletes", "1")
        self.assertTrue(problems)
        self.assertIn("  " + BASE.format("web A 192.0.2.5"), problems)
        self.assertEqual(run(p, "--zone", "example.com", "--max-deletes", "1", "--allow", BASE.format("web A 192.0.2.5")), [])

    def test_strict_proxy(self):
        # Any new unproxied value next to proxied records needs a review, whatever it is
        web = record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"})
        other = record(BASE.format("other A 192.0.2.8"), ["create"], None, {**WEB, "zone_id": "z", "name": "other", "content": "192.0.2.8", "proxied": False})
        svcb = record(BASE.format("app SVCB x"), ["create"], None, {"name": "app", "type": "SVCB", "zone_id": "z",
                                                                    "data": {"priority": 1, "target": ".", "value": 'ipv4hint="192.0.2.9"'}})
        txt = record(BASE.format("@ TXT x"), ["create"], None, {"name": "@", "type": "TXT", "content": "x", "zone_id": "z"})
        p = plan(web, other, svcb, txt)
        self.assertEqual(run(p), [])
        problems = run(p, "--strict-proxy")
        self.assertIn("--strict-proxy", problems[0])
        self.assertEqual(problems[1:], ["  " + BASE.format("other A 192.0.2.8"), "  " + BASE.format("app SVCB x")])
        self.assertEqual(run(p, "--strict-proxy", "--allow-proxy-disable"), [])
        self.assertEqual(run(p, "--strict-proxy", "--allow", BASE.format("other *"), "--allow", BASE.format("app *")), [])
        # Without proxied records there is nothing to hide, and unchanged records pass
        self.assertEqual(run(plan(other, svcb), "--strict-proxy"), [])
        unchanged = {**WEB, "zone_id": "z", "name": "other", "content": "192.0.2.8", "proxied": False}
        self.assertEqual(run(plan(web, record(BASE.format("other A 192.0.2.8"), ["no-op"], unchanged, unchanged)), "--strict-proxy"), [])

    def test_proxied_record_of_an_unknown_type_hides_its_value(self):
        # A proxied record whose type is known only after apply: its value is an address
        # or a name, and a new unproxied record with it publishes the origin
        hidden = record(BASE.format("web x"), ["create"], None, {**WEB, "zone_id": "z", "type": None}, {"type": True})
        other = record(BASE.format("other A 192.0.2.1"), ["create"], None, {**WEB, "zone_id": "z", "name": "other", "proxied": False})
        self.assertTrue(run(plan(hidden, other)))
        self.assertIn("--strict-proxy", run(plan(hidden, record(BASE.format("other A 192.0.2.8"), ["create"], None, {
            **WEB, "zone_id": "z", "name": "other", "content": "192.0.2.8", "proxied": False})), "--strict-proxy")[0])
        # Another TTL publishes nothing new, also with --strict-proxy
        web = record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"})
        direct = {**WEB, "zone_id": "z", "name": "other", "content": "192.0.2.8", "proxied": False, "ttl": 300}
        self.assertEqual(run(plan(web, record(BASE.format("other A 192.0.2.8"), ["update"], direct, {**direct, "ttl": 600})), "--strict-proxy"), [])

    def test_new_record_with_an_unknown_proxy_status(self):
        # A new record whose proxy status is known only after apply fails itself, and it
        # may hide its value: an unproxied record with the value publishes the origin,
        # and --strict-proxy reviews any new unproxied record next to it
        maybe = record(BASE.format("web A 192.0.2.1"), ["create"], None, {**WEB, "zone_id": "z", "proxied": None}, {"proxied": True})
        same = record(BASE.format("other A 192.0.2.1"), ["create"], None, {**WEB, "zone_id": "z", "name": "other", "proxied": False})
        other = record(BASE.format("other A 192.0.2.8"), ["create"], None, {
            **WEB, "zone_id": "z", "name": "other", "content": "192.0.2.8", "proxied": False})
        problems = run(plan(maybe, same))
        self.assertEqual(problems[problems.index(next(p for p in problems if "not known until apply" in p)) + 1],
                         "  " + BASE.format("web A 192.0.2.1"))
        self.assertIn("turns off the proxy", problems[0])
        allow = ("--allow", BASE.format("web *"))
        self.assertIn("turns off the proxy", run(plan(maybe, same), *allow)[0])
        self.assertEqual(run(plan(maybe, other), *allow), [])
        self.assertIn("--strict-proxy", run(plan(maybe, other), "--strict-proxy", *allow)[0])
        # Also an update of an unproxied record; a type that cannot be proxied is not checked
        direct = {**WEB, "zone_id": "z", "proxied": False}
        self.assertTrue(run(plan(record(BASE.format("web A 192.0.2.1"), ["update"], direct, {**direct, "proxied": None}, {"proxied": True}))))
        mx = {**MX, "zone_id": "z"}
        self.assertEqual(run(plan(record(BASE.format("@ MX mx.example.com"), ["create"], None, {**mx, "proxied": None}, {"proxied": True}))), [])

    def test_hint_with_a_hidden_address_fails(self):
        # The address of a proxied record in ipv4hint or ipv6hint publishes the origin, in
        # the data of provider 5.x (an object) and 4.x (a list of one)
        aaaa = {"name": "v6", "type": "AAAA", "content": "2001:db8::1", "proxied": True, "zone_id": "z"}
        for data, rtype in (({"priority": 1, "target": ".", "value": 'alpn="h2" ipv4hint="192.0.2.9,192.0.2.1"'}, "cloudflare_dns_record"),
                            ([{"priority": 1, "target": ".", "value": "ipv6hint=2001:db8:0:0::1"}], "cloudflare_record")):
            p = plan(
                record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"}),
                record(BASE.format("v6 AAAA 2001:db8::1"), ["no-op"], aaaa, aaaa),
                record(BASE.format("app HTTPS x"), ["create"], None, {"name": "app", "type": "HTTPS", "data": data, "zone_id": "z"}, rtype=rtype),
            )
            self.assertIn("ipv4hint or ipv6hint", run(p)[0])
            self.assertEqual(run(p, "--allow-proxy-disable"), [])
            self.assertEqual(run(p, "--allow", BASE.format("app HTTPS x")), [])

    def test_ipv4_mapped_address_of_a_hidden_address_fails(self):
        # ::ffff:192.0.2.1 is the IPv4 address of a proxied record, in an AAAA record or a hint
        web = {**WEB, "zone_id": "z"}
        for change in ({"name": "origin", "type": "AAAA", "content": "::ffff:192.0.2.1", "proxied": False, "zone_id": "z"},
                       {"name": "app", "type": "HTTPS", "data": {"priority": 1, "target": ".", "value": 'ipv6hint="::FFFF:C000:201"'}, "zone_id": "z"}):
            p = plan(
                record(BASE.format("web A 192.0.2.1"), ["no-op"], web, web),
                record(BASE.format("new x"), ["create"], None, change),
            )
            self.assertTrue(run(p), change["type"])
            self.assertEqual(run(p, "--allow-proxy-disable"), [])

    def test_hints_without_hidden_addresses_pass(self):
        svcb = {"name": "app", "type": "SVCB", "data": {"priority": 1, "target": ".", "value": 'ipv4hint="192.0.2.9"'}, "zone_id": "z"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"}),
            record(BASE.format("app SVCB x"), ["create"], None, svcb),
        )
        self.assertEqual(run(p), [])

    def test_hint_that_was_published_before_passes(self):
        # Only the addresses that the apply adds to the hints are checked
        old = {"name": "app", "type": "HTTPS", "data": {"priority": 1, "target": ".", "value": 'ipv4hint="192.0.2.1"'}, "zone_id": "z"}
        new = {**old, "data": {**old["data"], "value": 'alpn="h3" ipv4hint="192.0.2.1"'}}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"}),
            record(BASE.format("app HTTPS x"), ["update"], old, new),
        )
        self.assertEqual(run(p), [])

    def test_unknown_hints_next_to_proxied_addresses_fail(self):
        https = {"name": "app", "type": "HTTPS", "data": {"priority": 1, "target": "."}, "zone_id": "z"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"}),
            record(BASE.format("app HTTPS x"), ["create"], None, https, {"data": {"value": True}}),
        )
        self.assertIn("known only after apply", run(p)[0])
        # Without proxied addresses there is nothing to publish
        self.assertEqual(run(plan(p["resource_changes"][1])), [])

    def test_unknown_content_without_data_fails(self):
        # Content known only after apply and no data to check instead: the hints are unknown
        web = record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"})
        p = plan(web, record(BASE.format("app HTTPS x"), ["create"], None, {"name": "app", "type": "HTTPS", "zone_id": "z"}, {"content": True}))
        self.assertIn("known only after apply", run(p)[0])
        # A known data (here without parameters) is what the provider computes content from
        https = {"name": "app", "type": "HTTPS", "data": {"priority": 1, "target": ".", "value": None}, "zone_id": "z"}
        self.assertEqual(run(plan(web, record(BASE.format("app HTTPS x"), ["create"], None, https, {"content": True}))), [])

    def test_hint_of_a_record_of_unknown_type_fails(self):
        # The type is known only after apply: the record may be HTTPS or SVCB
        web = record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"})
        rec = {"name": "app", "data": {"priority": 1, "target": ".", "value": "ipv4hint=192.0.2.1"}, "content": None, "zone_id": "z"}
        problems = run(plan(web, record(BASE.format("app x"), ["create"], None, rec, {"type": True})))
        self.assertIn("ipv4hint or ipv6hint", "\n".join(problems))
        rec = {"name": "app", "zone_id": "z"}
        self.assertIn("known only after apply", run(plan(web, record(BASE.format("app x"), ["create"], None, rec, {"type": True, "data": True})))[0])

    def test_hint_text_inside_another_parameter_passes(self):
        # Only a whole ipv4hint parameter counts, in data.value or in content (5.x)
        https = {"name": "app", "type": "HTTPS", "content": '1 . alpn="ipv4hint=192.0.2.1"',
                 "data": {"priority": 1, "target": ".", "value": 'alpn="ipv4hint=192.0.2.1" mandatory=alpn'}, "zone_id": "z"}
        p = plan(
            record(BASE.format("web A 192.0.2.1"), ["no-op"], {**WEB, "zone_id": "z"}, {**WEB, "zone_id": "z"}),
            record(BASE.format("app HTTPS x"), ["create"], None, https),
        )
        self.assertEqual(run(p), [])
        # In content, after the priority and the target
        https = {**https, "content": '1 . alpn="h2" ipv4hint="192.0.2.1"'}
        self.assertIn("ipv4hint or ipv6hint", run(plan(p["resource_changes"][0], record(BASE.format("app HTTPS x"), ["create"], None, https)))[0])
        # A quote that is not closed: a hint in the rest of the text counts
        https = {**https, "content": None, "data": {"priority": 1, "target": ".", "value": 'alpn="h2 ipv4hint=192.0.2.1'}}
        self.assertIn("ipv4hint or ipv6hint", run(plan(p["resource_changes"][0], record(BASE.format("app HTTPS x"), ["create"], None, https)))[0])

    def test_proxied_delete_is_not_a_proxy_disable(self):
        p = plan(record(BASE.format("web A 192.0.2.1"), ["delete"], WEB, None))
        self.assertEqual(run(p, "--max-deletes", "1"), [])

    def test_unknown_proxy_fails(self):
        p = plan(record(BASE.format("web A 192.0.2.1"), ["update"], WEB, {**WEB, "proxied": None}, {"proxied": True}))
        self.assertIn("not known until apply", run(p)[0])

    def test_required_set_emptied(self):
        p = plan(record(BASE.format("@ MX mx.example.com"), ["delete"], MX, None))
        problems = run(p, "--max-deletes", "5", "--zone", "example.com", "--require", "@:MX")
        self.assertEqual(problems, ["MX records of example.com: 0 after the apply, at least 1 required"])

    def test_required_set_with_fully_qualified_names(self):
        after = {**MX, "name": "example.com"}
        p = plan(record(BASE.format("@ MX mx.example.com"), ["update"], MX, after))
        self.assertEqual(run(p, "--zone", "example.com.", "--require", "example.com:mx:1"), [])

    def test_required_set_ignores_unknown_names(self):
        # A name computed at apply is not proven to be the apex
        after = {k: v for k, v in MX.items() if k != "name"}
        p = plan(record(BASE.format("@ MX mx.example.com"), ["create"], None, after, {"name": True}))
        self.assertIn("0 after the apply", run(p, "--zone", "example.com", "--require", "@:MX")[0])

    def test_required_set_of_several_zones(self):
        # The MX of another zone must not count for this one
        other = {**MX, "zone_id": "other"}
        p = plan(
            record(BASE.format("@ MX mx.example.com"), ["delete"], {**MX, "zone_id": "z"}, None),
            record('module.other.cloudflare_dns_record.record["@ MX mx.example.com"]', ["no-op"], other, other),
        )
        problems = run(p, "--max-deletes", "1", "--zone", "example.com", "--require", "@:MX")
        self.assertIn("several zones", "\n".join(problems))
        problems = run(p, "--max-deletes", "1", "--zone", "example.com", "--zone-id", "z", "--require", "@:MX")
        self.assertEqual(problems, ["MX records of example.com: 0 after the apply, at least 1 required"])
        self.assertEqual(run(p, "--max-deletes", "1", "--zone", "example.com", "--zone-id", "other", "--require", "@:MX"), [])

    def test_required_minimum(self):
        p = plan(record(BASE.format("@ MX mx.example.com"), ["no-op"], MX, MX))
        self.assertIn("at least 2 required", run(p, "--zone", "example.com", "--require", "@:MX:2")[0])

    def test_module_filter(self):
        p = plan(record('module.other.cloudflare_dns_record.record["x"]', ["delete"], MX, None))
        self.assertEqual(run(p, "--module", "module.dns"), [])
        self.assertNotEqual(run(p), [])

    def test_module_filter_with_instances(self):
        # module calls with count or for_each have instance keys
        p = plan(
            record('module.dns[0].cloudflare_dns_record.record["web A 192.0.2.1"]', ["update"], WEB, {**WEB, "proxied": False}),
            record('module.dns["prod"].cloudflare_dns_record.record["x"]', ["delete"], MX, None),
            record('module.dnsx.cloudflare_dns_record.record["y"]', ["delete"], MX, None),
        )
        problems = run(p, "--module", "module.dns")
        self.assertIn("deletes 1 records", problems[0])
        self.assertTrue(any("turns off the proxy" in x for x in problems))
        self.assertEqual(run(p, "--module", 'module.dns["prod"]', "--max-deletes", "1"), [])

    def test_other_resources_ignored(self):
        p = plan({"address": "cloudflare_zone.z", "mode": "managed", "type": "cloudflare_zone",
                  "change": {"actions": ["delete"], "before": {}, "after": None}})
        self.assertEqual(run(p), [])

    def test_provider_v4(self):
        p = plan(record('module.dns.cloudflare_record.record["@ MX mx.example.com"]', ["delete"], MX, None, rtype="cloudflare_record"))
        self.assertIn("deletes 1 records", run(p)[0])

    def test_require_needs_zone(self):
        with self.assertRaises(SystemExit):
            plan_guard.parse_args(["-", "--require", "@:MX"])

    def test_bad_require(self):
        with self.assertRaises(SystemExit):
            run(plan(), "--zone", "example.com", "--require", "MX")


class MainTest(unittest.TestCase):
    def test_malformed_dns_change_cannot_pass_as_a_no_op(self):
        r = record(BASE.format("web"), ["delete"], WEB, None)
        bad = [{k: v for k, v in r.items() if k != field} for field in ("mode", "address")]
        bad.append({**r, "change": {**r["change"], "actions": ["delete", "update"]}})
        for change in bad:
            with self.subTest(change=change), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(self.exit_code(plan(change)), 2)

    def exit_code(self, document, *args):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(document, f)
        try:
            return plan_guard.main([f.name, *args])
        finally:
            pathlib.Path(f.name).unlink()

    def test_plan_without_changes_passes(self):
        # terraform show -json of a plan without changes has no resource_changes
        self.assertEqual(self.exit_code({"format_version": "1.2", "planned_values": {}}), 0)

    def test_errored_plan_is_exit_code_2(self):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(self.exit_code({"format_version": "1.2", "planned_values": {}, "errored": True}, "--allow-incomplete"), 2)
        self.assertIn("the plan errored", stderr.getvalue())

    def test_unsupported_format_is_exit_code_2(self):
        for version in ("99.0", "2.0", "1", "1.2.0", "1.x", "1.2\n", 1.2, None, {}):
            with self.subTest(version=version), contextlib.redirect_stderr(io.StringIO()) as stderr:
                self.assertEqual(self.exit_code({"format_version": version, "planned_values": {}}), 2)
                self.assertIn(f"unsupported format_version {version!r}", stderr.getvalue())

    def test_supported_format_passes(self):
        self.assertEqual(self.exit_code({"format_version": "1.2", "planned_values": {}, "errored": False, "complete": True, "applyable": False}), 0)

    def test_incomplete_plan_is_exit_code_2(self):
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(self.exit_code({"format_version": "1.2", "planned_values": {}, "complete": False}), 2)
        self.assertIn("-target", stderr.getvalue())
        self.assertIn("--allow-incomplete", stderr.getvalue())

    def test_allow_incomplete_plan(self):
        self.assertEqual(self.exit_code({"format_version": "1.2", "planned_values": {}, "complete": False}, "--allow-incomplete"), 0)
        p = plan(record(BASE.format("@ MX mx.example.com"), ["delete"], MX, None))
        p["complete"] = False
        self.assertEqual(self.exit_code(p, "--allow-incomplete"), 1)

    def test_state_is_not_a_plan(self):
        # terraform show -json without the plan file prints the state
        self.assertEqual(self.exit_code({"format_version": "1.0", "values": {}}), 2)
        self.assertEqual(self.exit_code({"format_version": "1.0"}), 2)

    def test_unreadable_plan_and_bad_arguments(self):
        # 2, not 1: a broken input must not pass where 1 (a failing plan) is handled
        for argv in (["/nonexistent/plan.json"], ["-", "--require", "@"], ["-", "--require", "@:MX:x"]):
            with self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()), \
                    unittest.mock.patch("sys.stdin", io.StringIO('{"format_version": "1.2", "planned_values": {}}')):
                plan_guard.main(argv)
            self.assertEqual(e.exception.code, 2)

    def test_unexpected_structure_is_exit_code_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.exit_code({"format_version": "1.2", "planned_values": {}, "resource_changes": None}), 2)
            broken = plan(record(BASE.format("web"), ["update"], {**WEB, "proxied": True, "name": 42}, {**WEB, "name": 42, "proxied": False}))
            broken["resource_changes"][0]["change"]["after_unknown"] = []
            self.assertEqual(self.exit_code(broken), 2)

    def test_actions_of_another_shape_are_exit_code_2(self):
        p = plan(record(BASE.format("@ MX mx.example.com"), ["delete"], MX, None))
        p["resource_changes"][0]["change"]["actions"] = "delete"
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.exit_code(p), 2)
            p["resource_changes"][0]["change"]["actions"] = ["remove"]
            self.assertEqual(self.exit_code(p), 2)
            for actions in ([{}], [[]]):
                p["resource_changes"][0]["change"]["actions"] = actions
                self.assertEqual(self.exit_code(p), 2)

    def test_failing_plan(self):
        p = plan(record(BASE.format("@ MX mx.example.com"), ["delete"], MX, None))
        self.assertEqual(self.exit_code(p), 1)


def with_report(p, state_ids=(), unmanaged=(), presumed=(), matched=()):
    """A plan with a prior state of records with these IDs (one in a child module) and the
    report outputs of the module passed through."""
    resources = [{"address": BASE.format(i), "mode": "managed", "type": "cloudflare_dns_record", "values": {"id": i}}
                 for i in state_ids]
    p["prior_state"] = {"values": {"root_module": {"child_modules": [
        {"resources": resources[:1], "child_modules": [{"resources": resources[1:]}]}]}}}
    p["planned_values"]["outputs"] = {
        "unmanaged_records": {"sensitive": True, "value": [{"id": i, "name": "app.example.com", "type": "A"} for i in unmanaged]},
        "presumed_previous_records": {"sensitive": False, "value": [{"id": i, "name": "app.example.com", "type": "A"} for i in presumed]},
        "matched_records": {"sensitive": False, "value": [{"id": i, "name": "app.example.com", "type": "A"} for i in matched]},
    }
    return p


REPORT = ["--unmanaged", "unmanaged_records", "--unmanaged", "presumed_previous_records", "--unmanaged", "matched_records"]
APP = {"name": "app", "type": "A", "content": "192.0.2.1", "proxied": False}


class UnmanagedTest(unittest.TestCase):
    def test_unmanaged_sees_old_object_in_both_replacement_orders(self):
        for actions in (["forget", "create"], ["create", "forget"]):
            p = with_report(plan(record(BASE.format("app"), actions, {**APP, "id": "id-old"}, APP)),
                            state_ids=["id-old"], matched=["id-old"])
            self.assertEqual(run(p, *REPORT)[1:], ["  A app.example.com (id-old)"])

    def test_presumed_old_value_in_the_state_passes(self):
        # The old value of a record whose value changes is in the state
        p = with_report(plan(record(BASE.format("app"), ["update"], {**APP, "id": "id-old"}, {**APP, "content": "192.0.2.2"})),
                        state_ids=["id-old"], presumed=["id-old"])
        self.assertEqual(run(p, *REPORT), [])

    def test_record_added_by_hand_next_to_a_new_record_fails(self):
        # The module takes it as the old value of the new record; the state does not hold it
        p = with_report(plan(record(BASE.format("app"), ["create"], None, APP)), presumed=["id-hand"])
        problems = run(p, *REPORT)
        self.assertIn("1 records that the state does not hold", problems[0])
        self.assertEqual(problems[1], "  A app.example.com (id-hand)")

    def test_old_value_listed_next_to_a_record_added_by_hand(self):
        # The module lists both; only the one outside the state fails
        p = with_report(plan(record(BASE.format("app"), ["update"], {**APP, "id": "id-old"}, {**APP, "content": "192.0.2.2"})),
                        state_ids=["id-old"], unmanaged=["id-old", "id-hand"])
        self.assertEqual(run(p, *REPORT)[1:], ["  A app.example.com (id-hand)"])

    def test_copy_of_a_configured_record_fails(self):
        # The module matches both records to the configuration by value (a copy in another
        # form of the value, such as a quoted TXT); only the one in the state passes
        p = with_report(plan(record(BASE.format("app"), ["no-op"], {**APP, "id": "id-app"}, {**APP, "id": "id-app"})),
                        state_ids=["id-app"], matched=["id-app", "id-copy"])
        self.assertEqual(run(p, *REPORT)[1:], ["  A app.example.com (id-copy)"])

    def test_matched_record_that_the_plan_creates_again_fails(self):
        # Without import_existing, a configured record that matches an existing record
        # outside the state is created next to it
        p = with_report(plan(record(BASE.format("app"), ["create"], None, APP)), matched=["id-zone"])
        self.assertEqual(run(p, *REPORT)[1:], ["  A app.example.com (id-zone)"])

    def test_imported_record_passes(self):
        change = record(BASE.format("app"), ["no-op"], None, {**APP, "id": "id-new"})
        change["change"]["importing"] = {"id": "zone/id-new"}
        self.assertEqual(run(with_report(plan(change), unmanaged=["id-new"]), *REPORT), [])

    def test_record_imported_with_identity_passes(self):
        # An import block with identity instead of an ID (Terraform 1.12 and later)
        for after, identity in (({**APP, "id": "id-new"}, {"zone_id": "zone", "id": "id-new"}), (APP, {"zone_id": "zone", "id": "id-new"}),
                                ({**APP, "id": "id-new"}, {})):
            change = record(BASE.format("app"), ["no-op"], None, after)
            change["change"]["importing"] = {"identity": identity}
            self.assertEqual(run(with_report(plan(change), unmanaged=["id-new"]), *REPORT), [])

    def test_deleted_record_passes_and_forgotten_record_fails(self):
        p = with_report(plan(
            record(BASE.format("gone"), ["delete"], {**APP, "id": "id-gone"}, None),
            record(BASE.format("kept"), ["forget"], {**APP, "id": "id-kept"}, None),
        ), state_ids=["id-gone", "id-kept"], unmanaged=["id-gone", "id-kept"])
        self.assertEqual(run(p, "--max-deletes", "1", *REPORT)[1:], ["  A app.example.com (id-kept)"])

    def test_record_forgotten_and_imported_again_passes_in_any_order(self):
        forget = record(BASE.format("old"), ["forget"], {**APP, "id": "id-app"}, None)
        imported = record(BASE.format("new"), ["update"], {**APP, "id": "id-app"}, {**APP, "content": "192.0.2.2"})
        imported["change"]["importing"] = {"id": "zone/id-app"}
        for changes in ((forget, imported), (imported, forget)):
            p = with_report(plan(*changes), state_ids=["id-app"], presumed=["id-app"])
            self.assertEqual(run(p, *REPORT), [])

    def test_output_known_only_after_apply_fails(self):
        p = with_report(plan())
        p["planned_values"]["outputs"]["unmanaged_records"] = {"sensitive": True}
        self.assertIn("cannot be checked: unmanaged_records", run(p, *REPORT)[0])

    def test_missing_or_wrong_output_is_exit_code_2(self):
        for outputs in ({}, {"unmanaged_records": {"sensitive": True, "value": "x"}}):
            p = plan()
            p["planned_values"]["outputs"] = outputs
            with self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()):
                run(p, "--unmanaged", "unmanaged_records")
            self.assertEqual(e.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
