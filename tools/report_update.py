"""ウィンターセール レポートの自動更新（毎朝11時にGitHub Actionsで動く）

  python tools/report_update.py            … data.enc を開く → 新しい日をGA4から足す → 合計を計算し直す → data.enc に戻す
  python tools/report_update.py --dry-run  … 書きこまずに、足す行と合計だけ表示する

決まり
- 12/4〜12/9 の手入力の行は書きかえない。自動で足した行（"auto": true）だけ、GA4の数字が固まるまで2日間取り直す
- 人数の数え方は手入力のときと同じ：
    LPに来た人 … 日ごとの行は、その日にLPを見た合計ユーザー数（totalUsers）
                 合計・媒体ごとの人数は、期間をまとめたファネルで同じ人を1人と数える（GA4の探索と同じ・12/24から）
                 予約フォーム・地図・予約完了・Web予約ボタン・お店のページも同じ
    媒体       … セッションのキャンペーン名で分ける（P-MAX／②−2 アイメガネSEM／winter2026_meta／winter2026_search／それ以外は広告以外）
    予約フォーム … 「LPを見た → qualification_view → メニュー → 日時 → booking_complete」のファネル
    地図       … lp_cta_click のうち cta_location = store_map
- Google広告（P-MAX・Google検索）の費用とクリック数は、GA4に入っている広告の費用から入れる
  （管理画面の数字と1円単位で同じ）。自動の行だけ毎回入れ直す（手入力の行は書きかえない）
- メタの費用とリンクのクリック数は、META_TOKEN があればMetaのAPIから入れる（自動の行だけ）
- Yahoo!の費用とクリック数は、YAHOO_CREDENTIALS があればYahoo!広告のAPIから入れる（自動の行だけ）
- 売上、できごとメモは、まだここでは入れない（なければ空欄のまま）

GA4へのつなぎ方：環境変数 GOOGLE_APPLICATION_CREDENTIALS（GitHubではロボット用アカウントの鍵）、手元ではgcloudのログイン。
"""
import datetime as dt
import itertools
import json
import os
import sys

from google.analytics import data_v1alpha as ga_a
from google.analytics import data_v1beta as ga

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import creds  # noqa: E402
import report_crypt as rc  # noqa: E402

PROPERTY = 'properties/311649808'      # アイメガネ - GA4
LP_PATH = 'lp-winter2026'
START = dt.date(2026, 12, 4)
END = dt.date(2026, 12, 27)
LP_PLAN = 5360                          # 期間全体のLP人数の見込み
REFRESH_DAYS = 2                        # 自動の行を取り直す日数
AD_KEYS = ['meta', 'pmax', 'gsearch', 'ysearch']
KEYS = AD_KEYS + ['free']
DOW = '月火水木金土日'
JST = dt.timezone(dt.timedelta(hours=9))


def label(d):
    return f'{d.month}/{d.day}'


def bucket(campaign, source_medium=''):
    """キャンペーン名（と参照元）から、レポートの列を決める"""
    c = (campaign or '').lower().replace(' ', '').replace('　', '')
    sm = (source_medium or '').lower().replace(' ', '')
    if 'p-max' in c or 'pmax' in c or c == '(cross-network)':
        return 'pmax'
    if 'アイメガネsem' in c or 'winter2026_gsearch' in c:
        return 'gsearch'
    if c == 'winter2026_meta' or sm == 'meta/paid_social':
        return 'meta'
    if c == 'winter2026_search' or sm == 'yahoo/cpc':
        return 'ysearch'
    return 'free'


def free_kind(source_medium):
    sm = (source_medium or '').lower()
    if sm.startswith('line'):
        return 'LINEリッチメニュー'
    if 'haihaimail' in sm:
        return 'メルマガ'
    if 'google_business_profile' in sm:
        return 'Googleビジネスプロフィール'
    if 'chatgpt' in sm:
        return 'ChatGPT'
    if sm.endswith('/ organic'):
        return '自然検索'
    return 'その他'


# ---------- GA4 ----------
def _contains(field, value):
    return ga.FilterExpression(filter=ga.Filter(
        field_name=field, string_filter=ga.Filter.StringFilter(match_type='CONTAINS', value=value)))


def _exact(field, value):
    return ga.FilterExpression(filter=ga.Filter(
        field_name=field, string_filter=ga.Filter.StringFilter(match_type='EXACT', value=value)))


def ga_users(client, d1, d2, extra=None):
    """日付×キャンペーン×参照元 の合計ユーザー数（LPのページで絞る）"""
    f = _contains('pagePath', LP_PATH)
    if extra:
        f = ga.FilterExpression(and_group=ga.FilterExpressionList(expressions=[f] + extra))
    res = client.run_report(ga.RunReportRequest(
        property=PROPERTY,
        date_ranges=[ga.DateRange(start_date=d1.isoformat(), end_date=d2.isoformat())],
        dimensions=[ga.Dimension(name='date'), ga.Dimension(name='sessionCampaignName'),
                    ga.Dimension(name='sessionSourceMedium')],
        metrics=[ga.Metric(name='totalUsers')],
        dimension_filter=f, limit=10000))
    out = []
    for r in res.rows:
        day = dt.datetime.strptime(r.dimension_values[0].value, '%Y%m%d').date()
        out.append((day, r.dimension_values[1].value, r.dimension_values[2].value, int(r.metric_values[0].value)))
    return out


