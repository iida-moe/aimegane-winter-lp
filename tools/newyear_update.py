"""ニューイヤーフェア＋下取り供養祭 レポートの自動更新

  python tools/newyear_update.py            … 各媒体の数字を集めて report/newyear.enc を作り直す
  python tools/newyear_update.py --dry-run  … 書きこまずに表示だけ

- 毎回、期間の最初から前の日までを全部取り直す（手入力の行はない）。初日だけは「今日の途中」の数字を入れる
- 人数はGA4のアクティブユーザー。合計と媒体ごとは期間まとめ（同じ人は1人）、日ごとはその日の人数
- 広告費：Google＝GA4に入っている広告の費用／メタ＝MetaのAPI／Yahoo!＝広告スクリプトが書くシート
- 取れなかった媒体は、前に取れた数字を残す。1回も取れていなければ空欄（0円にはしない）
- 売上（sales_by_date）はPCのデータライザーから別に入れるので、ここでは消さない
"""
import concurrent.futures as cf
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import report_crypt as rc  # noqa: E402
import report_update as ru  # noqa: E402

ga, ga_a = ru.ga, ru.ga_a
LP, NEWS = 'lp-newyear2027', 'news_event/11838'
START, END = dt.date(2026, 12, 28), dt.date(2027, 1, 24)
S_END = dt.date(2027, 2, 19)          # 下取りの広告の最終日
ADS = ['meta', 'pmax', 'gsearch', 'ysearch']
KEYS = ADS + ['free']
NAMES = {'meta': 'メタ', 'pmax': 'P-MAX', 'gsearch': 'Google検索', 'ysearch': 'Yahoo!検索'}
# 1日の予算（12/27に設定）と、28日間の試算（ニューイヤー広告_ファネル試算_1228.xlsx）
BUDGET = {'meta': 2200, 'pmax': 4800, 'gsearch': 1200, 'ysearch': 2400}
PLAN = {'lp': 3188, 'form': 76, 'done': 8.9, 'map': 200, 'web': 53, 'shop': 155,
        'lp_by': {'meta': 1067, 'pmax': 863, 'gsearch': 68, 'ysearch': 605, 'free': 585}}
S_BUDGET = 2800
# LPの人数と予約は、LINEを配信した12/27 18:30から数える（広告費と試算は12/28から）。それより前は公開前の確認なので入れない
EVE = dt.date(2026, 12, 27)
EVE_RX = r'20261227(18[3-5]\d|19\d\d|2[0-3]\d\d)|202612(28|29|3\d)\d{4}|2027\d{8}'
# 12/27 18:30〜24:00 の確定した数字（BigQuery・LPのユーザー数だけGA4）。もう変わらない
EVE_NIGHT = {'date': '2026-12-27', 'lp': 354, 'form': 15, 'done': 5}
# 12/28からの人数に足す分。12/28〜29にも同じことをした人は、二重にならないように引いてある
EVE_ADD = {'form': 14, 'menu': 11, 'date': 8, 'done': 5, 'web': 14, 'shop': 9, 'map': 0}
ENC = os.path.join(rc.OUT, 'newyear.enc')


def bucket(camp, sm=''):
    c = (camp or '').lower().replace(' ', '').replace('　', '')
    sm = (sm or '').lower().replace(' ', '')
    if c == 'p-maxアイメガネ' or c.endswith('_pmax') or c == '(cross-network)':
        return 'pmax'
    if 'アイメガネsem' in c or c == 'newyear2027_gsearch':
        return 'gsearch'
    if c == 'newyear2027_meta':
        return 'meta'
    if c == 'newyear2027_search' or sm == 'yahoo/cpc':
        return 'ysearch'
    return 'free'


def free_kind(sm, camp, landing):
    """広告以外：HPを通った人は、HPの手前でどこを踏んできたかで分ける"""
    s = (sm or '').lower()
    if s.startswith('line'):
        return 'LINE'
    if 'haihaimail' in s:
        return 'メルマガ'
    if 'google_business_profile' in s:
        return 'Googleビジネスプロフィール'
    if (camp or '').startswith('shitadori2027'):
        return '下取りの広告'
    if s.endswith(('/ cpc', '/ paid_social', '/ pmax')):
        return '別の広告（訪問サービスなど）'
    if landing and landing != '(not set)' and LP not in landing:
        return 'HPのバナー・お知らせ'
    return 'そのほか'


