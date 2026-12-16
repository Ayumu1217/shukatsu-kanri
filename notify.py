#!/usr/bin/env python3
"""Indeed 求人アラートメール（Gmail）を監視し、条件に合う求人を LINE Messaging API で通知する。"""

import os
import sqlite3
import sys
from dataclasses import dataclass

import anthropic
import requests

import indeed_gmail

LINE_PUSH_URL = "https://api.line.me/v2/bot/message/push"
DB_PATH = "seen_jobs.db"

# Gmail API（読み取り専用）の認証情報を入れる環境変数
GMAIL_ENV_NAMES = ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN")

_claude_client: anthropic.Anthropic | None = None


class NotifyError(Exception):
    """通常の実行を続けられない失敗。LINE で失敗を知らせる。"""


@dataclass
class RunResult:
    """1回の実行の集計。0件の日の LINE 通知に使う。"""

    fetched: int = 0      # メールから取り出せた求人
    judged: int = 0       # まだ見ていなかったので AI 判定した求人
    notified: int = 0     # LINE で通知した求人
    api_errors: int = 0   # AI 判定が API エラーになった求人（通知する側に倒している）

# システムプロンプト（毎回同じなのでプロンプトキャッシュを活用）
_AI_JUDGE_SYSTEM = """\
あなたは就職活動のアドバイザーです。
以下のユーザープロフィールに基づき、求人がユーザーに適しているか評価してください。

【ユーザープロフィール】
- 中央大学 経済学部 2年生
- AI・ビジネス職志望のインターン生
- 文系バックグラウンド（プログラミングは基礎〜中級程度）
- 特に AI活用・事業開発・企画 に強い関心がある
- マーケティング職は志望していない

【評価基準】（すべて満たすものだけ「適切」）
1. 大学生（特に文系2年生）がインターンとして参加できるか
2. 業務の中心が「AIの活用・AIプロダクト」「事業開発・新規事業」「事業企画・経営企画・サービス企画」のいずれかであるか
3. 経済学部生でも対応できる職種・業務内容か

【不適切とするもの】
- 業務の中心がマーケティング寄りのもの（プロモーション、広告運用、SNS運用、インバウンド・海外向けの情報発信、PR・広報、ブランディング、集客、コンテンツ制作など）
  ※「企画」と書かれていても、実態が販促・広告・SNSの企画であれば不適切
- 営業中心、エンジニア・デザイナーなどの専門職、事務・軽作業

【返答形式】
1行目に「適切」または「不適切」とだけ記載し、2行目以降に判断理由を1〜2文で記載してください。\
"""

def get_env(name: str) -> str:
    """環境変数を前後の空白（全角スペース・改行を含む）を除いて返す。

    Secrets 登録時に紛れ込んだ空白があると HTTP ヘッダーとして送れず、
    API 接続が失敗するため。
    """
    return os.environ.get(name, "").strip()


def init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS seen_jobs (job_id TEXT PRIMARY KEY, notified_at TEXT)"
    )
    conn.commit()


def is_seen(conn: sqlite3.Connection, job_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM seen_jobs WHERE job_id = ?", (job_id,)
    ).fetchone()
    return row is not None


def mark_seen(conn: sqlite3.Connection, job_id: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO seen_jobs (job_id, notified_at) VALUES (?, datetime('now'))",
        (job_id,),
    )
    conn.commit()


def _get_claude_client() -> anthropic.Anthropic:
    global _claude_client
    if _claude_client is None:
        _claude_client = anthropic.Anthropic(api_key=get_env("ANTHROPIC_API_KEY"))
    return _claude_client


def judge_job(title: str, description: str) -> tuple[bool, str]:
    """Claude APIで求人を判定し、(適切か, AIの返答全文) を返す。APIエラーはそのまま送出する。"""
    client = _get_claude_client()
    content = f"求人タイトル: {title}\n\n求人説明:\n{description[:3000]}"
    response = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=1024,
        thinking={"type": "adaptive"},
        output_config={"effort": "low"},
        system=[{
            "type": "text",
            "text": _AI_JUDGE_SYSTEM,
            "cache_control": {"type": "ephemeral"},
        }],
        messages=[{"role": "user", "content": content}],
    )
    text = next((b.text for b in response.content if b.type == "text"), "").strip()
    return text.startswith("適切"), text


def is_suitable_for_user(title: str, description: str) -> tuple[bool, bool]:
    """Claude APIで求人がユーザー（中央大学経済学部2年・AI/ビジネス志望インターン）に適切か判断する。

    (適切か, API エラーだったか) を返す。API 障害時は取りこぼさないよう適切として扱う。
    """
    try:
        result, _ = judge_job(title, description)
        print(f"AI判定: {'✓' if result else '✗'} {title[:40]}")
        return result, False
    except anthropic.APIError as exc:
        print(f"警告: Claude API エラー ({exc})", file=sys.stderr)
        return True, True