def ga_funnel(client, day):
    """1日分のファネル（LP→フォーム→メニュー→日時→完了）を列ごとに。[開いた, メニュー, 日時, 完了]"""
    def step(name, event, extra=None):
        ev = ga_a.FunnelFilterExpression(funnel_event_filter=ga_a.FunnelEventFilter(event_name=event))
        if extra is not None:
            ev = ga_a.FunnelFilterExpression(and_group=ga_a.FunnelFilterExpressionList(expressions=[ev, extra]))
        return ga_a.FunnelStep(name=name, filter_expression=ev)

    lp = ga_a.FunnelFilterExpression(funnel_field_filter=ga_a.FunnelFieldFilter(
        field_name='pageLocation', string_filter=ga_a.StringFilter(match_type='CONTAINS', value=LP_PATH)))
    req = ga_a.RunFunnelReportRequest(
        property=PROPERTY,
        date_ranges=[ga_a.DateRange(start_date=day.isoformat(), end_date=day.isoformat())],
        funnel=ga_a.Funnel(steps=[
            step('lp', 'page_view', lp), step('form', 'qualification_view'),
            step('menu', 'booking_menu_selected'), step('date', 'booking_date_selected'),
            step('done', 'booking_complete')]),
        funnel_breakdown=ga_a.FunnelBreakdown(
            breakdown_dimension=ga_a.Dimension(name='sessionCampaignName'), limit=15))  # 15がGA4の上限
    res = client.run_funnel_report(req)
    idx = {'2. form': 0, '3. menu': 1, '4. date': 2, '5. done': 3}
    by = {k: [0, 0, 0, 0] for k in KEYS}
    total = [0, 0, 0, 0]
    for r in res.funnel_table.rows:
        st, camp = r.dimension_values[0].value, r.dimension_values[1].value
        if st not in idx:
            continue
        v = int(r.metric_values[0].value)
        if camp == 'RESERVED_TOTAL':
            total[idx[st]] = v
        else:
            by[bucket(camp)][idx[st]] += v
    # 15種類に入りきらなかった人は「広告以外」に入れる（めったにない）
    for i in range(4):
        gap = total[i] - sum(by[k][i] for k in KEYS)
        if gap > 0:
            by['free'][i] += gap
            print(f'注意：{day} のファネル{i + 2}段目で、媒体がわからない{gap}人を「広告以外」に入れました')
    return by


def fetch_days(days):
    """days（date のリスト）について、行に入れる数字を返す {date: {...}}"""
    client, aclient = ga.BetaAnalyticsDataClient(), ga_a.AlphaAnalyticsDataClient()
    d1, d2 = min(days), max(days)
    res = {d: {'by': {k: [0, 0, 0, 0] for k in KEYS}, 'free_detail': {}, 'steps': [0, 0, 0, 0]} for d in days}

    for day, camp, sm, n in ga_users(client, d1, d2):
        if day not in res:
            continue
        k = bucket(camp, sm)
        res[day]['by'][k][0] += n
        if k == 'free':
            fd = res[day]['free_detail']
            fd[free_kind(sm)] = fd.get(free_kind(sm), 0) + n

    map_filter = [_exact('eventName', 'lp_cta_click'), _exact('customEvent:cta_location', 'store_map')]
    for day, camp, sm, n in ga_users(client, d1, d2, map_filter):
        if day in res:
            res[day]['by'][bucket(camp, sm)][3] += n

    for day in days:
        f = ga_funnel(aclient, day)
        for k in KEYS:
            b = res[day]['by'][k]
            b[1], b[2] = f[k][0], f[k][3]          # フォームを開いた・予約完了
            for i in range(4):
                res[day]['steps'][i] += f[k][i]
    return res


# ---------- 電話予約ボタン（店舗カードの「電話予約」を押した人） ----------
def apply_tel(data, today):
    """全部の行（手入力の行もふくむ）に、電話予約ボタンを押した人数を入れる。新しい項目なので手入力の数字は変えない"""
    last = min(today - dt.timedelta(days=1), END)
    f = [_exact('eventName', 'lp_cta_click'), _exact('customEvent:cta_location', 'store_tel')]
    per = {}
    for day, camp, sm, n in ga_users(ga.BetaAnalyticsDataClient(), START, last, f):
        e = per.setdefault(label(day), {k: 0 for k in KEYS})
        e[bucket(camp, sm)] += n
    changed = False
    for r in data['daily']:
        tb = per.get(r['date'], {k: 0 for k in KEYS})
        if r.get('tel_by') != tb:
            r['tel_by'], r['tel'] = tb, sum(tb.values())
            changed = True
    print('電話予約ボタン', {r['date']: r['tel'] for r in data['daily'] if r.get('tel')})
    return changed


# ---------- 媒体ごとのゴール（サイト全体。LPの外のページに来た人もふくむ） ----------
GOAL_EVENTS = {'qualification_view': 'form', 'booking_complete': 'done', '店舗ページ': 'shop'}
GOAL_CTA = {'store_map': 'map', 'store_web': 'web', 'store_tel': 'tel'}


