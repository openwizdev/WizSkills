import importlib.util
from pathlib import Path
import unittest

SCRIPTS = Path(__file__).resolve().parent.parent / 'scripts'


def load_script(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LaunchFleetTestsDiscovery(unittest.TestCase):
    def test_session_harness_loads_from_standalone_test_file(self):
        session_tests = load_script('launch_fleet_test_session', 'test-session.py')
        self.assertTrue(issubclass(session_tests.Session, unittest.TestCase))
        self.assertTrue(hasattr(session_tests, 'FLEET_MD'))


if __name__ == '__main__':
    unittest.main()
