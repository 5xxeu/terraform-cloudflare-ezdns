"""The steps of scripts/bench-api.py fail on what they should not time."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('bench_api', Path(__file__).resolve().parents[2] / 'scripts/bench-api.py')
bench_api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench_api)


class BenchApiTest(unittest.TestCase):
    def run_with(self, status, *args):
        with tempfile.TemporaryDirectory() as tmp:
            terraform = Path(tmp) / 'terraform'
            terraform.write_text(f'#!/bin/sh\nexit {status}\n')
            terraform.chmod(0o755)
            env = {**os.environ, 'PATH': f'{tmp}{os.pathsep}{os.environ["PATH"]}'}
            return bench_api.run(list(args), tmp, env)

    def test_plan_with_changes_after_the_apply_fails(self):
        self.assertGreaterEqual(self.run_with(0, 'plan', '-detailed-exitcode'), 0)
        with self.assertRaisesRegex(SystemExit, 'plans changes after the apply'):
            self.run_with(2, 'plan', '-detailed-exitcode')
        with self.assertRaisesRegex(SystemExit, 'failed'):
            self.run_with(1, 'plan', '-detailed-exitcode')

    def test_steady_plan_asks_for_the_exit_code(self):
        source = (Path(__file__).resolve().parents[2] / 'scripts/bench-api.py').read_text()
        self.assertIn('("plan, nothing to change", ["plan", "-lock=false", "-detailed-exitcode"', source)


if __name__ == '__main__':
    unittest.main()
