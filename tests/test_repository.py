import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class RepositorySmokeTests(unittest.TestCase):
    def test_python_sources_compile(self):
        for folder in ('src', 'integrations', 'robot_agents'):
            for path in (ROOT / folder).rglob('*.py'):
                with self.subTest(path=path):
                    ast.parse(path.read_text(encoding='utf-8'), filename=str(path))

    def test_essential_assets(self):
        for path in ['src/smart_intersection/static/index.html', 'config/scenarios/occluded_left_turn.json', 'robot_agents/rosmaster_1/movement_test.py', 'robot_agents/rosmaster_2/movement_test.py']:
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file())

if __name__ == '__main__': unittest.main()
