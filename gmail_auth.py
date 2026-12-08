#!/usr/bin/env python3
"""Gmail API（読み取り専用）のリフレッシュトークンを取得する、初回だけ使うスクリプト。

使い方:
    python gmail_auth.py <Google Cloud からダウンロードした OAuth クライアントの JSON>

ブラウザで Google にログインして許可すると、GitHub Secrets に登録する
3つの値（GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / GMAIL_REFRESH_TOKEN）が表示される。
表示された値は他人に見せないこと。JSON ファイルもリポジトリに入れないこと。
"""

import base64
import hashlib
import http.server
import json
import secrets
import sys
import webbrowser
from urllib.parse import parse_qs, urlencode, urlparse

import requests

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


def load_client(path: str) -> tuple[str, str]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    info = data.get("installed") or data.get("web")
    if not info:
        sys.exit("エラー: OAuth クライアントの JSON ではないようです（種類は「デスクトップアプリ」で作成してください）")
    return info["client_id"], info["client_secret"]


def wait_for_code(state: str) -> tuple[http.server.HTTPServer, int, dict[str, str]]:
    """認可コードを一度だけ受け取るローカルサーバーを用意する（ポートは空いているものを自動選択）。"""
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            query = parse_qs(urlparse(self.path).query)
            if query.get("state", [""])[0] != state:
                result["error"] = "state が一致しません"
            elif "error" in query:
                result["error"] = query["error"][0]
            else:
                result["code"] = query.get("code", [""])[0]
            body = "認証が完了しました。このタブを閉じてターミナルに戻ってください。" if "code" in result else f"失敗: {result.get('error')}"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, *args) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    return server, port, result


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    client_id, client_secret = load_client(sys.argv[1])

    state = secrets.token_urlsafe(16)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()

    server, port, result = wait_for_code(state)
    redirect_uri = f"http://127.0.0.1:{port}"
    url = AUTH_URL + "?" + urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    print("ブラウザで Google の許可画面を開きます。開かない場合は次の URL を開いてください:\n" + url)
    webbrowser.open(url)
    server.handle_request()
    server.server_close()

    if "code" not in result:
        sys.exit(f"エラー: 認証に失敗しました（{result.get('error', '不明')}）")

    response = requests.post(TOKEN_URL, data={
        "client_id": client_id,
        "client_secret": client_secret,
        "code": result["code"],
        "code_verifier": verifier,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }, timeout=30)
    if response.status_code != 200:
        sys.exit(f"エラー: トークン取得に失敗しました: {response.text[:300]}")
    refresh_token = response.json().get("refresh_token")
    if not refresh_token:
        sys.exit("エラー: リフレッシュトークンが返されませんでした。Google アカウントの「サードパーティ アクセス」からこのアプリを削除して再実行してください")

    print("\n以下の3つを GitHub の Secrets に登録してください（他人に見せないこと）:")
    print(f"GMAIL_CLIENT_ID     = {client_id}")
    print(f"GMAIL_CLIENT_SECRET = {client_secret}")
    print(f"GMAIL_REFRESH_TOKEN = {refresh_token}")


if __name__ == "__main__":
    main()
