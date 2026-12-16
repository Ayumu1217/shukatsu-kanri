"""notify の 0件・失敗時の LINE 通知のテスト（ネットワークには接続しない）。

実行: python -m unittest discover tests
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import notify  # noqa: E402
from indeed_gmail import AlertJob  # noqa: E402
from notify import NotifyError, RunResult, run_notify, summary_message  # noqa: E402


def job(title: str) -> AlertJob:
    return AlertJob(title=title, url=f"https://example.com/{title}", snippet_parts=["株式会社テスト 東京都 千代田区"])


class SummaryMessageTest(unittest.TestCase):
    def test_no_message_when_notified(self):
        self.assertIsNone(summary_message(RunResult(fetched=5, judged=2, notified=1)))

    def test_zero_without_mail(self):
        msg = summary_message(RunResult())
        self.assertIn("0 件", msg)
        self.assertIn("アラートメールが届いていません", msg)

    def test_zero_all_seen(self):
        msg = summary_message(RunResult(fetched=4, judged=0))
        self.assertIn("すべて確認済み", msg)

    def test_zero_none_suitable(self):
        msg = summary_message(RunResult(fetched=4, judged=3))
        self.assertIn("条件に合うものはありません", msg)
        self.assertIn("新しく判定 3 件", msg)

    def test_api_errors_reported_even_when_notified(self):
        msg = summary_message(RunResult(fetched=3, judged=3, notified=2, api_errors=2))
        self.assertIn("エラー", msg)
        self.assertIn("2 件", msg)


class CheckIndeedAlertsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patches = [
            mock.patch.object(notify, "DB_PATH", os.path.join(tmp.name, "seen.db")),
            mock.patch.object(notify, "gmail_credentials", return_value=("id", "secret", "token")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_counts(self):
        jobs = [job("A"), job("B"), job("C")]
        verdicts = {"A": (True, False), "B": (False, False), "C": (True, True)}
        with mock.patch.object(notify.indeed_gmail, "fetch_alert_jobs", return_value=jobs), \
             mock.patch.object(notify, "is_suitable_for_user", side_effect=lambda t, d: verdicts[t]), \
             mock.patch.object(notify, "send_line_push") as push:
            result = notify.check_indeed_alerts("tok", "user")
            self.assertEqual(result, RunResult(fetched=3, judged=3, notified=2, api_errors=1))
            self.assertEqual(push.call_count, 2)

            # 2回目は全部確認済み
            push.reset_mock()
            result = notify.check_indeed_alerts("tok", "user")
            self.assertEqual(result, RunResult(fetched=3, judged=0, notified=0))
            push.assert_not_called()

    def test_missing_credentials_is_failure(self):
        with mock.patch.object(notify, "gmail_credentials", return_value=None):
            with self.assertRaises(NotifyError):
                notify.check_indeed_alerts("tok", "user")

    def test_fetch_error_is_failure(self):
        with mock.patch.object(notify.indeed_gmail, "fetch_alert_jobs", side_effect=RuntimeError("token expired")):
            with self.assertRaisesRegex(NotifyError, "token expired"):
                notify.check_indeed_alerts("tok", "user")


class RunNotifyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = os.path.join(tmp.name, "github_output")
        p = mock.patch.dict(os.environ, {"GITHUB_OUTPUT": self.output})
        p.start()
        self.addCleanup(p.stop)

    def read_output(self) -> str:
        if not os.path.exists(self.output):
            return ""
        with open(self.output, encoding="utf-8") as f:
            return f.read()

    def test_zero_day_sends_summary(self):
        with mock.patch.object(notify, "check_indeed_alerts", return_value=RunResult(fetched=2, judged=2)), \
             mock.patch.object(notify, "send_line_push") as push:
            self.assertEqual(run_notify("tok", "user"), 0)
        push.assert_called_once()
        self.assertIn("0 件", push.call_args.args[2])

    def test_normal_day_sends_nothing_extra(self):
        with mock.patch.object(notify, "check_indeed_alerts", return_value=RunResult(fetched=2, judged=2, notified=1)), \
             mock.patch.object(notify, "send_line_push") as push:
            self.assertEqual(run_notify("tok", "user"), 0)
        push.assert_not_called()

    def test_failure_sends_line_and_marks_output(self):
        with mock.patch.object(notify, "check_indeed_alerts", side_effect=NotifyError("Gmail 取得失敗")), \
             mock.patch.object(notify, "send_line_push") as push:
            self.assertEqual(run_notify("tok", "user"), 1)
        push.assert_called_once()
        self.assertIn("失敗", push.call_args.args[2])
        self.assertIn("Gmail 取得失敗", push.call_args.args[2])
        self.assertIn("failure_notified=true", self.read_output())

    def test_unexpected_error_also_notified(self):
        with mock.patch.object(notify, "check_indeed_alerts", side_effect=ValueError("想定外")), \
             mock.patch.object(notify, "send_line_push") as push:
            self.assertEqual(run_notify("tok", "user"), 1)
        push.assert_called_once()

    def test_line_down_leaves_output_unmarked(self):
        # LINE にも送れなかったときは、ワークフローの最後のステップに知らせを任せる
        with mock.patch.object(notify, "check_indeed_alerts", side_effect=NotifyError("x")), \
             mock.patch.object(notify, "send_line_push", side_effect=requests.ConnectionError("down")):
            self.assertEqual(run_notify("tok", "user"), 1)
        self.assertNotIn("failure_notified", self.read_output())


if __name__ == "__main__":
    unittest.main()
