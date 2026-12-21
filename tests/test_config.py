import unittest
from pathlib import Path

from agent_org.config import ConfigError, Organization


ROOT = Path(__file__).resolve().parents[1]


class OrganizationConfigTests(unittest.TestCase):
    def setUp(self):
        self.org = Organization.load(ROOT / "agents.json")

    def test_config_has_requested_specialists(self):
        self.assertEqual(len(self.org.agents), 10)
        self.assertIn("engineering", self.org.agents)
        self.assertIn("qa_security", self.org.agents)

    def test_routes_configurably_to_multiple_agents(self):
        agents, kind = self.org.route("Build a product feature and test security")
        self.assertEqual(agents, ["product_manager", "engineering", "qa_security"])
        self.assertEqual(kind, "product,engineering")

    def test_no_match_uses_strategy_fallback(self):
        agents, kind = self.org.route("Help me think through this")
        self.assertEqual(agents, ["strategy"])
        self.assertEqual(kind, "general")

    def test_unknown_requested_agent_is_rejected(self):
        with self.assertRaises(ConfigError):
            self.org.route("anything", ["made_up"])


if __name__ == "__main__":
    unittest.main()