def send_line_push(channel_token: str, user_id: str, message: str) -> None:
    response = requests.post(
        LINE_PUSH_URL,
        headers={
            "Authorization": f"Bearer {channel_token}",
            "Content-Type": "application/json",
        },
        json={
            "to": user_id,
            "messages": [{"type": "text", "text": message}],
        },
        timeout=30,
    )
    response.raise_for_status()


def gmail_credentials() -> tuple[str, str, str] | None:
    """Gmail API の認証情報。1つでも未設定なら None。"""
    creds = tuple(get_env(name) for name in GMAIL_ENV_NAMES)
    return creds if all(creds) else None


def check_indeed_alerts(channel_token: str, user_id: str) -> RunResult:
    """Gmail に届いた Indeed 求人アラートメールの求人を AI 判定し、LINE 通知する。

    アラート自体がユーザーの検索条件で絞り込まれているため、キーワード判定は行わない。
    Gmail の認証情報がない・取得に失敗したときは NotifyError を送出する。
    """
    creds = gmail_credentials()
    if creds is None:
        raise NotifyError(f"Gmail の認証情報（{', '.join(GMAIL_ENV_NAMES)}）が未設定です")
    try:
        jobs = indeed_gmail.fetch_alert_jobs(*creds, query=get_env("GMAIL_QUERY") or indeed_gmail.DEFAULT_QUERY)
    except (requests.RequestException, RuntimeError) as exc:
        raise NotifyError(f"Indeed アラートメールの取得に失敗しました: {exc}") from exc

    result = RunResult(fetched=len(jobs))
    conn = sqlite3.connect(DB_PATH)
    try:
        init_db(conn)
        for job in jobs:
            jid = job.job_id
            if is_seen(conn, jid):
                continue
            result.judged += 1
            suitable, api_error = is_suitable_for_user(job.title, job.snippet)
            result.api_errors += api_error
            if not suitable:
                # 不適切と判定した求人も記録し、翌日以降に再判定しない
                mark_seen(conn, jid)
                continue

            detail = job.snippet[:80]
            message = f"【Indeed】\n{job.title}\n{detail}\n{job.url}"
            try:
                send_line_push(channel_token, user_id, message)
            except requests.RequestException as exc:
                raise NotifyError(f"LINE への送信に失敗しました: {exc}") from exc
            mark_seen(conn, jid)
            result.notified += 1
            print(f"Indeed通知: {job.title}")
    finally:
        conn.close()
    return result


def summary_message(result: RunResult) -> str | None:
    """0件の日・AI 判定でエラーが出た日に LINE へ送るまとめ。送る必要がなければ None。"""
    counts = f"メールの求人 {result.fetched} 件 / 新しく判定 {result.judged} 件"
    if result.api_errors:
        return (
            "【求人通知】注意\n"
            f"AI 判定で {result.api_errors} 件エラーが出ました。"
            "取りこぼさないよう、該当の求人は通知しています。\n"
            f"（{counts} / 通知 {result.notified} 件）"
        )
    if result.notified == 0:
        if result.fetched == 0:
            detail = "Indeed のアラートメールが届いていませんでした。"
        elif result.judged == 0:
            detail = "届いた求人はすべて確認済みのものでした。"
        else:
            detail = "新しい求人はありましたが、条件に合うものはありませんでした。"
        return f"【求人通知】今日は 0 件でした\n{detail}\n（{counts}）"
    return None


def failure_message(error: Exception) -> str:
    text = str(error)[:300]
    return (
        "【求人通知】実行に失敗しました\n"
        f"{text}\n"
        "GitHub Actions のログを確認してください。"
    )


def _mark_failure_notified() -> None:
    """失敗を LINE で知らせ済みだとワークフローに伝える（二重に知らせないため）。"""
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as f:
            f.write("failure_notified=true\n")


def run_notify(channel_token: str, user_id: str) -> int:
    """通常の実行。0件の日と失敗した日も LINE で知らせる。終了コードを返す。"""
    try:
        result = check_indeed_alerts(channel_token, user_id)
    except Exception as exc:  # noqa: BLE001 失敗の種類によらず LINE で知らせたい
        print(f"エラー: {type(exc).__name__}: {exc}", file=sys.stderr)
        try:
            send_line_push(channel_token, user_id, failure_message(exc))
            _mark_failure_notified()
        except requests.RequestException as line_exc:
            print(f"エラー: 失敗の通知も LINE に送れませんでした: {line_exc}", file=sys.stderr)
        return 1

    print(f"完了: Indeed {result.notified} 件を通知しました（{result}）")
    message = summary_message(result)
    if message:
        try:
            send_line_push(channel_token, user_id, message)
        except requests.RequestException as exc:
            print(f"エラー: まとめを LINE に送れませんでした: {exc}", file=sys.stderr)
            return 1
    return 0