def apply_goals(data, today):
    """12/4〜昨日の、媒体ごとのゴールの人数（サイト全体）を data['goals'] に入れる"""
    last = min(today - dt.timedelta(days=1), END)
    client = ga.BetaAnalyticsDataClient()
    rng = [ga.DateRange(start_date=START.isoformat(), end_date=last.isoformat())]
    by = {k: {'visit': 0, 'form': 0, 'map': 0, 'web': 0, 'done': 0, 'tel': 0, 'shop': 0} for k in AD_KEYS}
    res = client.run_report(ga.RunReportRequest(
        property=PROPERTY, date_ranges=rng,
        dimensions=[ga.Dimension(name='sessionCampaignName'), ga.Dimension(name='sessionSourceMedium')],
        metrics=[ga.Metric(name='totalUsers')], limit=10000))
    for r in res.rows:
        k = bucket(r.dimension_values[0].value, r.dimension_values[1].value)
        if k in by:
            by[k]['visit'] += int(r.metric_values[0].value)
    f = ga.FilterExpression(filter=ga.Filter(field_name='eventName', in_list_filter=ga.Filter.InListFilter(
        values=list(GOAL_EVENTS) + ['lp_cta_click'])))
    res = client.run_report(ga.RunReportRequest(
        property=PROPERTY, date_ranges=rng,
        dimensions=[ga.Dimension(name='sessionCampaignName'), ga.Dimension(name='sessionSourceMedium'),
                    ga.Dimension(name='eventName'), ga.Dimension(name='customEvent:cta_location')],
        metrics=[ga.Metric(name='totalUsers')], dimension_filter=f, limit=10000))
    for r in res.rows:
        camp, sm, ev, loc = (v.value for v in r.dimension_values)
        k = bucket(camp, sm)
        g = GOAL_EVENTS.get(ev) or (GOAL_CTA.get(loc) if ev == 'lp_cta_click' else None)
        if k in by and g:
            by[k][g] += int(r.metric_values[0].value)
    # 予約完了の1件ずつ（広告から来た訪問で予約した人）。最初に見たページでLP経由かを見分ける
    f = ga.FilterExpression(filter=ga.Filter(field_name='eventName', string_filter=ga.Filter.StringFilter(
        match_type='EXACT', value='booking_complete')))
    res = client.run_report(ga.RunReportRequest(
        property=PROPERTY, date_ranges=rng,
        dimensions=[ga.Dimension(name='date'), ga.Dimension(name='sessionCampaignName'),
                    ga.Dimension(name='sessionSourceMedium'), ga.Dimension(name='landingPage')],
        metrics=[ga.Metric(name='totalUsers')], dimension_filter=f, limit=10000))
    bookings = []
    for r in res.rows:
        day, camp, sm, land = (v.value for v in r.dimension_values)
        k = bucket(camp, sm)
        if k in by:
            day = dt.datetime.strptime(day, '%Y%m%d').date()
            for _ in range(int(r.metric_values[0].value)):
                bookings.append({'date': label(day), 'key': k, 'landing': land})
    bookings.sort(key=lambda b: tuple(int(x) for x in b['date'].split('/')))
    new = {'through': label(last), 'by': by, 'bookings': bookings}
    print('ゴール（サイト全体）', json.dumps(new, ensure_ascii=False))
    if data.get('goals') == new:
        return False
    data['goals'] = new
    return True


def _route_cta(loc):
    return lambda: ga_a.FunnelFilterExpression(funnel_event_filter=ga_a.FunnelEventFilter(
        event_name='lp_cta_click',
        funnel_parameter_filter_expression=ga_a.FunnelParameterFilterExpression(
            funnel_parameter_filter=ga_a.FunnelParameterFilter(
                event_parameter_name='cta_location', string_filter=ga_a.StringFilter(match_type='EXACT', value=loc)))))


# LPの中のボタン（レポートに出す名前, ファネルの条件）。上から順に表示する
ROUTES = [(name, _route_cta(loc)) for name, loc in [
    ('いちばん上の「お近くの店舗を探す」', 'fv'), ('価格例のボタン', 'price_card'),
    ('メガネ選びの説明の下のボタン', 'mieruka'), ('画面下の予約バー', 'floating'),
    ('店舗検索（地域を選ぶ）', 'search_submit'), ('店舗検索（現在地）', 'search_geo'),
    ('店舗検索の地図ボタン', 'store_map'), ('店舗検索の電話ボタン', 'store_tel')]] + [
    ('HPのお店のページ（LPのあと）', lambda: ga_a.FunnelFilterExpression(
        funnel_event_filter=ga_a.FunnelEventFilter(event_name='店舗ページ'))),
    ('店舗検索のWeb予約ボタン', _route_cta('store_web'))]


