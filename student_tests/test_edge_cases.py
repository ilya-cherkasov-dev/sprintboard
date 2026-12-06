"""Мои проверки граничных случаев и неизменности данных после отказа."""
from datetime import timedelta

from django.utils import timezone

from acceptance.base import APICase


class EdgeCaseTests(APICase):
    def setUp(self):
        super().setUp()
        self.p = self.project()
        self.add_member(self.p)
        self.project_url = f'/api/projects/{self.p["id"]}/'

    def test_empty_patch_is_rejected_for_project_and_task(self):
        task = self.task(self.p)
        self.api("PATCH", self.project_url, {}, status=400, error="invalid_fields")
        self.api("PATCH", self.task_url(task), {}, status=400, error="invalid_fields")
        self.assertEqual(self.api("GET", self.project_url), self.p)
        self.assertEqual(len(self.events(task)), 1)

    def test_archived_flag_must_be_boolean(self):
        for value in ("true", 1, None):
            with self.subTest(value=value):
                self.api("PATCH", self.project_url, {"archived": value}, status=400, error="invalid_value")
        self.assertIs(self.api("GET", self.project_url)["archived"], False)

    def test_member_of_archived_project_still_reads_everything(self):
        task = self.task(self.p)
        self.api("PATCH", self.project_url, {"archived": True})
        self.as_user(self.member)
        self.api("GET", self.project_url)
        for suffix in ("members/", "tasks/", "summary/"):
            self.api("GET", self.project_url + suffix)
        for suffix in ("", "comments/", "history/"):
            self.api("GET", self.task_url(task, suffix))
        # Участнику архив не даёт права управлять проектом: сначала 403.
        self.api("PATCH", self.project_url, {"archived": False}, status=403, error="forbidden")

    def test_removed_reporter_loses_delete_right_but_keeps_authorship(self):
        self.as_user(self.member)
        task = self.task(self.p)
        self.as_user(self.owner)
        self.api("DELETE", f'{self.project_url}members/{self.member.pk}/', status=204)
        self.as_user(self.member)
        self.api("DELETE", self.task_url(task), status=404, error="not_found")
        self.as_user(self.owner)
        self.assertEqual(self.api("GET", self.task_url(task))["reporter_id"], self.member.pk)

    def test_outsider_patch_leaves_no_trace(self):
        task = self.task(self.p)
        self.as_user(self.outsider)
        self.api("PATCH", self.task_url(task), {"title": "Hacked"}, status=404, error="not_found")
        self.api("PATCH", self.project_url, {"name": "Hacked"}, status=404, error="not_found")
        self.as_user(self.owner)
        self.assertEqual(self.api("GET", self.task_url(task)), task)
        self.assertEqual(self.api("GET", self.project_url)["name"], "Website")
        self.assertEqual(len(self.events(task)), 1)

    def test_due_today_is_not_overdue(self):
        today = timezone.localdate().isoformat()
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        self.task(self.p, due_date=today)
        self.task(self.p, due_date=tomorrow)
        url = self.project_url + "tasks/"
        self.assertEqual(self.api("GET", url, {"overdue": "true"})["count"], 0)
        self.assertEqual(self.api("GET", url, {"overdue": "false"})["count"], 2)

    def test_summary_rejects_any_query(self):
        for params in ({"page": 1}, {"page_size": 5}, {"status": "todo"}):
            with self.subTest(params=params):
                self.api("GET", self.project_url + "summary/", params, status=400, error="invalid_query")

    def test_noop_transition_attempt_keeps_updated_at(self):
        task = self.task(self.p)
        self.move(task, "todo", status=409, error="invalid_transition")
        self.assertEqual(self.api("GET", self.task_url(task))["updated_at"], task["updated_at"])

    def test_patch_records_only_changed_fields(self):
        task = self.task(self.p, priority="low", due_date="2030-01-01")
        self.api("PATCH", self.task_url(task), {"priority": "low", "due_date": "2030-02-01", "description": ""})
        event = self.events(task)[-1]
        self.assertEqual(event["kind"], "task_updated")
        self.assertEqual(event["data"], {"changes": {"due_date": {"old": "2030-01-01", "new": "2030-02-01"}}})