def report(dims, mets, d1, d2, flt=None):
    res = ga.BetaAnalyticsDataClient().run_report(ga.RunReportRequest(
        property=ru.PROPERTY, date_ranges=[ga.DateRange(start_date=d1.isoformat(), end_date=d2.isoformat())],
        dimensions=[ga.Dimension(name=x) for x in dims], metrics=[ga.Metric(name=x) for x in mets],
        dimension_filter=flt, limit=20000))
    return [([v.value for v in r.dimension_values], [float(v.value) for v in r.metric_values]) for r in res.rows]


def all_of(*fs):
    return ga.FilterExpression(and_group=ga.FilterExpressionList(expressions=list(fs)))


def from_eve(*fs):
    return all_of(ga.FilterExpression(filter=ga.Filter(field_name='dateHourMinute', string_filter=ga.Filter.StringFilter(
        match_type=ga.Filter.StringFilter.MatchType.FULL_REGEXP, value=EVE_RX))), *fs)


def f_event(name):
    return ga_a.FunnelFilterExpression(funnel_event_filter=ga_a.FunnelEventFilter(event_name=name))


def f_param(event, param, value, kind='EXACT'):
    return ga_a.FunnelFilterExpression(funnel_event_filter=ga_a.FunnelEventFilter(
        event_name=event, funnel_parameter_filter_expression=ga_a.FunnelParameterFilterExpression(
            funnel_parameter_filter=ga_a.FunnelParameterFilter(
                event_parameter_name=param, string_filter=ga_a.StringFilter(match_type=kind, value=value)))))


def funnel(steps, last, pick):
    """期間まとめのファネル。各段の（合計, 分けた人数）を返す"""
    res = ga_a.AlphaAnalyticsDataClient().run_funnel_report(ga_a.RunFunnelReportRequest(
        property=ru.PROPERTY, date_ranges=[ga_a.DateRange(start_date=START.isoformat(), end_date=last.isoformat())],
        funnel=ga_a.Funnel(steps=[ga_a.FunnelStep(name='s', filter_expression=s) for s in steps]),
        funnel_breakdown=ga_a.FunnelBreakdown(
            breakdown_dimension=ga_a.Dimension(name='sessionCampaignName'), limit=15)))
    out = [[0, {}] for _ in steps]
    for r in res.funnel_table.rows:
        i = int(r.dimension_values[0].value.split('.')[0]) - 1
        c, v = r.dimension_values[1].value, int(r.metric_values[0].value)
        if c == 'RESERVED_TOTAL':
            out[i][0] = v
        else:
            k = pick(c)
            out[i][1][k] = out[i][1].get(k, 0) + v
    for tot, by in out:                       # 15種類に入りきらなかった人は「広告以外」へ
        by['free'] = by.get('free', 0) + max(0, tot - sum(by.values()))
    return out


def together(jobs):
    """{名前: 関数} を4つずつ同時に動かして {名前: 結果} を返す"""
    with cf.ThreadPoolExecutor(4) as ex:
        fs = {k: ex.submit(f) for k, f in jobs.items()}
        return {k: f.result() for k, f in fs.items()}


def days(a, b):
    return [a + dt.timedelta(days=i) for i in range((b - a).days + 1)]


