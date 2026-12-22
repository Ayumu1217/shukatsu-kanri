"""Gmail に届く Indeed 求人アラートメールから求人を取り出す。

Indeed の求人ページには直接アクセスせず、Indeed 公式のアラートメール
（自分の Gmail 宛て）を Gmail API（読み取り専用）で読むだけにしている。
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlparse

import requests

TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"

# Indeed からのメールのうち直近数日分を対象にする（重複は seen_jobs.db で除外）
DEFAULT_QUERY = "from:indeed newer_than:3d"
MAX_MESSAGES = 20
SNIPPET_LIMIT = 400

# 求人ではないリンク（フッター・設定など）の文言
_NON_JOB_TEXTS = (
    "配信停止", "登録解除", "設定", "プライバシー", "利用規約", "ヘルプ",
    "求人を見る", "すべての求人", "すべて表示", "もっと見る", "詳細を見る", "アプリ",
    "履歴書", "ジョブアラート", "求人情報を見る", "求人を検索",
    "unsubscribe", "privacy", "terms", "help", "settings", "view all",
)


@dataclass
class AlertJob:
    title: str
    url: str
    snippet_parts: list[str] = field(default_factory=list)
    subject: str = ""  # 取り出し元のメールの件名

    @property
    def snippet(self) -> str:
        text = re.sub(r"\s+", " ", " ".join(self.snippet_parts)).strip()
        # メール最後の求人は次の求人リンクがないため、フッターの文言まで続いてしまう
        match = _FOOTER.search(text)
        if match:
            text = text[:match.start()].rstrip()
        return text[:SNIPPET_LIMIT]

    @property
    def company(self) -> str:
        """概要の冒頭から会社名を取り出す。

        メールの形式は2種類ある:
          「会社名 [評価] - 勤務地 ...」（区切りの " - " あり）
          「会社名 [評価] 勤務地 ...」（区切りなし。勤務地の手前までを会社名とする）
        """
        snippet = self.snippet
        head = snippet.split(" - ", 1)[0] if " - " in snippet else ""
        # " - " の手前に都道府県などの勤務地があれば、それは会社名の直後の区切りではない
        # （フッターなど抜粋の後ろのほうにある " - "）ので、勤務地で切り出す
        if not head or _COMPANY_BEFORE_REGION.match(head):
            # 都道府県・在宅などで探し、見つからなければ市区町村で探す
            # （会社名に「〜市」などが入っていても、都道府県があればそちらを優先する）
            match = _COMPANY_BEFORE_REGION.match(snippet) or _COMPANY_BEFORE_CITY.match(snippet)
            head = match.group(1) if match else ""
        return re.sub(r"\s+\d(\.\d)?$", "", head).strip()  # 末尾の評価（例: 3.3）を除く

    @property
    def job_id(self) -> str:
        """タイトル＋会社名で識別する。

        リンク内の求人キー（jk）はメールの形式によって有無が変わり、
        概要の文面もメールごとに変わるため、どちらも識別には使わない
        （同じ求人が別の求人として扱われ、重複通知になるのを防ぐ）。
        会社名が取れないときだけ jk で代用する。
        """
        company = self.company
        if not company:
            jk = _find_jk(self.url)
            if jk:
                return f"indeed:{jk}"
        return f"indeed-mail:{self.title}|{company}"


# 区切り " - " のない形式で、勤務地の手前までを会社名として取る。
# 勤務地は1語として現れる（直後が空白か文末）ものだけを認める。
# 「株式会社 東京都市開発」のように地名で始まる会社名を勤務地と取り違えないため。
_RATING = r"(?:\d(?:\.\d)?\s+)?"  # 会社名の後ろの評価（例: 3.3）
_WORD_END = r"(?=\s|$)"
_COMPANY_BEFORE_REGION = re.compile(
    r"^(.+?)\s+" + _RATING
    + r"(?:北海道|東京都|京都府|大阪府|\S{2,3}県"
    + r"|(?:フル|完全|一部)?(?:リモート|在宅)(?:勤務|ワーク)?|テレワーク|全国|海外)"
    + _WORD_END
)
_COMPANY_BEFORE_CITY = re.compile(
    r"^(.+?)\s+" + _RATING + r"\S{1,4}[市区町村郡]" + _WORD_END
)

# アラートメールのフッターの書き出し（ここから後ろは求人の抜粋に含めない）
_FOOTER = re.compile(r"求人情報を見る\s*[:：]|このメールは他人と共有しないでください")


def _find_jk(url: str) -> str:
    """URL（転送用 URL に埋め込まれた URL も含む）から jk パラメータを探す。"""
    try:
        query = parse_qs(urlparse(url).query)
    except ValueError:
        return ""
    if query.get("jk"):
        return query["jk"][0]
    for values in query.values():
        for value in values:
            if value.startswith("http") and value != url:
                found = _find_jk(value)
                if found:
                    return found
    return ""


def _is_job_link(href: str, text: str) -> bool:
    host = urlparse(href).netloc.lower()
    if "indeed" not in host:
        return False
    if len(text) < 6:
        return False
    lower = text.lower()
    if lower == "indeed":  # ロゴのリンク
        return False
    return not any(word in lower for word in _NON_JOB_TEXTS)


class _AlertParser(HTMLParser):
    """リンク文言を求人タイトル、その後ろの文章を会社名・勤務地・概要として集める。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.jobs: list[AlertJob] = []
        self._href: str | None = None
        self._link_text: list[str] = []
        self._current: AlertJob | None = None
        self._skip_depth = 0  # <style>/<script> の中身は無視する

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("style", "script"):
            self._skip_depth += 1
        elif tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._link_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("style", "script") and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "a" and self._href is not None:
            text = re.sub(r"\s+", " ", "".join(self._link_text)).strip()
            if _is_job_link(self._href, text):
                if not any(job.title == text for job in self.jobs):
                    self._current = AlertJob(title=text, url=self._href)
                    self.jobs.append(self._current)
                else:
                    self._current = None
            self._href = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if self._href is not None:
            self._link_text.append(data)
        elif self._current is not None and len(self._current.snippet) < SNIPPET_LIMIT:
            self._current.snippet_parts.append(data)


