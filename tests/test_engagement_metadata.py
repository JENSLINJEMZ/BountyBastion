import os
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost/test")
os.environ.setdefault("GATEWAY_ADMIN_TOKEN", "test")
os.environ.setdefault("AGENT_DISPATCH_TOKEN", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))
import database as db
from app import app
from fastapi.testclient import TestClient


RUN_ID = "123e4567-e89b-42d3-a456-426614174000"
OTHER_RUN_ID = "223e4567-e89b-42d3-a456-426614174000"
HEADERS = {"Authorization": "Bearer test"}


def cursor(*, rows=None, row=None):
    result = Mock()
    result.fetchall.return_value = rows or []
    result.fetchone.return_value = row
    return result


class EngagementMetadataTests(unittest.TestCase):
    def test_create_template_persists_validated_metadata(self):
        created = {
            "id": "0123456789abcdef",
            "name": "Staging review",
            "category": "internal_review",
            "description": "Owned staging environment",
            "built_in": False,
        }
        with patch("app.db.create_engagement_template", return_value=created) as create:
            response = TestClient(app).post(
                "/control/templates",
                headers=HEADERS,
                json={
                    "name": " Staging review ",
                    "category": "internal_review",
                    "description": " Owned staging environment ",
                },
            )
        self.assertEqual(response.status_code, 200)
        create.assert_called_once_with(
            "Staging review", "internal_review", "Owned staging environment"
        )

    def test_create_template_rejects_unknown_category(self):
        response = TestClient(app).post(
            "/control/templates",
            headers=HEADERS,
            json={"name": "Invalid", "category": "unrestricted"},
        )
        self.assertEqual(response.status_code, 400)

    def test_duplicate_template_name_returns_conflict(self):
        with patch("app.db.create_engagement_template", return_value=None):
            response = TestClient(app).post(
                "/control/templates",
                headers=HEADERS,
                json={"name": "Existing", "category": "bug_bounty"},
            )
        self.assertEqual(response.status_code, 409)

    def test_builtin_or_in_use_template_cannot_be_deleted(self):
        with patch("app.db.delete_engagement_template", return_value=False):
            response = TestClient(app).delete(
                "/control/templates/standard-web",
                headers=HEADERS,
            )
        self.assertEqual(response.status_code, 409)

    def test_run_cannot_be_related_to_itself(self):
        with patch("app.db.get_run", return_value={"id": RUN_ID}), patch(
            "app.db.add_run_relation"
        ) as add_relation:
            response = TestClient(app).post(
                f"/control/runs/{RUN_ID}/relations",
                headers=HEADERS,
                json={"related_run_id": RUN_ID, "relation_type": "related_to"},
            )
        self.assertEqual(response.status_code, 400)
        add_relation.assert_not_called()

    def test_follow_up_cycle_is_reported_as_bad_request(self):
        with patch(
            "app.db.get_run",
            side_effect=[{"id": RUN_ID}, {"id": OTHER_RUN_ID}],
        ), patch(
            "app.db.add_run_relation",
            side_effect=ValueError("follow-up relation would create a cycle"),
        ):
            response = TestClient(app).post(
                f"/control/runs/{RUN_ID}/relations",
                headers=HEADERS,
                json={"related_run_id": OTHER_RUN_ID, "relation_type": "follow_up_of"},
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("cycle", response.json()["detail"])

    def test_follow_up_cycle_is_rejected_before_insertion(self):
        conn = Mock()
        conn.execute.side_effect = [
            cursor(rows=[{"id": RUN_ID}, {"id": OTHER_RUN_ID}]),
            cursor(row={"cycle": True}),
        ]

        @contextmanager
        def fake_connection():
            yield conn

        with patch("database.connection", fake_connection):
            with self.assertRaisesRegex(ValueError, "cycle"):
                db.add_run_relation(RUN_ID, OTHER_RUN_ID, "follow_up_of")
        self.assertEqual(conn.execute.call_count, 2)

    def test_related_to_add_and_remove_use_canonical_order(self):
        conn = Mock()

        def execute(query, params=None):
            if query.startswith("SELECT id FROM runs"):
                return cursor(rows=[{"id": RUN_ID}, {"id": OTHER_RUN_ID}])
            if "INSERT INTO run_relations" in query:
                return cursor(row={"run_id": RUN_ID})
            return cursor(row={"run_id": RUN_ID})

        conn.execute.side_effect = execute

        @contextmanager
        def fake_connection():
            yield conn

        with patch("database.connection", fake_connection):
            self.assertTrue(db.add_run_relation(OTHER_RUN_ID, RUN_ID, "related_to"))
            self.assertTrue(db.remove_run_relation(OTHER_RUN_ID, RUN_ID, "related_to"))

        insert_call = next(
            call for call in conn.execute.call_args_list
            if "INSERT INTO run_relations" in call.args[0]
        )
        remove_call = next(
            call for call in conn.execute.call_args_list
            if "DELETE FROM run_relations" in call.args[0]
        )
        self.assertEqual(insert_call.args[1], (RUN_ID, OTHER_RUN_ID, "related_to"))
        self.assertEqual(remove_call.args[1], (RUN_ID, OTHER_RUN_ID, "related_to"))

    def test_run_creation_uses_selected_template_category(self):
        conn = Mock()
        conn.execute.side_effect = [
            cursor(row={"category": "internal_review"}),
            cursor(),
            cursor(),
        ]

        @contextmanager
        def fake_connection():
            yield conn

        run = {
            "id": RUN_ID,
            "program_url": "https://example.test",
            "platform": "hackerone",
            "handle": "example",
            "scope_path": "/unused/scope.json",
            "chat_id": "chat",
            "template_id": "0123456789abcdef",
        }
        with patch("database.connection", fake_connection), patch(
            "database.get_run", return_value=run
        ):
            db.create_run(run)

        insert_call = conn.execute.call_args_list[1]
        self.assertEqual(insert_call.args[1]["category"], "internal_review")
        self.assertEqual(insert_call.args[1]["template_id"], "0123456789abcdef")

    def test_run_creation_defaults_lab_runs_to_owned_lab_template(self):
        conn = Mock()
        conn.execute.side_effect = [
            cursor(row={"category": "owned_lab"}),
            cursor(),
            cursor(),
        ]

        @contextmanager
        def fake_connection():
            yield conn

        run = {
            "id": RUN_ID,
            "program_url": "https://lab.example.test",
            "platform": "lab",
            "handle": "lab",
            "scope_path": "/unused/scope.json",
            "chat_id": "chat",
        }
        with patch("database.connection", fake_connection), patch(
            "database.get_run", return_value=run
        ):
            db.create_run(run)

        self.assertEqual(conn.execute.call_args_list[0].args[1], ("owned-lab",))
        self.assertEqual(conn.execute.call_args_list[1].args[1]["category"], "owned_lab")


if __name__ == "__main__":
    unittest.main()