def apply_lp_funnel(data, today):
    """12/4〜昨日をひとまとめにしたファネル（LP→予約フォーム→予約完了）。GA4の探索の画面と同じ数え方。
    LPを見たあと、後日あらためて予約した人も入る。予約完了の人数を data['lp_funnel'] に入れる"""
    last = min(today - dt.timedelta(days=1), END)
    lp = ga_a.FunnelFilterExpression(funnel_event_filter=ga_a.FunnelEventFilter(
        event_name='page_view',
        funnel_parameter_filter_expression=ga_a.FunnelParameterFilterExpression(
            funnel_parameter_filter=ga_a.FunnelParameterFilter(
                event_parameter_name='page_location',
                string_filter=ga_a.StringFilter(match_type='CONTAINS', value=LP_PATH)))))

    def ev(name):
        return ga_a.FunnelFilterExpression(funnel_event_filter=ga_a.FunnelEventFilter(event_name=name))
    client = ga_a.AlphaAnalyticsDataClient()

    def done_rows(dim, extra=None):
        """予約完了まで進んだ人数を、dim（LPを見た訪問の値）ごとに {値: 人数}。合計は 'RESERVED_TOTAL'"""
        first = lp if extra is None else ga_a.FunnelFilterExpression(
            and_group=ga_a.FunnelFilterExpressionList(expressions=[lp, extra]))
        res = client.run_funnel_report(ga_a.RunFunnelReportRequest(
            property=PROPERTY,
            date_ranges=[ga_a.DateRange(start_date=START.isoformat(), end_date=last.isoformat())],
            funnel=ga_a.Funnel(steps=[ga_a.FunnelStep(name='lp', filter_expression=first),
                                      ga_a.FunnelStep(name='form', filter_expression=ev('qualification_view')),
                                      ga_a.FunnelStep(name='done', filter_expression=ev('booking_complete'))]),
            funnel_breakdown=ga_a.FunnelBreakdown(breakdown_dimension=ga_a.Dimension(name=dim), limit=15)))
        out = {}
        for r in res.funnel_table.rows:
            if r.dimension_values[0].value == '3. done':
                out[r.dimension_values[1].value] = int(r.metric_values[0].value)
        return out

    def dates(rows):
        """{'20261211': 2} → ['12/11', '12/11']"""
        out = []
        for k, n in rows.items():
            if k != 'RESERVED_TOTAL':
                out += [label(dt.datetime.strptime(k, '%Y%m%d').date())] * n
        return out

    camp = done_rows('sessionCampaignName')
    total, by = camp.get('RESERVED_TOTAL', 0), {k: 0 for k in KEYS}
    for c, v in camp.items():
        if c != 'RESERVED_TOTAL':
            by[bucket(c)] += v
    by['free'] += max(0, total - sum(by.values()))

    # 後日の予約を1件ずつ：全体（ファネル）から「LPを見たその日の予約」（日ごとの行）を引いた残り
    same = {k: [] for k in KEYS}
    for r in data['daily']:
        for k, v in (r.get('by') or {}).items():
            if k in same and len(v) > 2:
                same[k] += [r['date']] * v[2]
    later = []
    left = dates(done_rows('date'))
    for d in sum(same.values(), []):
        if d in left:
            left.remove(d)
    sf = {'pmax': ('sessionCampaignName', 'P-MAX'), 'gsearch': ('sessionCampaignName', 'アイメガネSEM'),
          'ysearch': ('sessionSourceMedium', 'yahoo / cpc'), 'meta': ('sessionSourceMedium', 'meta / paid_social')}
    for k in AD_KEYS:
        n = by[k] - len(same[k])
        if n <= 0:
            continue
        f, v = sf[k]
        ds = dates(done_rows('date', ga_a.FunnelFilterExpression(funnel_field_filter=ga_a.FunnelFieldFilter(
            field_name=f, string_filter=ga_a.StringFilter(match_type='CONTAINS', value=v)))))
        for d in same[k]:
            if d in ds:
                ds.remove(d)
        for d in ds[:n]:
            later.append({'date': d, 'key': k})
            if d in left:
                left.remove(d)
    n = by['free'] - len(same['free'])
    if n > 0:  # 広告以外：LPに来た入口の名前（参照元）もそえる
        ad_sm = {'google / cpc', 'yahoo / cpc', 'meta / paid_social'}
        names = [s.split(' / ')[0] for s, v in done_rows('sessionSourceMedium').items()
                 if s != 'RESERVED_TOTAL' and s not in ad_sm for _ in range(v)]
        for i in range(n):
            later.append({'date': left[i] if i < len(left) else '', 'key': 'free',
                          'source': names[i] if i < len(names) else ''})
    later.sort(key=lambda b: tuple(int(x) for x in b['date'].split('/')) if b['date'] else (99, 99))

    # 予約1件ずつ：LPで押したボタン（LP→そのボタン→予約完了 の順に進んだ人を、日付と入口で照らし合わせる）
    books = [{'date': d, 'key': k} for k in KEYS for d in same[k]] + [dict(b) for b in later]
    books.sort(key=lambda b: tuple(int(x) for x in b['date'].split('/')) if b['date'] else (99, 99))
    for b in books:
        b['routes'] = []
    for name, mid in ROUTES:
        def run(dim, mid=mid):
            res = client.run_funnel_report(ga_a.RunFunnelReportRequest(
                property=PROPERTY,
                date_ranges=[ga_a.DateRange(start_date=START.isoformat(), end_date=last.isoformat())],
                funnel=ga_a.Funnel(steps=[ga_a.FunnelStep(name='lp', filter_expression=lp),
                                          ga_a.FunnelStep(name='x', filter_expression=mid()),
                                          ga_a.FunnelStep(name='done', filter_expression=ev('booking_complete'))]),
                funnel_breakdown=ga_a.FunnelBreakdown(breakdown_dimension=ga_a.Dimension(name=dim), limit=15)))
            return {r.dimension_values[1].value: int(r.metric_values[0].value)
                    for r in res.funnel_table.rows if r.dimension_values[0].value == '3. done'}
        ds = run('date')
        if not ds.get('RESERVED_TOTAL'):
            continue
        want_d = sorted(dates(ds))
        want_k = sorted(bucket(c) for c, v in run('sessionCampaignName').items() if c != 'RESERVED_TOTAL' for _ in range(v))
        n = len(want_d)
        for pick in itertools.combinations(range(len(books)), n):  # 日付と入口が両方そろう組み合わせを探す
            if sorted(books[i]['date'] for i in pick) != want_d:
                continue
            if len(want_k) == n and sorted(books[i]['key'] for i in pick) != want_k:
                continue
            for i in pick:
                books[i]['routes'].append(name)
            break

    # お店のページを見た人（LPのあとに見た人・媒体ごと）
    res = client.run_funnel_report(ga_a.RunFunnelReportRequest(
        property=PROPERTY,
        date_ranges=[ga_a.DateRange(start_date=START.isoformat(), end_date=last.isoformat())],
        funnel=ga_a.Funnel(steps=[ga_a.FunnelStep(name='lp', filter_expression=lp),
                                  ga_a.FunnelStep(name='shop', filter_expression=ev('店舗ページ'))]),
        funnel_breakdown=ga_a.FunnelBreakdown(
            breakdown_dimension=ga_a.Dimension(name='sessionCampaignName'), limit=15)))
    shop_total, shop_by = 0, {k: 0 for k in KEYS}
    for r in res.funnel_table.rows:
        st, c = r.dimension_values[0].value, r.dimension_values[1].value
        if st != '2. shop':
            continue
        v = int(r.metric_values[0].value)
        if c == 'RESERVED_TOTAL':
            shop_total = v
        else:
            shop_by[bucket(c)] += v
    shop_by['free'] += max(0, shop_total - sum(shop_by.values()))

    # 来店につながる行動をした人（LPのあとに、お店のページ・地図・予約フォーム／Web予約ボタンのどれかをした人。重なりは1人）
    def cta(loc):
        return ga_a.FunnelFilterExpression(funnel_event_filter=ga_a.FunnelEventFilter(
            event_name='lp_cta_click',
            funnel_parameter_filter_expression=ga_a.FunnelParameterFilterExpression(
                funnel_parameter_filter=ga_a.FunnelParameterFilter(
                    event_parameter_name='cta_location',
                    string_filter=ga_a.StringFilter(match_type='EXACT', value=loc)))))
    act_step = ga_a.FunnelFilterExpression(or_group=ga_a.FunnelFilterExpressionList(expressions=[
        ev('店舗ページ'), ev('qualification_view'), cta('store_map'), cta('store_web')]))
    res = client.run_funnel_report(ga_a.RunFunnelReportRequest(
        property=PROPERTY,
        date_ranges=[ga_a.DateRange(start_date=START.isoformat(), end_date=last.isoformat())],
        funnel=ga_a.Funnel(steps=[ga_a.FunnelStep(name='lp', filter_expression=lp),
                                  ga_a.FunnelStep(name='act', filter_expression=act_step)]),
        funnel_breakdown=ga_a.FunnelBreakdown(
            breakdown_dimension=ga_a.Dimension(name='sessionCampaignName'), limit=15)))
    act_total, act_by = 0, {k: 0 for k in KEYS}
    for r in res.funnel_table.rows:
        st, c = r.dimension_values[0].value, r.dimension_values[1].value
        if st != '2. act':
            continue
        v = int(r.metric_values[0].value)
        if c == 'RESERVED_TOTAL':
            act_total = v
        else:
            act_by[bucket(c)] += v
    act_by['free'] += max(0, act_total - sum(act_by.values()))

    # LPの店舗検索の「Web予約」ボタンを押した人（LPのあと・媒体ごと）。予約何件分（見込み）の計算に使う
    res = client.run_funnel_report(ga_a.RunFunnelReportRequest(
        property=PROPERTY,
        date_ranges=[ga_a.DateRange(start_date=START.isoformat(), end_date=last.isoformat())],
        funnel=ga_a.Funnel(steps=[ga_a.FunnelStep(name='lp', filter_expression=lp),
                                  ga_a.FunnelStep(name='web', filter_expression=cta('store_web'))]),
        funnel_breakdown=ga_a.FunnelBreakdown(
            breakdown_dimension=ga_a.Dimension(name='sessionCampaignName'), limit=15)))
    web_total, web_by = 0, {k: 0 for k in KEYS}
    for r in res.funnel_table.rows:
        st, c = r.dimension_values[0].value, r.dimension_values[1].value
        if st != '2. web':
            continue
        v = int(r.metric_values[0].value)
        if c == 'RESERVED_TOTAL':
            web_total = v
        else:
            web_by[bucket(c)] += v
    web_by['free'] += max(0, web_total - sum(web_by.values()))

    # LP訪問数・予約フォーム到達・地図ボタン：期間をまとめて同じ人は1人（GA4の探索の画面と同じ数え方）
    def users_by(second=None, step_name='x'):
        steps = [ga_a.FunnelStep(name='lp', filter_expression=lp)]
        if second is not None:
            steps.append(ga_a.FunnelStep(name=step_name, filter_expression=second))
        res = client.run_funnel_report(ga_a.RunFunnelReportRequest(
            property=PROPERTY,
            date_ranges=[ga_a.DateRange(start_date=START.isoformat(), end_date=last.isoformat())],
            funnel=ga_a.Funnel(steps=steps),
            funnel_breakdown=ga_a.FunnelBreakdown(
                breakdown_dimension=ga_a.Dimension(name='sessionCampaignName'), limit=15)))
        want = '%d. %s' % (len(steps), steps[-1].name)
        tot, out = 0, {k: 0 for k in KEYS}
        for r in res.funnel_table.rows:
            st, c = r.dimension_values[0].value, r.dimension_values[1].value
            if st != want:
                continue
            v = int(r.metric_values[0].value)
            if c == 'RESERVED_TOTAL':
                tot = v
            else:
                out[bucket(c)] += v
        out['free'] += max(0, tot - sum(out.values()))
        return tot, out
    lp_total, lp_by = users_by()
    form_total, form_by = users_by(ev('qualification_view'), 'form')
    map_total, map_by = users_by(cta('store_map'), 'map')

    new = {'through': label(last), 'done': total, 'done_by': by, 'later': later,
           'bookings': books, 'shop': shop_total, 'shop_by': shop_by, 'act': act_total, 'act_by': act_by,
           'web': web_total, 'web_by': web_by, 'lp': lp_total, 'lp_by': lp_by,
           'form': form_total, 'form_by': form_by, 'map': map_total, 'map_by': map_by}
    print('ファネル（期間まとめ）', json.dumps(new, ensure_ascii=False))
    if data.get('lp_funnel') == new:
        return False
    data['lp_funnel'] = new
    return True


