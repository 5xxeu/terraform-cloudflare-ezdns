"""Tests of yaml-check.py (needs PyYAML; the comparison with yamldecode needs Terraform).

    python3 -m unittest discover -s tools/tests
"""

import contextlib
import importlib.util
import io
import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest

try:
    import yaml  # noqa: F401
except ImportError:
    yaml = None

HERE = pathlib.Path(__file__).parent

# Plain keys: whether yamldecode may give another text for them
KEYS = {
    "app": False, "www-1": False, "1password": False, "10": False, "0": False, "-1": False, "_dmarc": False,
    "on": True, "On": True, "yes": True, "y": True, "Y": True, "n": True, "no": True, "off": True, "true": True,
    "null": True, "~": True, "010": True, "1e3": True, "1.10": True, "0x1f": True, "1_000": True, ".inf": True,
    "nan": False, "inf": False, "Infinity": False, "-inf": False, "0b101": False, "1:20": False,
    "0o17": True, "+1": True, ".5": True, "2001-12-14": True,
}


@unittest.skipIf(yaml is None, "PyYAML is not installed")
class YamlCheckTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("yaml_check", HERE.parent / "yaml-check.py")
        self.check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.check)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def run_check(self, text):
        path = pathlib.Path(self.dir.name) / "records.ezdns.yaml"
        path.write_text(text)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = self.check.main([str(path)])
        return status, out.getvalue()

    def test_repeated_name_and_attribute(self):
        status, out = self.run_check('records:\n  app:\n    A: [{content: "192.0.2.1"}]\n  app:\n    TXT: [{content: "new"}]\n')
        self.assertEqual(status, 1)
        self.assertIn(":4: the key records.app is repeated (first at line 2)", out)
        status, out = self.run_check('records:\n  app:\n    A: [{content: "192.0.2.1", proxied: true, proxied: false}]\n')
        self.assertEqual(status, 1)
        self.assertIn("records.app.A[0].proxied is repeated", out)
        # The output names keys, not values
        self.assertNotIn("192.0.2.1", out)

    def test_one_name_in_two_types_and_in_two_groups_passes(self):
        text = ('records:\n  app:\n    A: [{content: "192.0.2.1"}]\n    TXT: [{content: "new"}]\n'
                'record_groups:\n  web:\n    records:\n      app: {A: [{content: "192.0.2.2"}]}\n'
                '  mail:\n    records:\n      app: {MX: [{content: "mx.example.net"}]}\n')
        self.assertEqual(self.run_check(text), (0, ""))

    def test_keys_of_other_types(self):
        for key, change in KEYS.items():
            with self.subTest(key=key):
                status, out = self.run_check(f'records:\n  {key}:\n    A: [{{content: "192.0.2.1"}}]\n')
                self.assertEqual(status, int(change), out)
                # Quoted, every key stays as written
                self.assertEqual(self.run_check(f'records:\n  "{key}":\n    A: [{{content: "192.0.2.1"}}]\n'), (0, ""))

    def test_aliases_and_merge_keys(self):
        text = ('defaults: &d {ttl: 300}\nrecords:\n  app:\n    A: [{<<: *d, content: "192.0.2.1"}, {<<: *d, content: "192.0.2.2"}]\n')
        self.assertEqual(self.run_check(text), (0, ""))

    def test_unreadable_input(self):
        self.assertEqual(self.run_check("records: [unclosed\n")[0], 2)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.check.main([str(pathlib.Path(self.dir.name) / "missing.yaml")]), 2)

    @unittest.skipIf(shutil.which("terraform") is None, "Terraform is not installed")
    def test_keys_that_pass_keep_their_text_in_yamldecode(self):
        # What the check lets through must reach the module as written
        path = pathlib.Path(self.dir.name) / "keys.yaml"
        # A null key fails yamldecode itself
        path.write_text("".join(f"{key}: 1\n" for key in KEYS if key not in ("null", "~")))
        result = subprocess.run(["terraform", "console"], input=f'jsonencode(keys(yamldecode(file("{path}"))))\n',
                                capture_output=True, text=True, cwd=self.dir.name, check=True)
        decoded = set(json.loads(json.loads(result.stdout.strip())))
        for key, change in KEYS.items():
            with self.subTest(key=key):
                if not change:
                    self.assertIn(key, decoded)
        # The ones it reports that do change
        for key in ("on", "y", "no", "010", "1e3", "1.10", "0o17", "+1", ".5", "2001-12-14"):
            self.assertNotIn(key, decoded)


if __name__ == "__main__":
    unittest.main()
