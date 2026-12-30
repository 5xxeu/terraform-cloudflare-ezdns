"""Tests of zone-to-ezdns.py with the records of fixtures/zone.json (Cloudflare API form).

    python3 -m unittest discover -s tools/tests
"""

import contextlib
import importlib.util
import io
import json
import pathlib
import tempfile
import unittest

HERE = pathlib.Path(__file__).parent
spec = importlib.util.spec_from_file_location("zone_to_ezdns", HERE.parent / "zone-to-ezdns.py")
z = importlib.util.module_from_spec(spec)
spec.loader.exec_module(z)

ZONE = json.loads((HERE / "fixtures" / "zone.json").read_text())["result"]


class ConvertTest(unittest.TestCase):
    def test_repeated_zone_suffix_keeps_the_full_owner(self):
        names = ["example.com", "www.example.com", "example.com.example.com", "www.example.com.example.com"]
        inputs = [dict(id=str(n), name=name.upper() + ".", type="TXT", content="ok") for n, name in enumerate(names)]
        for stable in (False, True):
            records, notes = z.convert(inputs, "Example.COM.", 3600, stable)
            self.assertEqual(notes, [])
            self.assertEqual(set(records), {"@", "www", *names[2:]})

    def test_bad_proxy_and_tag_types_are_not_silently_converted(self):
        app = dict(name="app.example.com", type="A", content="192.0.2.1", proxied=True)
        for fields in ({"proxied": "true"}, {"proxied": None}, {"tags": "web"}, {"tags": [1]}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                z.convert([{**app, **fields}], "example.com", 3600)

    def test_broken_values_are_not_turned_into_text(self):
        # null content would become the text "None", a string flag would be dropped
        web = dict(id="a" * 32, name="web.example.com", type="A", content="192.0.2.1", proxied=True)
        for fields in ({"type": "TXT", "content": None}, {"type": "CNAME", "content": None}, {"content": 10},
                       {"private_routing": "true"}, {"settings": {"ipv4_only": "true"}}, {"settings": "ipv4_only"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                z.convert([{**web, **fields}], "example.com", 3600)
        caa = dict(id="c" * 32, name="example.com", type="CAA", data={"flags": False, "tag": "issue", "value": "ca.example.net"})
        with self.assertRaises(ValueError):
            z.convert([caa], "example.com", 3600)
        # The text "None" is a value like any other
        records, _ = z.convert([{**web, "type": "TXT", "content": "None"}], "example.com", 3600)
        self.assertEqual(records["web"]["TXT"][0]["content"], "None")

    def test_a_missing_id_gets_no_stable_key(self):
        web = dict(name="web.example.com", type="A", content="192.0.2.1", proxied=True)
        for record_id in (None, "", False):
            with self.subTest(record_id=record_id):
                records, notes = z.convert([{**web, "id": record_id}], "example.com", 3600, True)
                self.assertNotIn("key", records["web"]["A"][0])
                self.assertTrue(any("no Cloudflare ID" in n for n in notes), notes)

    def test_txt_split_into_other_strings_is_not_called_a_copy(self):
        txt = dict(name="web.example.com", type="TXT")
        records, notes = z.convert([{**txt, "id": "a" * 32, "content": '"ab" "cd"'}, {**txt, "id": "b" * 32, "content": '"abcd"'}],
                                   "example.com", 3600)
        self.assertEqual(len(records["web"]["TXT"]), 1)
        self.assertIn("one text split into other strings", notes[0])
        self.assertNotIn("copies", notes[0])

    def setUp(self):
        self.records, self.notes = z.convert(ZONE, "example.com", 3600)

    def test_names_relative_to_the_zone(self):
        self.assertEqual(sorted(self.records), ["@", "_dmarc", "_sip._tcp", "dup", "off", "www"])

    def test_proxied_without_ttl(self):
        self.assertEqual(self.records["@"]["A"], [{"content": "192.0.2.1", "proxied": True, "comment": "web", "tags": ["team:web"]}])

    def test_ttl_only_when_not_the_default(self):
        self.assertEqual(self.records["@"]["TXT"], [{"content": "\"v=spf1 mx -all\"", "ttl": 300}])
        self.assertNotIn("ttl", self.records["_dmarc"]["TXT"][0])

    def test_mx_that_differ_only_in_priority_get_keys(self):
        self.assertEqual([r["key"] for r in self.records["@"]["MX"]], ["priority-10", "priority-20"])

    def test_keys_unique_across_targets(self):
        # Two MX targets with the same pair of priorities: priority-10 alone would repeat
        mx = [{"id": str(i), "name": "example.com", "type": "MX", "content": t, "priority": p, "proxied": False, "ttl": 3600}
              for i, (t, p) in enumerate([("mx1.example.com", 10), ("mx1.example.com", 20), ("mx2.example.com", 10), ("mx2.example.com", 20)])]
        records, notes = z.convert(mx, "example.com", 3600)
        self.assertEqual([r["key"] for r in records["@"]["MX"]], [
            "mx1.example.com-priority-10", "mx1.example.com-priority-20", "mx2.example.com-priority-10", "mx2.example.com-priority-20",
        ])
        self.assertEqual(notes, [])

    def test_whole_numbers_in_any_form(self):
        records, _ = z.convert([
            {"id": "1", "name": "example.com", "type": "MX", "content": "mx.example.com", "priority": 10.0, "proxied": False, "ttl": "300"},
            {"id": "2", "name": "example.com", "type": "CAA", "data": {"flags": "128", "tag": "issue", "value": "ca.example.net"}, "ttl": 3600},
        ], "example.com", 3600)
        self.assertEqual(records["@"]["MX"][0]["priority"], 10)
        self.assertEqual(records["@"]["MX"][0]["ttl"], 300)
        self.assertEqual(records["@"]["CAA"][0]["flags"], 128)

    def test_numbers_that_are_not_whole_or_out_of_range_are_errors(self):
        # Rounding them would write another record than the one in the zone
        for record in [
            {"id": "1", "name": "example.com", "type": "MX", "content": "mx.example.com", "priority": 10.9},
            {"id": "1", "name": "example.com", "type": "URI", "data": {"weight": 1, "target": "https://example.com"}, "priority": 70000},
            {"id": "1", "name": "example.com", "type": "CAA", "data": {"flags": 128.9, "tag": "issue", "value": "ca.example.net"}},
            {"id": "1", "name": "example.com", "type": "CAA", "data": {"flags": 256, "tag": "issue", "value": "ca.example.net"}},
            {"id": "1", "name": "example.com", "type": "TXT", "content": "hello", "ttl": 60.9},
            {"id": "1", "name": "example.com", "type": "TXT", "content": "hello", "ttl": True},
            {"id": "1", "name": "example.com", "type": "TXT", "content": "hello", "ttl": "NaN"},
        ]:
            with self.subTest(record=record), self.assertRaises(ValueError):
                z.convert([record], "example.com", 3600)

    def test_stable_keys_from_the_cloudflare_id(self):
        records, notes = z.convert(ZONE, "example.com", 3600, stable_keys=True)
        self.assertEqual(records["@"]["A"][0]["key"], "cf-1")
        # instead of the keys from the priority
        self.assertEqual([r["key"] for r in records["@"]["MX"]], ["cf-3", "cf-4"])
        self.assertEqual([r["key"] for r in records["@"]["CAA"]], ["cf-7", "cf-8"])
        # a CNAME keeps the key of the module, which has no value
        self.assertNotIn("key", records["www"]["CNAME"][0])
        # copies are written once, with the ID of the one written
        self.assertEqual([r["key"] for r in records["dup"]["A"]], ["cf-11"])
        self.assertEqual(sorted(notes), sorted(self.notes))

    def test_stable_keys_first_8_characters_lower_case(self):
        a = [{"id": "372E67954025E0BA6AAA6D586B9E0B59", "name": "web.example.com", "type": "A", "content": "192.0.2.7", "proxied": False, "ttl": 3600}]
        records, _ = z.convert(a, "example.com", 3600, stable_keys=True)
        self.assertEqual(records["web"]["A"][0]["key"], "cf-372e6795")

    def test_stable_keys_without_an_id(self):
        a = [{"name": "web.example.com", "type": "A", "content": "192.0.2.7", "proxied": False, "ttl": 3600}]
        records, notes = z.convert(a, "example.com", 3600, stable_keys=True)
        self.assertNotIn("key", records["web"]["A"][0])
        self.assertEqual(notes, ["A record of web has no Cloudflare ID: written without a stable key"])

    def test_stable_keys_that_repeat_are_reported(self):
        a = [{"id": f"abcdef12{i}", "name": "web.example.com", "type": "A", "content": f"192.0.2.{i}", "proxied": False, "ttl": 3600} for i in (1, 2)]
        records, notes = z.convert(a, "example.com", 3600, stable_keys=True)
        self.assertEqual(len(notes), 2)
        self.assertIn("gets the same key as another record", notes[0])

    def test_stable_keys_option(self):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            z.main([str(HERE / "fixtures" / "zone.json"), "--zone", "example.com", "--stable-keys"])
        self.assertIn('key: "cf-1"', out.getvalue())

    def test_copies_with_another_ttl_written_once(self):
        # TTL and comment are not part of what the record is: still copies of one record
        mx = [{"id": str(i), "name": "example.com", "type": "MX", "content": "mx.example.com", "priority": 10, "proxied": False, "ttl": ttl}
              for i, ttl in enumerate([3600, 300])]
        records, notes = z.convert(mx, "example.com", 3600)
        self.assertEqual(records["@"]["MX"], [{"content": "mx.example.com", "priority": 10}])
        self.assertTrue(any("2 copies of one MX record of @" in n for n in notes))

    def test_settings_and_private_routing_only_when_set(self):
        a = [{"id": "1", "name": "app.example.com", "type": "A", "content": "192.0.2.1", "proxied": True, "ttl": 1,
              "settings": {"ipv4_only": True, "flatten_cname": False}, "private_routing": True},
             {"id": "2", "name": "web.example.com", "type": "A", "content": "192.0.2.2", "proxied": True, "ttl": 1,
              "settings": {}, "private_routing": False}]
        records, _ = z.convert(a, "example.com", 3600)
        self.assertEqual(records["app"]["A"], [{"content": "192.0.2.1", "proxied": True, "settings": {"ipv4_only": True}, "private_routing": True}])
        self.assertEqual(records["web"]["A"], [{"content": "192.0.2.2", "proxied": True}])

    def test_caa_from_data(self):
        self.assertEqual(self.records["@"]["CAA"][1], {"content": "letsencrypt.org", "tag": "issue", "flags": 128, "key": "flags-128"})

    def test_srv_data_without_extra_fields(self):
        self.assertEqual(self.records["_sip._tcp"]["SRV"], [{"data": {"priority": "10", "weight": "5", "port": "5060", "target": "sip.example.com"}}])

    def test_copies_written_once(self):
        self.assertEqual(self.records["dup"]["A"], [{"content": "192.0.2.5", "proxied": False}])
        # Reported by ID, not by value (the value of a proxied record is its origin)
        self.assertIn("2 copies of one A record of dup in the zone (IDs 11, 12)", "\n".join(self.notes))
        self.assertNotIn("192.0.2.5", "\n".join(self.notes))

    def test_not_proxied_written(self):
        # So that default_proxied = true does not proxy a record of the zone
        self.assertEqual(self.records["www"]["CNAME"][0]["proxied"], True)
        self.assertEqual(self.records["dup"]["A"][0]["proxied"], False)

    def test_copies_and_different_records_mixed(self):
        # Priorities 10, 10, 20: one copy is dropped, the two others get keys
        mx = [{"id": str(i), "name": "example.com", "type": "MX", "content": "mx.example.com", "priority": p, "proxied": False, "ttl": 3600}
              for i, p in enumerate([10, 10, 20])]
        records, notes = z.convert(mx, "example.com", 3600)
        self.assertEqual(records["@"]["MX"], [
            {"content": "mx.example.com", "key": "priority-10", "priority": 10},
            {"content": "mx.example.com", "key": "priority-20", "priority": 20},
        ])
        self.assertEqual(notes, ["2 copies of one MX record of @ in the zone (IDs 0, 1), written once: delete the other copies in the zone before the import"])

    def test_skipped(self):
        joined = "\n".join(self.notes)
        self.assertIn("read only", joined)
        self.assertIn("not in the zone", joined)
        self.assertIn("does not support SPF", joined)

    def test_unmanaged_records_form_needs_a_check_of_proxied(self):
        records, notes = z.convert([{"id": "x", "name": "web.example.com", "type": "A", "content": "192.0.2.7", "priority": None, "data": None}], "example.com", 3600)
        self.assertEqual(records, {"web": {"A": [{"content": "192.0.2.7"}]}})
        self.assertTrue(any("proxied" in n for n in notes))


class YamlTest(unittest.TestCase):
    def test_unsuccessful_response_never_writes_an_empty_zone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "zone.json"
            path.write_text(json.dumps({"success": False, "result": []}))
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                z.main([str(path), "--zone", "example.com"])
            self.assertEqual(exc.exception.code, 2)
            self.assertEqual(out.getvalue(), "")

    def test_values_are_quoted(self):
        records, _ = z.convert(ZONE, "example.com", 3600)
        out = z.to_yaml(records, "example.com", 0)
        # "off" stays a string in YAML 1.1, numbers of data stay text
        self.assertIn('      - content: "off"', out)
        self.assertIn('          port: "5060"', out)
        self.assertIn('  "@":', out)
        self.assertTrue(out.splitlines()[3] == "records:")

    def test_schema_of_this_release_by_default(self):
        # The first version heading of the CHANGELOG next to tools/, not main: an editor
        # must not offer fields that the installed module does not have yet
        changelog = (HERE.parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")
        version = next(line for line in changelog.splitlines() if line.startswith("## [") and line[4].isdigit()).split("]")[0][4:]
        out = z.to_yaml({}, "example.com", 0)
        self.assertEqual(out.splitlines()[0], f"# yaml-language-server: $schema={z.SCHEMA_URL.format(ref='v' + version)}")

    def test_schema_option(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            z.main([str(HERE / "fixtures" / "zone.json"), "--zone", "example.com", "--schema", "modules/ezdns/schema/records.schema.json"])
        self.assertEqual(out.getvalue().splitlines()[0], "# yaml-language-server: $schema=modules/ezdns/schema/records.schema.json")

    def test_schema_with_a_line_break_is_exit_code_2(self):
        with self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()):
            z.parse_args(["zone.json", "--zone", "example.com", "--schema", "a.json\nrecords: {}"])
        self.assertEqual(e.exception.code, 2)
        for brk in ["\u0085", "\u2028"]:
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                z.parse_args(["zone.json", "--zone", "example.com", "--schema", f"a.json{brk}records: {{}}"])

    def test_line_breaks_of_yaml_escaped(self):
        # YAML reads NEL and U+2028 as line breaks; other non-ASCII text stays as written
        self.assertEqual(z.quote("a\u0085b\u2028c\x7fd ü"), '"a\\u0085b\\u2028c\\u007fd ü"')

    def test_unreadable_input_is_exit_code_2(self):
        # 1 means a YAML with notes, which CI accepts
        with self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()):
            z.load("/nonexistent/zone.json")
        self.assertEqual(e.exception.code, 2)

    def test_record_of_an_unexpected_shape_is_exit_code_2(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump([{"id": "1", "name": 42, "type": "A", "content": "192.0.2.1", "ttl": 1}], f)
        try:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(z.main([f.name, "--zone", "example.com"]), 2)
            self.assertEqual(out.getvalue(), "")
        finally:
            pathlib.Path(f.name).unlink()

    def test_one_page_of_several_is_exit_code_2(self):
        page = {"result": ZONE[:2], "result_info": {"page": 1, "per_page": 2, "count": 2, "total_count": len(ZONE), "total_pages": 9}}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(page, f)
        try:
            with self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()):
                z.load(f.name)
            self.assertEqual(e.exception.code, 2)
        finally:
            pathlib.Path(f.name).unlink()

    def test_empty_zone_is_an_empty_map(self):
        # records: without a value would be null in YAML
        self.assertTrue(z.to_yaml({}, "example.com", 0).rstrip().endswith("records: {}"))

    def test_one_page_without_total_count_is_exit_code_2(self):
        page = {"result": ZONE[:2], "result_info": {"page": 1, "per_page": 2, "total_pages": 9}}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(page, f)
        try:
            with self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()):
                z.load(f.name)
            self.assertEqual(e.exception.code, 2)
        finally:
            pathlib.Path(f.name).unlink()

    def test_copies_that_differ_in_the_proxy_are_all_written(self):
        zone = [
            {"id": "a", "name": "web.example.com", "type": "A", "content": "192.0.2.1", "proxied": False, "ttl": 3600},
            {"id": "b", "name": "web.example.com", "type": "A", "content": "192.0.2.1", "proxied": True, "ttl": 1},
        ]
        records, notes = z.convert(zone, "example.com", 3600)
        self.assertEqual(len(records["web"]["A"]), 2)
        self.assertTrue(any("differ only in proxied" in n and "a, b" in n for n in notes))
        self.assertFalse(any("written once" in n for n in notes))

    def test_apex_first(self):
        records, _ = z.convert(ZONE, "example.com", 3600)
        names = [line.strip()[:-1] for line in z.to_yaml(records, "example.com", 0).splitlines() if line.startswith("  \"")]
        self.assertEqual(names[0], '"@"')


class NormalizationTest(unittest.TestCase):
    def test_all_supported_types_through_converter(self):
        fixture = json.loads((HERE / 'fixtures/equivalent-zone.json').read_text())
        self.assertEqual({r['type'] for r in fixture['result']}, set(z.CONTENT_TYPES) | set(z.DATA_FIELDS) | {'CAA'})
        for stable in (False, True):
            with self.subTest(stable=stable):
                records, notes = z.convert(fixture['result'], 'example.com', 3600, stable)
                self.assertEqual(sum(len(recs) for types in records.values() for recs in types.values()), fixture['expected_count'])
                self.assertEqual(len(notes), fixture['expected_copies'])
                self.assertTrue(all('written once' in n for n in notes))
                # Values and ordinary module keys still use the first copy's spelling.
                self.assertEqual(records['cname']['CNAME'][0]['content'], '@')
                self.assertEqual(records['aaaa']['AAAA'][0]['content'], '::ffff:c000:201')
                self.assertEqual(records['txt']['TXT'][0]['content'], 'hello "world" \\ tail')
                self.assertEqual([r['priority'] for r in records['mx']['MX']], [10, 20])
                if not stable:
                    self.assertEqual([r['key'] for r in records['mx']['MX']], ['priority-10', 'priority-20'])

    def test_exact_values_do_not_collapse(self):
        cases = [
            ('TXT', {'content': 'Hello'}, {'content': 'hello'}),
            ('TXT', {'content': r'"\065"'}, {'content': 'A'}),
            ('TXT', {'content': r'"\065"'}, {'content': '"A"'}),
            ('TXT', {'content': 'prefix" "suffix'}, {'content': 'prefixsuffix'}),
            ('OPENPGPKEY', {'content': 'AbCd'}, {'content': 'abcd'}),
            ('DNSKEY', {'data': {'public_key': 'AbCd'}}, {'data': {'public_key': 'abcd'}}),
            ('CERT', {'data': {'certificate': 'AbCd'}}, {'data': {'certificate': 'abcd'}}),
            ('URI', {'data': {'target': 'https://example.net/Case'}}, {'data': {'target': 'https://example.net/case'}}),
            ('CAA', {'tag': 'issue', 'content': 'ca.example; account=ABC'}, {'tag': 'issue', 'content': 'ca.example; account=abc'}),
            ('CAA', {'tag': 'iodef', 'content': 'mailto:ABC@example.net'}, {'tag': 'iodef', 'content': 'mailto:abc@example.net'}),
            ('NAPTR', {'data': {'flags': 'S'}}, {'data': {'flags': 's'}}),
        ]
        for kind, left, right in cases:
            with self.subTest(kind=kind, left=left):
                self.assertNotEqual(z.identity(kind, left), z.identity(kind, right))

    def test_equivalent_proxy_variants_still_require_manual_choice(self):
        for stable in (False, True):
            raw = [dict(id='a', name='web.example.com', type='AAAA', content='2001:db8::1', proxied=True),
                   dict(id='b', name='web.example.com', type='AAAA', content='2001:0DB8:0:0:0:0:0:1', proxied=False)]
            records, notes = z.convert(raw, 'example.com', 3600, stable)
            self.assertEqual(len(records['web']['AAAA']), 2)
            self.assertTrue(any('differ only in proxied' in n for n in notes))
            self.assertFalse(any('written once' in n for n in notes))

    def test_txt_whitespace_chunks_escapes_and_opaque_values(self):
        pairs = [('hello', '"he"\t"llo"'), ('a"b\\c', r'"a\"b\\c"'), ('', '""')]
        for left, right in pairs:
            self.assertEqual(z.identity('TXT', {'content': left}), z.identity('TXT', {'content': right}))
        for opaque in ['"unfinished', '"a" trailing', '"a"\n"b"', r'"\065"']:
            result = z.identity('TXT', {'content': opaque})
            self.assertEqual(result['content'], {'opaque': True, 'value': opaque})

    def test_caa_default_flags_and_numeric_precision(self):
        self.assertEqual(z.identity('CAA', {'tag': 'issue', 'content': 'CA.EXAMPLE.'}),
                         z.identity('CAA', {'tag': 'issue', 'content': 'ca.example', 'flags': 0}))
        for left, right in [('0.0', '0'), ('-0.0', '0'), ('1e3', '1000'), ('14.500', '14.5'),
                            ('12345678901234567890123456789.1', '12345678901234567890123456789.10')]:
            self.assertEqual(z.identity('LOC', {'data': {'altitude': left}}),
                             z.identity('LOC', {'data': {'altitude': right}}))


if __name__ == "__main__":
    unittest.main()