# ---------- Google広告の費用（GA4とGoogle広告のリンクで、管理画面の費用がGA4に入っている） ----------
# 12/4〜12/9 の手入力（管理画面の数字）と1円単位まで同じなのを確認ずみ（12/14）
# キャンペーン名 → レポートの列
GADS_MAP = [('P-MAX アイメガネ', 'pmax'), ('②－2　アイメガネSEM', 'gsearch')]


def read_gads_ga4(today):
    """[日付, キャンペーン, 費用, クリック] を返す（12/4〜前の日）"""
    last = min(today - dt.timedelta(days=1), END)
    res = ga.BetaAnalyticsDataClient().run_report(ga.RunReportRequest(
        property=PROPERTY,
        date_ranges=[ga.DateRange(start_date=START.isoformat(), end_date=last.isoformat())],
        dimensions=[ga.Dimension(name='date'), ga.Dimension(name='sessionGoogleAdsCampaignName')],
        metrics=[ga.Metric(name='advertiserAdCost'), ga.Metric(name='advertiserAdClicks')],
        limit=10000))
    out = []
    for r in res.rows:
        d = dt.datetime.strptime(r.dimension_values[0].value, '%Y%m%d').date()
        out.append((d, r.dimension_values[1].value, float(r.metric_values[0].value), float(r.metric_values[1].value)))
    return out


