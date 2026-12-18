"""Yahoo!広告APIの疎通確認（鍵は表示しない）
  python tools/check_yahoo.py
report_src\\yahoo_token.txt を読んで、①アクセストークン ②広告アカウントの名前と通貨 ③12/4〜昨日のキャンペーン別の費用 を表示する。
失敗したら、エラーをそのまま表示する（推測で直さない）。
"""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import creds  # noqa: E402
import yahoo_ads as ya  # noqa: E402


def main():
    c = creds.yahoo()
    if not c:
        print('鍵が見つかりません：', os.path.join(creds.SRC, 'yahoo_token.txt'))
        sys.exit(1)
    print('読めた項目：', ', '.join(k for k, v in c.items() if v), '／足りない：', ', '.join(creds.missing(c)) or 'なし')
    if creds.missing(c):
        sys.exit(1)
    try:
        cl = ya.Client(c)
        print('① アクセストークン：OK', '（リフレッシュトークンが新しくなりました→保存し直しが必要）' if cl.refresh_changed else '')
        a = cl.account()
        print('② 広告アカウント：', a.get('accountName'), '／通貨：', a.get('currency') or a.get('currencyCode'),
              '／状態：', a.get('accountStatus'), '／APIバージョン：', cl.ver)
        y = dt.date.today() - dt.timedelta(days=1)
        tot = {}
        for d, name, cost, clk in cl.daily_campaign(dt.date(2026, 12, 4), y):
            t = tot.setdefault(name, [0, 0])
            t[0] += cost
            t[1] += clk
        print('③ 12/4〜昨日のキャンペーン別：')
        for name, (cost, clk) in tot.items():
            print('   ', name, '費用', round(cost), 'クリック', clk)
    except ya.YahooError as e:
        print('エラー：')
        print(e)
        sys.exit(1)


if __name__ == '__main__':
    main()
