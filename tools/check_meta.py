"""メタ広告APIの疎通確認（鍵は表示しない）
  python tools/check_meta.py
report_src\\meta_token.txt を読んで、①トークンの有効期限と権限 ②広告アカウントの名前と通貨 ③昨日までのウィンターの費用 を表示する。
失敗したら、エラーをそのまま表示する（推測で直さない）。
"""
import datetime as dt
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import creds  # noqa: E402

VER = os.environ.get('META_API_VERSION', 'v24.0')
ACCOUNT = os.environ.get('META_AD_ACCOUNT', 'act_104139073451603')


def get(tok, path, **q):
    q['access_token'] = tok
    url = f'https://graph.facebook.com/{VER}/{path}?' + urllib.parse.urlencode(q)
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        print(f'エラー HTTP {e.code}（{path}）')
        print(creds.hide(e.read().decode('utf-8', 'replace'), tok))
        sys.exit(1)


def main():
    tok = creds.meta_token()
    if not tok:
        print('鍵が見つかりません：', os.path.join(creds.SRC, 'meta_token.txt'))
        sys.exit(1)
    print('鍵を読みました（長さ', len(tok), '文字）')

    d = get(tok, 'debug_token', input_token=tok).get('data', {})
    exp = d.get('expires_at')
    print('① 有効：', d.get('is_valid'), '／期限：', '無期限' if exp == 0 else dt.datetime.fromtimestamp(exp) if exp else '不明',
          '／権限：', ', '.join(d.get('scopes', [])) or '不明', '／種類：', d.get('type'))

    a = get(tok, ACCOUNT, fields='name,currency,account_status')
    print('② 広告アカウント：', a.get('name'), '／通貨：', a.get('currency'), '／状態：', a.get('account_status'))

    y = dt.date.today() - dt.timedelta(days=1)
    r = get(tok, f'{ACCOUNT}/insights', level='campaign', fields='campaign_name,spend,inline_link_clicks',
            time_range=json.dumps({'since': '2026-12-04', 'until': y.isoformat()}))
    print('③ 12/4〜昨日のキャンペーン別：')
    for row in r.get('data', []):
        print('   ', row.get('campaign_name'), '費用', row.get('spend'), 'リンクのクリック', row.get('inline_link_clicks'))


if __name__ == '__main__':
    main()