def apply_gads(data, today):
    """自動の行（12/10から）に、Google広告の費用とクリック数を入れる。手入力の行はくらべて表示するだけ"""
    rows = read_gads_ga4(today)
    if not rows:
        print('Google広告：GA4に費用がまだありません')
        return False
    names, per, dates = {}, {}, set()
    for d, camp, cost_f, clk_f in rows:
        cost, clk = round(cost_f), int(clk_f)
        dates.add(label(d))
        names[camp] = names.get(camp, 0) + cost
        k = next((key for sub, key in GADS_MAP if sub in camp), None)
        if k:
            e = per.setdefault(label(d), {}).setdefault(k, [0, 0])
            e[0] += cost
            e[1] += clk
    print('Google広告のキャンペーンごとの費用（12/4から）:', json.dumps(names, ensure_ascii=False))
    keys = sorted({key for _, key in GADS_MAP})
    if not keys:
        print('Google広告：キャンペーンと列の対応（GADS_MAP）がまだないので、入れずに終わります')
        return False
    changed = False
    for r in data['daily']:
        if r['date'] not in dates:
            continue
        got = per.get(r['date'], {})
        if not r.get('auto'):
            print('くらべる', r['date'], {k: (r['ads'].get(k), got.get(k, [0])[0]) for k in keys})
            continue
        for k in keys:
            cost, clk = got.get(k, [0, 0])
            if r['ads'].get(k) != cost or (r.get('clicks') or {}).get(k) != clk:
                r['ads'][k] = cost
                r.setdefault('clicks', {})[k] = clk
                changed = True
        print('広告費', r['date'], {k: r['ads'].get(k) for k in keys})
    return changed


# ---------- メタ広告の費用（Meta マーケティングAPI） ----------
# 環境変数 META_TOKEN（システムユーザーのトークン・ads_read）がないときは何もしない。
# キャンペーン「2026ウィンターセール_メタ」の中の広告セット（週末用もふくむ）を全部足す。
META_ACCOUNT = os.environ.get('META_AD_ACCOUNT', 'act_104139073451603')
META_VERSION = os.environ.get('META_API_VERSION', 'v24.0')
META_CAMPAIGN = 'ウィンター'                 # キャンペーン名にこれが入っているものを数える


def read_meta(today):
    """{'12/10': [費用, リンクのクリック数], ...} を返す（12/4〜前の日）。トークンがなければ None"""
    import urllib.error
    import urllib.parse
    import urllib.request
    token = creds.meta_token()
    if not token:
        print('メタ：META_TOKEN がないので飛ばします')
        return None
    last = min(today - dt.timedelta(days=1), END)
    q = {
        'level': 'campaign', 'time_increment': '1', 'limit': '500',
        'fields': 'campaign_name,spend,inline_link_clicks',
        'time_range': json.dumps({'since': START.isoformat(), 'until': last.isoformat()}),
        'access_token': token,
    }
    url = f'https://graph.facebook.com/{META_VERSION}/{META_ACCOUNT}/insights?' + urllib.parse.urlencode(q)
    per, names = {}, {}
    while url:
        try:
            with urllib.request.urlopen(url, timeout=60) as res:
                body = json.loads(res.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            msg = creds.hide(e.read().decode('utf-8', 'replace'), token)
            print('メタ：APIのエラー', e.code, msg[:1000])
            return None
        for r in body.get('data', []):
            name = r.get('campaign_name', '')
            cost = float(r.get('spend') or 0)
            names[name] = names.get(name, 0) + cost
            if META_CAMPAIGN not in name:
                continue
            d = dt.date.fromisoformat(r['date_start'])
            e = per.setdefault(label(d), [0.0, 0])
            e[0] += cost
            e[1] += int(r.get('inline_link_clicks') or 0)
        url = (body.get('paging') or {}).get('next')
    print('メタのキャンペーンごとの費用（12/4から）:', json.dumps({k: round(v) for k, v in names.items()}, ensure_ascii=False))
    return {k: [round(v[0]), v[1]] for k, v in per.items()}


def put_ads(data, per, key, name):
    """自動の行（12/10から）に、per={'12/10': [費用, クリック]} を入れる。手入力の行はくらべて表示するだけ"""
    changed = False
    for r in data['daily']:
        if r['date'] not in per and not r.get('auto'):
            continue
        cost, clk = per.get(r['date'], [0, 0])
        if not r.get('auto'):
            print(f'くらべる（{name}）', r['date'], '手入力', r['ads'].get(key), 'API', cost)
            continue
        if r['ads'].get(key) != cost or (r.get('clicks') or {}).get(key) != clk:
            r['ads'][key] = cost
            r.setdefault('clicks', {})[key] = clk
            changed = True
        print(f'{name}広告費', r['date'], cost, 'クリック', clk)
    return changed


def apply_meta(data, today):
    per = read_meta(today)
    return False if per is None else put_ads(data, per, 'meta', 'メタ')


# ---------- Yahoo!検索広告の費用（Yahoo!広告 API） ----------
# シークレット YAHOO_CREDENTIALS（JSON）か、手元の report_src\yahoo_token.txt がないときは何もしない。
YAHOO_CAMPAIGN = 'ウィンター'                # キャンペーン「2026ウィンターセール_検索」


def _num(s):
    try:
        return float(str(s).replace(',', '').replace('¥', '').replace('￥', '').strip())
    except ValueError:
        return None


def _day(s):
    t = str(s).strip().replace('/', '-')
    if len(t) == 8 and t.isdigit():
        t = f'{t[:4]}-{t[4:6]}-{t[6:]}'
    try:
        return dt.date.fromisoformat(t[:10])
    except ValueError:
        return None


def read_yahoo_sheet(today):
    """Yahoo!広告スクリプトが毎朝書くスプレッドシートを、ロボット用アカウント（GA4_SA_KEY）で読む。
    シートの形：1行目＝更新日と期間、2行目から DAY / CAMPAIGN_NAME / COST / CLICKS。
    返り値：[(日付, キャンペーン名, 費用, クリック)]。読めなければ None"""
    sheet_id = os.environ.get('YAHOO_SHEET_ID', '').strip()
    key = os.environ.get('GA4_SA_KEY', '').lstrip('\ufeff').strip()  # 12/14にPowerShellで登録したのでBOMつき
    if not sheet_id or not key:
        print('Yahoo!（スプレッドシート）：YAHOO_SHEET_ID か GA4_SA_KEY がないので飛ばします')
        return None
    import urllib.error
    import urllib.request
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    cred = service_account.Credentials.from_service_account_info(
        json.loads(key), scopes=['https://www.googleapis.com/auth/spreadsheets.readonly'])
    cred.refresh(Request())
    url = f'https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values/A1:F5000'
    req = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + cred.token})
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            values = json.load(res).get('values', [])
    except urllib.error.HTTPError as e:
        print('Yahoo!（スプレッドシート）：読めませんでした', e.code)
        print(e.read().decode('utf-8', 'replace')[:1000])
        return None
    if not values:
        print('Yahoo!（スプレッドシート）：シートが空です')
        return None
    info = ' '.join(values[0])
    print('Yahoo!（スプレッドシート）：', info)
    if today.strftime('%Y%m%d') not in info:
        print('注意：Yahoo!のシートが今日の分に更新されていません（スクリプトの毎日実行を確認）')
    rows = []
    for v in values[1:]:
        if len(v) < 4:
            continue
        d, cost, clk = _day(v[0]), _num(v[2]), _num(v[3])
        if d is None or cost is None:
            continue  # 見出しの行・合計の行
        rows.append((d, v[1], cost, int(clk or 0)))
    return rows


