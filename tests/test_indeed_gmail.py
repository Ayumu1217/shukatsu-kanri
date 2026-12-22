"""indeed_gmail の会社名の切り出しと求人 ID のテスト。

実行: python -m unittest discover tests
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from indeed_gmail import AlertJob, parse_alert_html  # noqa: E402


def company_of(snippet: str) -> str:
    return AlertJob(title="t", url="", snippet_parts=[snippet]).company


# (概要の冒頭, 期待する会社名)
COMPANY_CASES = [
    # 他の都道府県
    ("株式会社テスト 神奈川県 横浜市 西区 時給 1,500円", "株式会社テスト"),
    ("株式会社テスト 3.5 大阪府 大阪市 北区", "株式会社テスト"),
    ("株式会社テスト 北海道 札幌市", "株式会社テスト"),
    ("株式会社テスト 京都府 京都市", "株式会社テスト"),
    ("合同会社サンプル 鹿児島県 鹿児島市", "合同会社サンプル"),
    ("サンプル株式会社 和歌山県", "サンプル株式会社"),
    ("サンプル株式会社 愛知県 名古屋市 中区", "サンプル株式会社"),
    # 市区町村から始まる
    ("株式会社テスト 横浜市 西区", "株式会社テスト"),
    ("株式会社テスト 渋谷区 渋谷 時給 1,500円", "株式会社テスト"),
    ("株式会社テスト 4.0 千代田区", "株式会社テスト"),
    ("株式会社テスト 西多摩郡 瑞穂町", "株式会社テスト"),
    # 在宅・リモートなど
    ("株式会社テスト 在宅 時給 1,500円", "株式会社テスト"),
    ("株式会社テスト 在宅勤務", "株式会社テスト"),
    ("株式会社テスト フルリモート", "株式会社テスト"),
    ("株式会社テスト 一部リモート", "株式会社テスト"),
    ("株式会社テスト テレワーク", "株式会社テスト"),
    ("株式会社テスト 全国", "株式会社テスト"),
    # 会社名にスペース・地名が入る
    ("株式会社 Infodeliver 2.3 東京都 品川区", "株式会社 Infodeliver"),
    ("株式会社 東京都市開発 東京都 新宿区", "株式会社 東京都市開発"),
    ("東京都住宅供給公社 東京都 新宿区", "東京都住宅供給公社"),
    ("株式会社 未来都市 東京都 港区", "株式会社 未来都市"),
    ("横浜市場株式会社 神奈川県 横浜市", "横浜市場株式会社"),
    # 区切り " - " のある形式
    ("株式会社 Infodeliver 2.3 - 東京都 品川区", "株式会社 Infodeliver"),
    ("幽霊株式会社 - 大阪府 大阪市", "幽霊株式会社"),
    ("株式会社テスト - 在宅", "株式会社テスト"),
    # 抜粋の後ろのほうに " - " がある（会社名の直後の区切りではない）
    ("株式会社テスト 東京都 港区 時給 1,500円 - 未経験歓迎", "株式会社テスト"),
    # 勤務地が見つからない → 空（jk かタイトルで識別する）
    ("株式会社テスト 時給 1,500円", ""),
]


class CompanyTest(unittest.TestCase):
    def test_company_cases(self) -> None:
        for snippet, expected in COMPANY_CASES:
            with self.subTest(snippet=snippet):
                self.assertEqual(company_of(snippet), expected)

    def test_known_limitation_city_word_in_company_without_prefecture(self) -> None:
        # 既知の制限: 都道府県がなく市区町村から始まる場合、会社名の中の「〜市」で切れてしまう
        self.assertEqual(company_of("株式会社 未来都市 横浜市 西区"), "株式会社")


class JobIdTest(unittest.TestCase):
    def test_same_job_has_same_id_in_both_email_formats(self) -> None:
        old = parse_alert_html(
            '<a href="https://cts.indeed.com/v3/aaa">業務効率化・AI活用のインターン(秋葉原)</a>'
            "<div>幽霊株式会社 - 東京都 千代田区</div>"
        )
        new = parse_alert_html(
            '<a href="https://jp.indeed.com/rc/clk?jk=4f805393ff9a3588">業務効率化・AI活用のインターン(秋葉原)</a>'
            "<div>幽霊株式会社 東京都 千代田区 この求人にカンタン応募</div>"
        )
        self.assertEqual(old[0].job_id, new[0].job_id)

    def test_last_job_in_mail_does_not_take_footer(self) -> None:
        # メール最後の求人は次の求人リンクがないので、フッターの文言まで抜粋に続いてしまう。
        # フッターの " - " を会社名の区切りと取り違え、勤務地・給与まで会社名に入っていた。
        footer = (
            "求人情報を見る: - このメールは他人と共有しないでください "
            "このメールには、あなたのためにカスタマイズされたリンクが含まれています"
        )
        jobs = parse_alert_html(
            '<a href="https://cts.indeed.com/v3/a">人事・採用担当【学生インターン】</a>'
            "<div>株式会社テスト 東京都 千代田区 月給 30万円 この求人にカンタン応募 3 日前</div>"
            '<a href="https://cts.indeed.com/v3/b">【採用/マネージャー候補】採用人事</a>'
            "<div>株式会社D4cプレミアム 東京都 港区 月給 375,240円 以上 この求人にカンタン応募 34 日前</div>"
            f"<p>{footer}</p>"
        )
        self.assertEqual([j.company for j in jobs], ["株式会社テスト", "株式会社D4cプレミアム"])
        self.assertNotIn("このメール", jobs[1].snippet)
        self.assertTrue(jobs[1].snippet.endswith("34 日前"))

        # 同じ求人がメールの途中にあるとき（フッターなし）と同じ ID になる
        middle = parse_alert_html(
            '<a href="https://cts.indeed.com/v3/c">【採用/マネージャー候補】採用人事</a>'
            "<div>株式会社D4cプレミアム 東京都 港区 月給 375,240円 以上 この求人にカンタン応募 33 日前</div>"
            '<a href="https://cts.indeed.com/v3/d">営業アシスタント【学生インターン】</a><div>株式会社別 大阪府</div>'
        )
        self.assertEqual(jobs[1].job_id, middle[0].job_id)

    def test_non_job_links_are_skipped(self) -> None:
        jobs = parse_alert_html(
            '<a href="https://jp.indeed.com/">Indeed</a>'
            '<a href="https://jp.indeed.com/q-x">「未経験歓迎 正社員」の求人を検索</a>'
            '<a href="https://cts.indeed.com/v3/z">求人をすべて表示</a>'
            '<a href="https://cts.indeed.com/v3/y">ジョブアラートの管理</a>'
        )
        self.assertEqual(jobs, [])


if __name__ == "__main__":
    unittest.main()