def parse_alert_html(html: str) -> list[AlertJob]:
    parser = _AlertParser()
    parser.feed(html)
    return parser.jobs


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _find_part(payload: dict, mime_type: str) -> str:
    """メール本文（MIME の入れ子）から指定した種類の部分を探して返す。"""
    data = (payload.get("body") or {}).get("data")
    if payload.get("mimeType") == mime_type and data:
        return _decode(data)
    for part in payload.get("parts") or []:
        found = _find_part(part, mime_type)
        if found:
            return found
    return ""


def _find_html(payload: dict) -> str:
    """HTML 部分を優先して返す。HTML がなければテキスト部分を簡易 HTML 化する。"""
    html = _find_part(payload, "text/html")
    if html:
        return html
    text = _find_part(payload, "text/plain")
    # テキストのみのメール: 「タイトル行の次の行の URL」をリンクとして扱う
    return re.sub(
        r"(.+?)\s*\n\s*(https?://\S+)",
        lambda m: f'<a href="{m.group(2)}">{unescape(m.group(1))}</a>\n',
        text,
    )


def get_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    response = requests.post(
        TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    if response.status_code != 200:
        raise RuntimeError(f"Gmail のトークン更新に失敗しました: {response.status_code} {response.text[:200]}")
    return response.json()["access_token"]


def fetch_alert_jobs(
    client_id: str,
    client_secret: str,
    refresh_token: str,
    query: str = DEFAULT_QUERY,
) -> list[AlertJob]:
    """Gmail から Indeed アラートメールを読み、含まれる求人を返す（新しいメール順）。"""
    token = get_access_token(client_id, client_secret, refresh_token)
    headers = {"Authorization": f"Bearer {token}"}

    response = requests.get(
        f"{GMAIL_API}/messages",
        headers=headers,
        params={"q": query, "maxResults": MAX_MESSAGES},
        timeout=30,
    )
    response.raise_for_status()
    messages = response.json().get("messages", [])

    jobs: list[AlertJob] = []
    seen: set[str] = set()
    for message in messages:
        detail = requests.get(
            f"{GMAIL_API}/messages/{message['id']}",
            headers=headers,
            params={"format": "full"},
            timeout=30,
        )
        detail.raise_for_status()
        payload = detail.json().get("payload", {})
        subject = next(
            (h.get("value", "") for h in payload.get("headers", []) if h.get("name", "").lower() == "subject"),
            "",
        )
        html = _find_html(payload)
        for job in parse_alert_html(html):
            job.subject = subject
            if job.job_id not in seen:
                seen.add(job.job_id)
                jobs.append(job)
    return jobs