def newyear(old, last, meta, yahoo):
    lpf = f_param('page_view', 'page_location', LP, 'CONTAINS')
    lists = {'main': [lpf] + [f_event(e) for e in ('qualification_view', 'booking_menu_selected',
                                                   'booking_date_selected', 'booking_complete')],
             # 予約の数は、日ごとと同じ数え方（LP→フォーム→予約）。メニューや日時の記録がぬけた予約も数える
             'fin': [lpf, f_event('qualification_view'), f_event('booking_complete')],
             'map': [lpf, f_param('lp_cta_click', 'cta_location', 'store_map')],
             'web': [lpf, f_param('lp_cta_click', 'cta_location', 'store_web')],
             'shop': [lpf, f_event('店舗ページ')]}
    res = together({k: (lambda v=v: funnel(v, last, bucket)) for k, v in lists.items()})
    steps = res['main']
    got = {'lp': steps[0], 'form': steps[1], 'done': res['fin'][2], **{k: res[k][1] for k in ('map', 'web', 'shop')}}
    total = {k: v[0] for k, v in got.items()}
    by = {k: {m: v[1].get(k, 0) for m, v in got.items()} for k in KEYS}

    on_lp = ru._contains('pagePath', LP)
    kinds = {}
    for (sm, camp, land), (n,) in report(['sessionSourceMedium', 'sessionCampaignName', 'landingPage'],
                                         ['activeUsers'], EVE, last, from_eve(on_lp)):
        if bucket(camp, sm) == 'free' and n:
            k = free_kind(sm, camp, land)
            kinds[k] = kinds.get(k, 0) + int(n)

    rows = {d: {'date': d.isoformat(), 'lp': 0, 'form': 0, 'done': 0, 'map': 0,
                'ads': {k: None for k in ADS}, 'clicks': {k: None for k in ADS}} for d in days(START, last)}
    day = lambda s: dt.datetime.strptime(s, '%Y%m%d').date()
    for (d,), (n,) in report(['date'], ['activeUsers'], START, last, on_lp):
        rows[day(d)]['lp'] = int(n)
    for (d,), (n,) in report(['date'], ['activeUsers'], START, last, all_of(
            on_lp, ru._exact('eventName', 'lp_cta_click'), ru._exact('customEvent:cta_location', 'store_map'))):
        rows[day(d)]['map'] = int(n)
    for r in rows.values():
        r['ads'].update({'pmax': 0, 'gsearch': 0})
        r['clicks'].update({'pmax': 0, 'gsearch': 0})
    for (d, camp), (cost, clk) in report(['date', 'sessionGoogleAdsCampaignName'],
                                         ['advertiserAdCost', 'advertiserAdClicks'], START, last):
        k = next((key for sub, key in ru.GADS_MAP if sub in camp), None)
        if k:
            rows[day(d)]['ads'][k] += round(cost)
            rows[day(d)]['clicks'][k] += int(clk)
    before = {r['date']: r for r in (old or {}).get('daily', [])}
    for key, per in (('meta', meta), ('ysearch', yahoo)):
        for d, r in rows.items():
            if per is not None:
                r['ads'][key], r['clicks'][key] = per.get(d, (None, None))
            elif r['date'] in before:
                r['ads'][key], r['clicks'][key] = before[r['date']]['ads'][key], before[r['date']]['clicks'][key]
    # フォームと予約は、その日のうちにLP→フォーム→予約と進んだ人。4日より前は数字が固まっているので前の値を使う
    todo = [d for d, r in rows.items() if r['date'] not in before or (last - d).days < 4]
    fresh = together({d: (lambda d=d: day_funnel(lpf, d)) for d in todo})
    for d, r in rows.items():
        r['form'], r['done'] = fresh[d] if d in fresh else (before[r['date']]['form'], before[r['date']]['done'])
    for k in ADS:
        for x, src in (('spend', 'ads'), ('clicks', 'clicks')):
            v = [r[src][k] for r in rows.values() if r[src][k] is not None]
            by[k][x] = sum(v) if v else None
    n = len(rows)
    whole = {k: v + EVE_ADD[k] for k, v in {**total, 'menu': steps[2][0], 'date': steps[3][0]}.items() if k in EVE_ADD}
    whole['lp'] = int(sum(m[0] for _, m in report([], ['activeUsers'], EVE, last, from_eve(on_lp))))
    return {'start': START.isoformat(), 'end': END.isoformat(), 'days': (END - START).days + 1, 'done_days': n,
            'budget': BUDGET, 'plan': PLAN, 'total': total, 'all': whole, 'eve': EVE_NIGHT, 'by': by, 'free_kinds': kinds,
            'steps': [s[0] for s in steps], 'daily': list(rows.values())}


def day_funnel(lpf, d):
    res = ga_a.AlphaAnalyticsDataClient().run_funnel_report(ga_a.RunFunnelReportRequest(
        property=ru.PROPERTY, date_ranges=[ga_a.DateRange(start_date=d.isoformat(), end_date=d.isoformat())],
        funnel=ga_a.Funnel(steps=[ga_a.FunnelStep(name='s', filter_expression=x) for x in
                                  (lpf, f_event('qualification_view'), f_event('booking_complete'))])))
    v = {r.dimension_values[0].value[0]: int(r.metric_values[0].value) for r in res.funnel_table.rows}
    return v.get('2', 0), v.get('3', 0)


