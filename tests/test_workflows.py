import json
import unittest
from pathlib import Path


class WorkflowTests(unittest.TestCase):
    def test_exports_have_valid_internal_references(self):
        root = Path(__file__).resolve().parents[1] / "n8n" / "workflows"
        files = sorted(root.glob("*.json"))
        self.assertEqual(len(files), 4)
        for path in files:
            with self.subTest(path=path.name):
                workflow = json.loads(path.read_text())
                self.assertFalse(workflow["active"])
                names = {node["name"] for node in workflow["nodes"]}
                self.assertEqual(len(names), len(workflow["nodes"]))
                for name, outputs in workflow["connections"].items():
                    self.assertIn(name, names)
                    for group in outputs.get("main", []):
                        for edge in group:
                            self.assertIn(edge["node"], names)

    def test_telegram_polling_and_expected_webhooks(self):
        root = Path(__file__).resolve().parents[1] / "n8n" / "workflows"
        workflows = [json.loads(path.read_text()) for path in root.glob("*.json")]
        webhook_triggers = [node for workflow in workflows for node in workflow["nodes"] if node["type"] == "n8n-nodes-base.telegramTrigger"]
        self.assertEqual(len(webhook_triggers), 0)
        schedules = [node for workflow in workflows for node in workflow["nodes"] if node["type"] == "n8n-nodes-base.scheduleTrigger"]
        self.assertEqual(len(schedules), 0)
        paths = {node["parameters"].get("path") for workflow in workflows for node in workflow["nodes"] if node["type"] == "n8n-nodes-base.webhook"}
        self.assertEqual(paths, {"bug-bounty-telegram", "bug-bounty-dispatch", "bug-bounty-collect", "bug-bounty-report", "bug-bounty-decision"})
        for workflow in workflows:
            for node in workflow["nodes"]:
                if node["type"] == "n8n-nodes-base.webhook":
                    self.assertTrue(node.get("webhookId"), f"missing webhookId on {node['name']}")

    def test_active_telegram_nodes_have_credentials_and_help(self):
        root = Path(__file__).resolve().parents[1] / "n8n" / "workflows"
        workflows = [json.loads(path.read_text()) for path in root.glob("*.json")]
        telegram_nodes = [node for workflow in workflows for node in workflow["nodes"] if node["type"] == "n8n-nodes-base.telegram"]
        self.assertTrue(telegram_nodes)
        for node in telegram_nodes:
            self.assertNotEqual(node["credentials"]["telegramApi"]["id"], "SET_IN_N8N")
        intake = next(workflow for workflow in workflows if workflow["id"] == "PollAIntake00002")
        self.assertIn("Send Telegram Help", {node["name"] for node in intake["nodes"]})
        self.assertIn("Help Command?", intake["connections"])
        confirmation = next(node for node in intake["nodes"] if node["id"] == "a-confirm")
        self.assertEqual(confirmation["parameters"]["chatId"], "={{ $('Route Telegram Update').item.json.chat_id }}")
        self.assertIn("Scope intake failed", confirmation["parameters"]["text"])
        for node_id in ("a-create-h1", "a-create-bc", "a-create-it"):
            node = next(node for node in intake["nodes"] if node["id"] == node_id)
            self.assertEqual(node["onError"], "continueRegularOutput")
        self.assertIn("Authorized Lab Host?", intake["connections"])
        for node_name in ("List Agents Command?", "Status Command?", "Report Command?"):
            self.assertIn(node_name, intake["connections"])
        node_names = {node["name"] for node in intake["nodes"]}
        self.assertTrue({
            "Get Agent Jobs", "Get Agent Job Status", "Get Completed Agent Report",
            "Send Agent Job List", "Send Agent Job Status", "Send Completed Agent Report",
        }.issubset(node_names))
        router = next(node for node in intake["nodes"] if node["id"] == "a-parse")["parameters"]["jsCode"]
        self.assertIn(r"/^\/target\s+(https:\/\/\S+)(?:\s+([a-z0-9][a-z0-9_-]{1,39}))?\s*$/", router)
        target_request_bodies = [
            node["parameters"]["jsonBody"]
            for node in intake["nodes"]
            if node["type"] == "n8n-nodes-base.httpRequest"
            and "/control/runs" in node["parameters"].get("url", "")
        ]
        self.assertTrue(target_request_bodies)
        self.assertTrue(all("template_id: $json.template_id" in body for body in target_request_bodies))
        help_text = next(node for node in intake["nodes"] if node["id"] == "a-help")["parameters"]["text"]
        self.assertIn("[TEMPLATE_ID]", help_text)
        self.assertIn("do not change scope or agent behavior", help_text)
        self.assertIn(r"/^\/listagents\s*$/", router)
        self.assertIn(r"/^\/status\s+([0-9a-f-]{36})\s*$/", router)
        self.assertIn(r"/^\/report\s+([0-9a-f-]{36})\s*$/", router)
        self.assertIn("/control/agents/", " ".join(
            node["parameters"].get("url", "")
            for node in intake["nodes"]
            if node["type"] == "n8n-nodes-base.httpRequest"
        ))
        reporting = next(workflow for workflow in workflows if workflow["id"] == "D20t8XVeugchzsNO")
        self.assertIn("Authorized Lab Run?", reporting["connections"])
        self.assertIn("Send Run Completion Receipt", {node["name"] for node in reporting["nodes"]})

    def test_dispatch_stops_before_collection_when_run_is_paused_or_cancelled(self):
        root = Path(__file__).resolve().parents[1] / "n8n" / "workflows"
        workflow = json.loads((root / "B_dispatch.json").read_text())
        node_names = {node["name"] for node in workflow["nodes"]}
        self.assertIn("Run Paused or Cancelled?", node_names)
        self.assertIn("Notify Run Paused or Cancelled", node_names)
        self.assertEqual(
            workflow["connections"]["Run Specialists Sequentially + Lateral Review"]["main"][0][0]["node"],
            "Run Paused or Cancelled?",
        )
        branches = workflow["connections"]["Run Paused or Cancelled?"]["main"]
        self.assertEqual(branches[0][0]["node"], "Notify Run Paused or Cancelled")
        self.assertEqual(branches[1][0]["node"], "Trigger Collection and Validation Gate")

    def test_telegram_callback_fits_limit(self):
        callback = f"a:{'0' * 8}-0000-0000-0000-{'0' * 12}:0123456789abcdef"
        self.assertLessEqual(len(callback.encode()), 64)


if __name__ == "__main__":
    unittest.main()
