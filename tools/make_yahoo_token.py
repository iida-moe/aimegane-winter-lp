"""Yahoo!広告（LINEヤフー広告）APIの許可を出して、リフレッシュトークンを作る（最初の1回だけ）

  python tools/make_yahoo_token.py

前に用意するもの：report_src\\yahoo_token.txt に
  クライアントID: ...
  クライアントシークレット: ...
  広告アカウントID: ...
アプリの「リダイレクトURI（コールバックURL）」には http://localhost:8765/callback を登録しておく。

動き：ブラウザでYahoo!の許可画面が開く → Iさんが「同意」 → 戻ってきたコードでリフレッシュトークンをもらい、
yahoo_token.txt の最後に「リフレッシュトークン: …」を書き足す（画面には出さない）。
"""
import http.server
import json
import urllib.error
import os
import secrets
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import creds  # noqa: E402

PORT = 8765
REDIRECT = f'http://localhost:{PORT}/callback'
AUTH_URL = 'https://biz-oauth.yahoo.co.jp/oauth/v1/authorize'
TOKEN_URL = 'https://biz-oauth.yahoo.co.jp/oauth/v1/token'


def main():
    c = creds.yahoo() or {}
    if not c.get('client_id') or not c.get('client_secret'):
        print('yahoo_token.txt にクライアントIDとクライアントシークレットを書いてから動かしてください：',
              os.path.join(creds.SRC, 'yahoo_token.txt'))
        sys.exit(1)
    state = secrets.token_urlsafe(16)
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write('許可を受け取りました。このタブは閉じてOKです。'.encode('utf-8'))

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(('localhost', PORT), H)
    th = threading.Thread(target=srv.handle_request)
    th.start()
    url = AUTH_URL + '?' + urllib.parse.urlencode({
        'response_type': 'code', 'client_id': c['client_id'], 'redirect_uri': REDIRECT,
        'scope': 'yahooads', 'state': state})
    print('ブラウザで許可の画面を開きます。開かなければ、このURLをEdgeに貼ってください：')
    print(url)
    webbrowser.open(url)
    th.join(timeout=600)
    srv.server_close()

    if got.get('state') != state or 'code' not in got:
        print('許可を受け取れませんでした。戻ってきた内容：', {k: v for k, v in got.items() if k != 'code'})
        sys.exit(1)
    data = urllib.parse.urlencode({
        'grant_type': 'authorization_code', 'client_id': c['client_id'],
        'client_secret': c['client_secret'], 'redirect_uri': REDIRECT, 'code': got['code']}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(TOKEN_URL, data=data), timeout=60) as r:
            tok = json.loads(r.read())
    except urllib.error.HTTPError as e:
        print('エラー HTTP', e.code)
        print(creds.hide(e.read().decode('utf-8', 'replace'), c['client_secret'], got['code']))
        sys.exit(1)
    if 'refresh_token' not in tok:
        print('リフレッシュトークンが入っていませんでした：', creds.hide(json.dumps(tok, ensure_ascii=False),
                                                         tok.get('access_token', '')))
        sys.exit(1)
    with open(os.path.join(creds.SRC, 'yahoo_token.txt'), 'a', encoding='utf-8') as f:
        f.write('\nリフレッシュトークン: ' + tok['refresh_token'] + '\n')
    print('リフレッシュトークンを yahoo_token.txt に保存しました（表示はしません）。次は python tools/check_yahoo.py')


if __name__ == '__main__':
    main()