def apply_yahoo(data, today):
    import yahoo_ads as ya
    c = creds.yahoo()
    last = min(today - dt.timedelta(days=1), END)
    if not c or creds.missing(c):
        # APIの鍵がないときは、Yahoo!広告スクリプトが書くスプレッドシートから読む
        try:
            rows = read_yahoo_sheet(today)
        except Exception as e:  # シートが読めなくても、ほかの更新は止めない
            print('Yahoo!（スプレッドシート）：エラー', type(e).__name__, str(e)[:500])
            rows = None
        if rows is None:
            return False
        rows = [r for r in rows if START <= r[0] <= last]
    else:
        try:
            cl = ya.Client(c)
            rows = cl.daily_campaign(START, last)
        except ya.YahooError as e:
            print('Yahoo!：APIのエラー')
            print(e)
            return False
        if cl.refresh_changed:
            print('注意：Yahoo!のリフレッシュトークンが新しくなりました。シークレットの保存し直しが必要です')
    names, per = {}, {}
    for d, name, cost, clk in rows:
        names[name] = names.get(name, 0) + cost
        if YAHOO_CAMPAIGN in name:
            e = per.setdefault(label(d), [0.0, 0])
            e[0] += cost
            e[1] += clk
    print('Yahoo!のキャンペーンごとの費用（12/4から）:', json.dumps({k: round(v) for k, v in names.items()}, ensure_ascii=False))
    return put_ads(data, {k: [round(v[0]), v[1]] for k, v in per.items()}, 'ysearch', 'Yahoo!')


# ---------- 合計 ----------
def recompute(data, today):
    D = data['daily']
    T = data['totals']
    n = len(D)
    data['days_done'] = n
    data['through'] = D[-1]['date']
    data['updated'] = today.isoformat()
    # 日割りの予算＝全体の予算（週末用を足したあと）÷ 期間の日数 × 経った日数
    data['budget_pace'] = round(data['budget_limit'] / data['days'] * n)
    data['lp_pace'] = round(LP_PLAN / data['days'] * n)

    def s(get):
        return sum((get(r) or 0) for r in D)

    T['spend'] = s(lambda r: sum(v for v in r['ads'].values() if v is not None))
    T['lp'] = s(lambda r: r['lp'])
    T['form'] = s(lambda r: r['form'])
    T['done'] = s(lambda r: r['done'])
    T['map'] = s(lambda r: r.get('map'))
    T['tel'] = s(lambda r: r.get('tel'))
    # 売上：このPCのデータライザーから日ごとの合計だけが sales_by_date に入る
    sbd = data.get('sales_by_date') or {}
    for r in D:
        v = sbd.get(r['date'])
        if v:
            r['sales'], r['slips'], r['new'] = v['sales'], v['slips'], v['new']
            if 'new40' in v:
                r['new40'] = v['new40']
    sales = [r['sales'] for r in D if r.get('sales') is not None]
    T['sales'] = sum(sales) if sales else None
    if sbd:
        got = [r for r in D if r['date'] in sbd]
        if got:
            T['slips'] = sum(r['slips'] for r in got)
            T['new'] = sum(r['new'] for r in got)
            if all('new40' in r for r in got):
                T['new40'] = sum(r['new40'] for r in got)
                T['sales_days'] = len(got)
            T['sales_note'] = '%s〜%s・ウィンターのクーポン（DM・チラシ・セール割引）を使った伝票%s枚・うち新規のお客さん%s人' % (
                got[0]['date'], got[-1]['date'], format(T['slips'], ','), format(T['new'], ','))

    # 予約フォームの段階：手入力の期間は合計しかないので、その合計＋自動の行の分
    base = data.setdefault('form_steps_base', [v for _, v in T['form_steps']])
    steps = list(base)
    for r in D:
        if 'steps' in r:
            steps = [a + b for a, b in zip(steps, r['steps'])]
    T['form_steps'] = [[name, steps[i]] for i, (name, _) in enumerate(T['form_steps'])]

    for c in data['channels']:
        k = c['key']
        c['spend'] = s(lambda r: r['ads'].get(k))
        c['lp'] = s(lambda r: r['by'][k][0])
        c['form'] = s(lambda r: r['by'][k][1])
        c['done'] = s(lambda r: r['by'][k][2])
        c['map'] = s(lambda r: r['by'][k][3] if len(r['by'][k]) > 3 else 0)
        c['tel'] = s(lambda r: (r.get('tel_by') or {}).get(k))
        if any('clicks' in r for r in D):  # 広告のクリック数：手入力の期間の合計＋自動の行の分
            cb = data.setdefault('clicks_base', {})
            cb.setdefault(k, c['clicks'])
            c['clicks'] = cb[k] + s(lambda r: (r.get('clicks') or {}).get(k))

    F = data['free_total']
    F['lp'] = s(lambda r: r['by']['free'][0])
    F['form'] = s(lambda r: r['by']['free'][1])
    F['done'] = s(lambda r: r['by']['free'][2])
    F['map'] = s(lambda r: r['by']['free'][3] if len(r['by']['free']) > 3 else 0)
    F['tel'] = s(lambda r: (r.get('tel_by') or {}).get('free'))
    auto = [r for r in D if r.get('auto')]
    if auto:
        nb = data.setdefault('free_note_base', {'through': auto[0]['prev'], 'note': F['note']})
        tot = {}
        for r in auto:
            for kind, v in r.get('free_detail', {}).items():
                tot[kind] = tot.get(kind, 0) + v
        order = ['LINEリッチメニュー', 'メルマガ', 'Googleビジネスプロフィール', '自然検索', 'ChatGPT', 'その他']
        parts = '・'.join(f'{k}{tot[k]}人' for k in order if tot.get(k))
        F['note'] = f"{nb['through']}まで：{nb['note']}／{auto[0]['date']}から：{parts or 'なし'}"

    # 予約完了は、期間をまとめたファネル（GA4の探索の画面と同じ。後日の予約も入る）の数にする
    lf = data.get('lp_funnel')
    if lf:
        T['done_same_day'] = T['done']
        T['done'] = lf['done']
        for c in data['channels']:
            c['done'] = lf['done_by'].get(c['key'], 0)
        F['done'] = lf['done_by'].get('free', 0)
        T['form_steps'][-1][1] = lf['done']
        if 'shop_by' in lf:  # お店のページを見た人（LPのあと）
            T['shop'] = lf['shop']
            for c in data['channels']:
                c['shop'] = lf['shop_by'].get(c['key'], 0)
            F['shop'] = lf['shop_by'].get('free', 0)
        if 'act_by' in lf:  # 来店につながる行動をした人（お店のページ・地図・予約フォームのどれか）
            T['act'] = lf['act']
            for c in data['channels']:
                c['act'] = lf['act_by'].get(c['key'], 0)
            F['act'] = lf['act_by'].get('free', 0)
        if 'lp_by' in lf:  # LP訪問数・予約フォーム到達・地図：日ごとの足し算をやめて、期間まとめの人数にする
            T['daysum'] = {'lp': T['lp'], 'form': T['form'], 'map': T['map']}
            for x in ('lp', 'form', 'map'):
                T[x] = lf[x]
                for c in data['channels']:
                    c[x] = lf[x + '_by'].get(c['key'], 0)
                F[x] = lf[x + '_by'].get('free', 0)
            T['form_steps'][0][1] = lf['form']
        if 'web_by' in lf:  # LPの「Web予約」ボタンを押した人
            T['web'] = lf['web']
            for c in data['channels']:
                c['web'] = lf['web_by'].get(c['key'], 0)
            F['web'] = lf['web_by'].get('free', 0)