def run_gmail_test() -> None:
    """Gmail からアラートを読み、取り出せた求人を表示するだけ（LINE 通知・AI 判定・DB 記録なし）。"""
    creds = gmail_credentials()
    if creds is None:
        print(f"エラー: {', '.join(GMAIL_ENV_NAMES)} のいずれかが未設定です", file=sys.stderr)
        sys.exit(1)
    query = get_env("GMAIL_QUERY") or indeed_gmail.DEFAULT_QUERY
    print(f"検索条件: {query}")
    try:
        jobs = indeed_gmail.fetch_alert_jobs(*creds, query=query)
    except (requests.RequestException, RuntimeError) as exc:
        print(f"失敗: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"取り出せた求人: {len(jobs)} 件")
    # どの種類のメールから来た求人か分かるよう、件名ごとにまとめて表示する
    by_subject: dict[str, list] = {}
    for job in jobs:
        by_subject.setdefault(job.subject or "（件名なし）", []).append(job)
    for subject, group in by_subject.items():
        print(f"\n■ メール件名: {subject}（{len(group)} 件）")
        for job in group:
            print(f"- {job.title}\n  会社: {job.company or '（不明）'}\n  {job.snippet[:100]}\n  ID: {job.job_id}")
    print("成功: Gmail に接続できました")


# AI判定テスト用のサンプル求人: (タイトル, 説明, 期待する判定)
_SAMPLE_JOBS = [
    (
        "【長期インターン】生成AIを活用した新規事業の企画アシスタント募集（文系歓迎）",
        "東京のAIスタートアップで、生成AIを使った新規サービスの企画・市場調査・"
        "競合分析を担当していただきます。大学1〜3年生歓迎、文系出身の先輩も多数在籍。"
        "週3日・1日5時間から、リモート併用可。",
        True,
    ),
    (
        "グローバルな舞台で様々なプロモーションに携わる！学生インターン募集！",
        "海外向けSNSアカウントの運用、広告クリエイティブの企画、インフルエンサー施策など"
        "プロモーション業務全般をお任せします。大学生歓迎、未経験OK。",
        False,
    ),
]


def run_ai_test() -> None:
    """サンプル求人でAI判定だけを行い、APIキーと判定基準を確認する（LINE通知・DB記録なし）。"""
    key = get_env("ANTHROPIC_API_KEY")
    if not key:
        print("エラー: 環境変数 ANTHROPIC_API_KEY が設定されていません", file=sys.stderr)
        sys.exit(1)
    raw = os.environ.get("ANTHROPIC_API_KEY", "")
    if raw != key:
        print("注意: ANTHROPIC_API_KEY の前後に空白が含まれていました（自動で除去しました）")

    mismatches = 0
    for title, description, expected in _SAMPLE_JOBS:
        print(f"\nサンプル求人: {title}")
        try:
            result, text = judge_job(title, description)
        except anthropic.APIError as exc:
            print(f"失敗: Claude API エラー ({type(exc).__name__}: {exc})", file=sys.stderr)
            sys.exit(1)
        ok = result == expected
        mismatches += not ok
        print(f"AI判定: {'✓ 適切' if result else '✗ 不適切'}（期待: {'適切' if expected else '不適切'} → {'一致' if ok else '不一致'}）")
        print(f"AIの返答:\n{text}")

    print("\n成功: APIキーは有効です")
    if mismatches:
        print(f"注意: {mismatches} 件で判定が期待と異なりました。判定基準（_AI_JUDGE_SYSTEM）の見直しが必要かもしれません")
    else:
        print("判定基準: すべて期待どおりです")


def main() -> None:
    if "--ai-test" in sys.argv:
        run_ai_test()
        return
    if "--gmail-test" in sys.argv:
        run_gmail_test()
        return

    channel_token = get_env("LINE_CHANNEL_TOKEN")
    user_id = get_env("LINE_USER_ID")
    if not channel_token:
        print("エラー: 環境変数 LINE_CHANNEL_TOKEN が設定されていません", file=sys.stderr)
        sys.exit(1)
    if not user_id:
        print("エラー: 環境変数 LINE_USER_ID が設定されていません", file=sys.stderr)
        sys.exit(1)
    if not get_env("ANTHROPIC_API_KEY"):
        print("エラー: 環境変数 ANTHROPIC_API_KEY が設定されていません", file=sys.stderr)
        sys.exit(1)

    sys.exit(run_notify(channel_token, user_id))


if __name__ == "__main__":
    main()