def shitadori(old, last, meta):
    page = f_param('page_view', 'page_location', NEWS, 'CONTAINS')
    pick = lambda c: 'ad' if c.startswith('shitadori2027') else 'free'
    got = together({k: (lambda f=f: funnel([page, f], last, pick)) for k, f in {
        'form': f_event('qualification_view'), 'shop': f_event('店舗ページ'),
        'lp': f_param('page_view', 'page_location', LP, 'CONTAINS'), 'done': f_event('booking_complete')}.items()})
    ad, al = {'view': got['form'][0][1].get('ad', 0)}, {'view': got['form'][0][0]}
    for k, v in got.items():
        ad[k], al[k] = v[1][1].get('ad', 0), v[1][0]
    rows = {d: {'date': d.isoformat(), 'view': 0, 'ad': 0, 'spend': None, 'clicks': None} for d in days(START, last)}
    pg = ru._contains('pagePath', NEWS)
    for (d,), (n,) in report(['date'], ['activeUsers'], START, last, pg):
        rows[dt.datetime.strptime(d, '%Y%m%d').date()]['view'] = int(n)
    for (d,), (n,) in report(['date'], ['activeUsers'], START, last, all_of(
            pg, ru._contains('sessionCampaignName', 'shitadori2027'))):
        rows[dt.datetime.strptime(d, '%Y%m%d').date()]['ad'] = int(n)
    before = {r['date']: r for r in (old or {}).get('daily', [])}
    for d, r in rows.items():
        if meta is not None:
            r['spend'], r['clicks'] = meta.get(d, (None, None))
        elif r['date'] in before:
            r['spend'], r['clicks'] = before[r['date']]['spend'], before[r['date']]['clicks']
    s = lambda k: sum(r[k] or 0 for r in rows.values()) if any(r[k] is not None for r in rows.values()) else None
    return {'end': S_END.isoformat(), 'days': (S_END - START).days + 1, 'done_days': len(rows), 'budget': S_BUDGET,
            'spend': s('spend'), 'clicks': s('clicks'), 'ad': ad, 'all': al, 'daily': list(rows.values())}


def read_meta(last):
    """({日: (費用, リンクのクリック)} のニューイヤー分, 下取り分)。読めなければ (None, None)"""
    import urllib.error
    import urllib.parse
    import urllib.request
    token = ru.creds.meta_token()
    if not token:
        print('メタ：トークンがないので飛ばします')
        return None, None
    url = f'https://graph.facebook.com/{ru.META_VERSION}/{ru.META_ACCOUNT}/insights?' + urllib.parse.urlencode({
        'level': 'campaign', 'time_increment': '1', 'limit': '500', 'fields': 'campaign_name,spend,inline_link_clicks',
        'time_range': json.dumps({'since': START.isoformat(), 'until': last.isoformat()}), 'access_token': token})
    ny, st = {}, {}
    while url:
        try:
            with urllib.request.urlopen(url, timeout=60) as res:
                body = json.loads(res.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            print('メタ：APIのエラー', e.code, ru.creds.hide(e.read().decode('utf-8', 'replace'), token)[:500])
            return None, None
        except urllib.error.URLError as e:
            print('メタ：つながりませんでした', type(e).__name__)
            return None, None
        for r in body.get('data', []):
            to = ny if 'ニューイヤー' in r['campaign_name'] else st if '下取り' in r['campaign_name'] else None
            if to is None:
                continue
            d = dt.date.fromisoformat(r['date_start'])
            a, b = to.get(d, (0, 0))
            to[d] = (a + round(float(r.get('spend') or 0)), b + int(r.get('inline_link_clicks') or 0))
        url = (body.get('paging') or {}).get('next')
    return ny, st


def read_yahoo(last, today):
    try:
        rows = ru.read_yahoo_sheet(today)
    except Exception as e:  # シートが読めなくても、ほかの更新は止めない
        print('Yahoo!：エラー', type(e).__name__)
        return None
    if rows is None:
        return None
    out = {}
    for d, name, cost, clk in rows:
        if 'ニューイヤー' in name and START <= d <= last:
            a, b = out.get(d, (0, 0))
            out[d] = (a + round(cost), b + clk)
    return out


def main():
    now = dt.datetime.now(ru.JST)
    today = now.date()
    if today < START:
        return
    pw = rc.password()
    old = {}
    if os.path.exists(ENC):
        with open(ENC, encoding='ascii') as f:
            old = json.loads(rc.decrypt(f.read(), pw))
    last = max(today - dt.timedelta(days=1), START)
    ny_last, st_last = min(last, END), min(last, S_END)
    m_ny, m_st = read_meta(st_last)
    data = dict(old)
    data['newyear'] = newyear(old.get('newyear'), ny_last, m_ny, read_yahoo(ny_last, today))
    data['shitadori'] = shitadori(old.get('shitadori'), st_last, m_st)
    data['partial'] = last >= today
    data['through'] = last.isoformat()
    if {k: v for k, v in old.items() if k != 'updated'} == {k: v for k, v in data.items() if k != 'updated'}:
        print('変わりなし')
        return
    data['updated'] = now.strftime('%Y-%m-%d %H:%M')
    if '--dry-run' in sys.argv:
        print(json.dumps(data, ensure_ascii=False, indent=1))
        return
    with open(ENC, 'w', encoding='ascii', newline='\n') as f:
        f.write(rc.encrypt(json.dumps(data, ensure_ascii=False).encode('utf-8'), pw))
    print('newyear.enc を更新しました（%sまで）' % data['through'])


if __name__ == '__main__':
    main()