def update(data, today, dry=False):
    last = min(today - dt.timedelta(days=1), END)
    rows = {r['date']: r for r in data['daily']}
    targets = []
    d = START
    while d <= last:
        r = rows.get(label(d))
        if r is None or (r.get('auto') and (last - d).days < REFRESH_DAYS):
            targets.append(d)
        d += dt.timedelta(days=1)
    changed = False
    if targets:
        add_ga4_rows(data, rows, targets)
        changed = True
    else:
        print('GA4：足す行・取り直す行はありません')
    if apply_gads(data, today):
        changed = True
    if apply_tel(data, today):
        changed = True
    if apply_goals(data, today):
        changed = True
    if apply_lp_funnel(data, today):
        changed = True
    if apply_meta(data, today):
        changed = True
    if apply_yahoo(data, today):
        changed = True
    if changed:
        recompute(data, today)
        print('合計', json.dumps(data['totals'], ensure_ascii=False))
    return changed


def add_ga4_rows(data, rows, targets):
    got = fetch_days(targets)
    for d in targets:
        g = got[d]
        old = rows.get(label(d))
        row = old if old is not None else {
            'date': label(d), 'dow': DOW[d.weekday()],
            'ads': {k: None for k in AD_KEYS}, 'sales': None, 'memo': ''}
        row.update({
            'lp': sum(g['by'][k][0] for k in KEYS),
            'form': sum(g['by'][k][1] for k in KEYS),
            'done': sum(g['by'][k][2] for k in KEYS),
            'map': sum(g['by'][k][3] for k in KEYS),
            'by': g['by'], 'steps': g['steps'], 'free_detail': g['free_detail'], 'auto': True,
        })
        if old is None:
            row['prev'] = data['daily'][-1]['date']  # 手入力の最終日（広告以外の内訳の文で使う）
            data['daily'].append(row)
            rows[row['date']] = row
        print(('取り直し' if old else '追加'), row['date'], 'LP', row['lp'], 'フォーム', row['form'],
              '完了', row['done'], '地図', row['map'], {k: v for k, v in g['by'].items()})
    data['daily'].sort(key=lambda r: tuple(int(x) for x in r['date'].split('/')))


def main():
    dry = '--dry-run' in sys.argv
    today = dt.datetime.now(JST).date()
    pw = rc.password()
    enc_path = os.path.join(rc.OUT, 'data.enc')
    with open(enc_path, encoding='ascii') as f:
        data = json.loads(rc.decrypt(f.read(), pw))
    if not update(data, today, dry) or dry:
        return
    text = json.dumps(data, ensure_ascii=False, indent=1)
    with open(enc_path, 'w', encoding='ascii', newline='\n') as f:
        f.write(rc.encrypt(text.encode('utf-8'), pw))
    # 手元で動かしたときは、平文の控えも新しくする
    if os.path.isdir(rc.SRC) and not os.environ.get('GITHUB_ACTIONS'):
        with open(os.path.join(rc.SRC, 'data.json'), 'w', encoding='utf-8', newline='\n') as f:
            f.write(text)
    print('data.enc を更新しました')


if __name__ == '__main__':
    main()
