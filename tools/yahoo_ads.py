"""Yahoo!広告（検索広告）API の小さな道具。鍵は画面・ログに出さない。

  アクセストークン … リフレッシュトークンから1時間有効のものをもらう（biz-oauth.yahoo.co.jp）
  レポート       … ReportDefinitionService で「日×キャンペーン」の費用・クリック数をCSVでもらう
APIのバージョン（v◯◯）は環境変数 YAHOO_API_VERSION。なければ新しい順に試して、動いたものを使う。
"""
import csv
import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

import creds

TOKEN_URL = 'https://biz-oauth.yahoo.co.jp/oauth/v1/token'
BASE = 'https://ads-search.yahooapis.jp/api/{ver}/'
TRY_VERSIONS = ['v20', 'v19', 'v18', 'v17', 'v16', 'v15', 'v14', 'v13']


class YahooError(Exception):
    pass


def _post(url, data, headers, secrets):
    req = urllib.request.Request(url, data=data, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8', 'replace')
        raise YahooError(f'HTTP {e.code} {url}\n' + creds.hide(body, *secrets)) from None


def access_token(c):
    data = urllib.parse.urlencode({
        'grant_type': 'refresh_token', 'client_id': c['client_id'],
        'client_secret': c['client_secret'], 'refresh_token': c['refresh_token']}).encode()
    secrets = (c['client_secret'], c['refresh_token'])
    _, body = _post(TOKEN_URL, data, {'Content-Type': 'application/x-www-form-urlencoded'}, secrets)
    obj = json.loads(body)
    if 'access_token' not in obj:
        raise YahooError('アクセストークンがもらえませんでした\n' + creds.hide(json.dumps(obj, ensure_ascii=False), *secrets))
    # リフレッシュトークンが新しくなる方式なら、保存し直しが必要（GitHubのシークレットも）
    obj['_refresh_changed'] = bool(obj.get('refresh_token')) and obj.get('refresh_token') != c['refresh_token']
    return obj


class Client:
    def __init__(self, c, ver=None):
        self.c = c
        tok = access_token(c)
        self.token = tok['access_token']
        self.refresh_changed = tok['_refresh_changed']
        self.ver = ver or os.environ.get('YAHOO_API_VERSION')

    def _headers(self):
        h = {'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'}
        h['x-z-base-account-id'] = str(self.c.get('base_account_id') or self.c['account_id'])
        return h

    def call(self, path, body, raw=False):
        """path 例 'AccountService/get'。バージョンが決まっていなければ新しい順に試す"""
        vers = [self.ver] if self.ver else TRY_VERSIONS
        last = None
        for v in vers:
            try:
                _, res = _post(BASE.format(ver=v) + path, json.dumps(body).encode(), self._headers(),
                               (self.token, self.c['client_secret'], self.c['refresh_token']))
            except YahooError as e:
                if not self.ver and str(e).startswith('HTTP 404'):
                    last = e
                    continue  # このバージョンはもう無い／まだ無い
                raise
            self.ver = v
            if raw:
                return res
            obj = json.loads(res)
            errs = obj.get('errors') or [x for x in (obj.get('rval') or {}).get('values', []) if x.get('errors')]
            if errs:
                raise YahooError(f'{path} でエラー\n' + json.dumps(errs, ensure_ascii=False, indent=1))
            return obj
        raise last or YahooError('使えるAPIのバージョンが見つかりませんでした')

    def account(self):
        r = self.call('AccountService/get', {'accountIds': [int(self.c['account_id'])]})
        return r['rval']['values'][0]['account']

    def daily_campaign(self, d1, d2):
        """[(date, キャンペーン名, 費用, クリック数)] を返す"""
        acc = int(self.c['account_id'])
        r = self.call('ReportDefinitionService/add', {'accountId': acc, 'operand': [{
            'reportName': f'auto_{d1:%Y%m%d}_{d2:%Y%m%d}_{int(time.time())}',
            'reportType': 'CAMPAIGN',
            'reportDateRangeType': 'CUSTOM_DATE',
            'dateRange': {'startDate': f'{d1:%Y%m%d}', 'endDate': f'{d2:%Y%m%d}'},
            'fields': ['DAY', 'CAMPAIGN_NAME', 'COST', 'CLICKS'],
            'reportDownloadFormat': 'CSV', 'reportDownloadEncode': 'UTF8',
            'reportIncludeDeleted': 'TRUE', 'reportSkipReportSummary': 'TRUE',
            'reportLanguage': 'EN',
        }]})
        job = r['rval']['values'][0]['reportDefinition']['reportJobId']
        for _ in range(60):  # 最大5分待つ
            g = self.call('ReportDefinitionService/get', {'accountId': acc, 'reportJobIds': [job]})
            st = g['rval']['values'][0]['reportDefinition'].get('reportJobStatus')
            if st == 'COMPLETED':
                break
            if st in ('FAILED', 'CANCELED'):
                raise YahooError('レポート作成に失敗：' + json.dumps(g, ensure_ascii=False))
            time.sleep(5)
        else:
            raise YahooError('レポートが5分たってもできませんでした')
        raw = self.call('ReportDefinitionService/download', {'accountId': acc, 'reportJobId': job}, raw=True)
        try:
            self.call('ReportDefinitionService/remove', {'accountId': acc, 'operand': [{'reportJobId': job}]})
        except YahooError:
            pass  # 片づけに失敗しても集計には関係ない
        return parse_csv(raw.decode('utf-8-sig'))


def parse_csv(text):
    import datetime as dt
    rows = list(csv.reader(io.StringIO(text)))
    head = None
    out = []
    for r in rows:
        low = [x.strip().lower() for x in r]
        if head is None:
            if any(x in ('day', '日') for x in low):
                head = low
            continue
        if len(r) < len(head):
            continue
        rec = dict(zip(head, r))
        day = rec.get('day') or rec.get('日')
        try:
            d = dt.date.fromisoformat(day.replace('/', '-')[:10]) if '-' in day or '/' in day else \
                dt.datetime.strptime(day, '%Y%m%d').date()
        except (ValueError, AttributeError):
            continue  # 合計の行など
        name = rec.get('campaign name') or rec.get('campaign_name') or rec.get('キャンペーン名') or ''
        cost = float((rec.get('cost') or rec.get('コスト') or '0').replace(',', '') or 0)
        clk = int(float((rec.get('clicks') or rec.get('クリック数') or '0').replace(',', '') or 0))
        out.append((d, name, cost, clk))
    if head is None:
        raise YahooError('レポートのCSVの形が想定とちがいます（先頭）：\n' + text[:500])
    return out
