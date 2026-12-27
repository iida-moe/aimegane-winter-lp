"""BigQuery（GA4の元データ）から、1人ずつの動きを data.enc に入れる（毎日は BigQuery自動/run_bq.py が動かす。手でも動かせる）

  python tools/bq_update.py            … BigQueryで数える → data.enc に入れる（pushは自分で）
  python tools/bq_update.py --dry-run  … 書きこまずに表示だけ

入れるもの
- bq_groups   … LPを見た人を1人1つのグループに分けた人数（重複なし）。
                Web予約ボタン・HPのお店のページ・地図ボタンのうち、予約の直前に実際に使ったもの（12/24 Iさんと決定）。
                予約していない人は、最後に使ったもの。どれも使っていなければ none。媒体はLPを最初に見た訪問の入口
- bq_bookings … LPを見たあとに予約した人1人ずつ（LPを見た日・入口・予約した日・入口・何回目の訪問か・LPのあとにしたこと）
- weights     … 掛け率（Web予約ボタン×0.13・HPのお店のページ×0.03・地図×0.03（仮））と、その根拠の人数

決まり
- 「何人・何件」はGA4（report_update.py）、「1人ずつの動き」と「重複なしの掛け率」はBigQuery（ここ）
- 人数は「アクティブユーザー」で数える（is_active_user）。GA4の探索・ファネルと同じ数え方。
  しぼらないと「総ユーザー数」になり、探索より多く出る（12/4〜12/22：総2,860人／アクティブ2,673人・12/24に確認）
- 個人がわかる情報（user_pseudo_id など）は data.enc に入れない
- BigQueryへは、このPCの gcloud のログインでつなぐ（見るだけ）
"""
import json
import os
import subprocess
import sys
import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import report_crypt as rc  # noqa: E402

PROJECT = 'project-aed295c9-9def-4aa4-9fe'
TABLE = f'`{PROJECT}.analytics_311649808.events_*`'
START, END = '20261204', '20261227'
ROOT = Path(__file__).resolve().parent.parent
ENC = ROOT / 'report' / 'data.enc'

# 掛け率（12/24 Iさんと決定：切りのいい数字・地図はお店のデータで確かめるまでHPのお店のページと同じ）
# 「予約の直前に使ったもの」で分け直した 12/23 までの割合を小数2けたに：3÷23＝13.0%、3÷114＝2.6%
WEIGHTS = {'web': 0.13, 'shop': 0.03, 'map': 0.03, 'map_tentative': True}

# LPのあとにした行動の名前（LPの上からの並び）
ACTS = [('fv', 'いちばん上の「お近くの店舗を探す」'), ('price_card', '価格例のボタン'),
        ('mieruka', 'メガネ選びの説明の下のボタン'), ('floating', '画面下の予約バー'),
        ('search_submit', '店舗検索（地域を選ぶ）'), ('search_geo', '店舗検索（現在地）'),
        ('store_map', '店舗検索の地図ボタン'), ('store_tel', '店舗検索の電話ボタン'),
        ('shop', 'HPのお店のページ（LPのあと）'), ('store_web', '店舗検索のWeb予約ボタン')]


# 3つの行動（これ以外は NULL）。いちばん最後に使ったものを取る
LAST = """CASE WHEN e.event_name='lp_cta_click' AND e.cta='store_web' THEN 'web'
      WHEN e.event_name='店舗ページ' THEN 'shop'
      WHEN e.event_name='lp_cta_click' AND e.cta='store_map' THEN 'map' END"""


def bq(sql):
    r = subprocess.run(f'bq query --use_legacy_sql=false --format=json --max_rows=1000 --project_id={PROJECT}',
                       input=sql, capture_output=True, text=True, encoding='utf-8', shell=True,
                       env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},  # ないと自動実行のとき日本語が読めない（12/27）
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    out = r.stdout.strip()
    if r.returncode != 0 or not out.startswith('['):
        raise SystemExit('BigQueryでエラーになりました：' + (r.stdout + r.stderr).strip()[-600:])
    return json.loads(out)


def last_day():
    rows = bq(f"SELECT MAX(_TABLE_SUFFIX) d FROM {TABLE} WHERE _TABLE_SUFFIX BETWEEN '{START}' AND '{END}'")
    return rows[0]['d']


def base(until):
    """共通の部分：イベント・LPを最初に見たとき・予約したとき・訪問の入口"""
    return f"""
WITH ev AS (
  SELECT user_pseudo_id, event_name, event_timestamp ts, is_active_user act,
    (SELECT value.int_value FROM UNNEST(event_params) WHERE key='ga_session_id') sid,
    (SELECT value.string_value FROM UNNEST(event_params) WHERE key='page_location') loc,
    (SELECT value.string_value FROM UNNEST(event_params) WHERE key='cta_location') cta,
    collected_traffic_source.manual_source src, collected_traffic_source.manual_medium med,
    collected_traffic_source.manual_campaign_name camp, collected_traffic_source.gclid IS NOT NULL gc
  FROM {TABLE}
  WHERE _TABLE_SUFFIX BETWEEN '{START}' AND '{until}'
),
lp AS (SELECT user_pseudo_id, ARRAY_AGG(STRUCT(ts, sid) ORDER BY ts LIMIT 1)[OFFSET(0)] f
       FROM ev WHERE event_name='page_view' AND act AND loc LIKE '%lp-winter2026%' GROUP BY 1),
bk AS (SELECT e.user_pseudo_id, ARRAY_AGG(STRUCT(e.ts, e.sid) ORDER BY e.ts LIMIT 1)[OFFSET(0)] b
       FROM ev e JOIN lp ON lp.user_pseudo_id=e.user_pseudo_id
       WHERE e.event_name='booking_complete' AND e.ts > lp.f.ts GROUP BY 1),
ss AS (SELECT user_pseudo_id, sid,
         ANY_VALUE(IF(event_name='session_start', STRUCT(src, med, camp, gc), NULL)) s FROM ev GROUP BY 1,2),
lab AS (
  SELECT user_pseudo_id, sid,
    CASE WHEN s.med='pmax' OR LOWER(IFNULL(s.camp,'')) LIKE '%pmax%' THEN 'pmax'
         WHEN s.src='meta' OR LOWER(IFNULL(s.camp,'')) LIKE '%meta%' THEN 'meta'
         WHEN s.src='yahoo' AND s.med='cpc' THEN 'ysearch'
         WHEN s.src='google' AND s.med='cpc' AND IFNULL(s.camp,'') LIKE '%winter2026%' THEN 'gsearch'
         ELSE 'free' END k,
    CASE WHEN s.med='pmax' OR LOWER(IFNULL(s.camp,'')) LIKE '%pmax%' THEN 'P-MAX'
         WHEN s.src='meta' OR LOWER(IFNULL(s.camp,'')) LIKE '%meta%' THEN 'メタ広告'
         WHEN s.src='yahoo' AND s.med='cpc' THEN 'Yahoo!検索広告'
         WHEN s.src='google' AND s.med='cpc' AND IFNULL(s.camp,'') LIKE '%winter2026%' THEN 'Google検索広告'
         WHEN s.src='google' AND s.med='organic' THEN 'Googleの検索'
         WHEN s.src='yahoo' AND s.med='organic' THEN 'Yahoo!の検索'
         WHEN s.src='google' AND s.med='gbp' THEN 'Googleビジネスプロフィール'
         WHEN s.src IS NULL AND s.gc THEN 'Google広告（その他）'
         WHEN s.src IS NULL OR s.src='(direct)' THEN '記録なし'
         ELSE CONCAT(s.src, IF(s.med IS NULL, '', CONCAT(' / ', s.med))) END name
  FROM ss
)"""


def groups(until):
    sql = base(until) + """,
u AS (
  SELECT lp.user_pseudo_id, IFNULL(l.k, 'free') k, bk.b.ts IS NOT NULL booked,
    ARRAY_AGG(""" + LAST + """ IGNORE NULLS ORDER BY e.ts DESC LIMIT 1)[SAFE_OFFSET(0)] g
  FROM lp LEFT JOIN bk ON bk.user_pseudo_id=lp.user_pseudo_id
  LEFT JOIN lab l ON l.user_pseudo_id=lp.user_pseudo_id AND l.sid=lp.f.sid
  LEFT JOIN ev e ON e.user_pseudo_id=lp.user_pseudo_id AND e.ts > lp.f.ts AND (bk.b.ts IS NULL OR e.ts < bk.b.ts)
  GROUP BY 1,2,3
)
SELECT k, IFNULL(g, 'none') g,
  COUNT(*) n, COUNTIF(booked) b
FROM u GROUP BY 1,2"""
    out = {k: {g: [0, 0] for g in ('web', 'shop', 'map', 'none')} for k in ('meta', 'pmax', 'gsearch', 'ysearch', 'free')}
    for r in bq(sql):
        out[r['k']][r['g']] = [int(r['n']), int(r['b'])]
    return out


def bookings(until):
    cases = ' '.join(f"WHEN e.event_name='lp_cta_click' AND e.cta='{c}' THEN {i}" for i, (c, _) in enumerate(ACTS) if c != 'shop')
    shop_i = [c for c, _ in ACTS].index('shop')
    sql = base(until) + f""",
acts AS (
  SELECT bk.user_pseudo_id,
    ARRAY_AGG(DISTINCT CASE {cases} WHEN e.event_name='店舗ページ' THEN {shop_i} END IGNORE NULLS) a,
    ARRAY_AGG({LAST} IGNORE NULLS ORDER BY e.ts DESC LIMIT 1)[SAFE_OFFSET(0)] g
  FROM bk JOIN lp ON lp.user_pseudo_id=bk.user_pseudo_id
  JOIN ev e ON e.user_pseudo_id=bk.user_pseudo_id AND e.ts > lp.f.ts AND e.ts < bk.b.ts
  GROUP BY 1
)
SELECT
  FORMAT_TIMESTAMP('%m/%d', TIMESTAMP_MICROS(lp.f.ts), 'Asia/Tokyo') lp_d, l1.k lp_k, l1.name lp_in,
  FORMAT_TIMESTAMP('%m/%d', TIMESTAMP_MICROS(bk.b.ts), 'Asia/Tokyo') bk_d, l2.name bk_in,
  lp.f.sid = bk.b.sid same,
  (SELECT COUNT(DISTINCT sid) FROM ev x WHERE x.user_pseudo_id=lp.user_pseudo_id AND x.ts BETWEEN lp.f.ts AND bk.b.ts) visits,
  ARRAY_TO_STRING(ARRAY(SELECT CAST(v AS STRING) FROM UNNEST(acts.a) v ORDER BY v), ',') a, acts.g last
FROM bk JOIN lp ON lp.user_pseudo_id=bk.user_pseudo_id
LEFT JOIN lab l1 ON l1.user_pseudo_id=lp.user_pseudo_id AND l1.sid=lp.f.sid
LEFT JOIN lab l2 ON l2.user_pseudo_id=bk.user_pseudo_id AND l2.sid=bk.b.sid
LEFT JOIN acts ON acts.user_pseudo_id=bk.user_pseudo_id
ORDER BY bk.b.ts"""
    md = lambda s: '%d/%d' % tuple(int(x) for x in s.split('/'))
    out = []
    for r in bq(sql):
        a = [ACTS[int(i)][1] for i in r['a'].split(',')] if r.get('a') else []
        out.append({'lp': md(r['lp_d']), 'key': r['lp_k'] or 'free', 'lp_in': r['lp_in'] or '記録なし',
                    'bk': md(r['bk_d']), 'bk_in': r['bk_in'] or '記録なし',
                    'same': r['same'] == 'true', 'visits': int(r['visits']), 'acts': a, 'last': r.get('last') or 'none'})
    return out


def collect(until):
    """BigQueryで数えて、data.enc に入れる3つ（bq_groups・bq_bookings・weights）を返す"""
    d = dt.datetime.strptime(until, '%Y%m%d').date()
    label = f'{d.month}/{d.day}'
    with ThreadPoolExecutor(2) as ex:  # 2つの集計を同時に
        fg, fb = ex.submit(groups, until), ex.submit(bookings, until)
        g, books = fg.result(), fb.result()
    tot = {x: [sum(g[k][x][i] for k in g) for i in (0, 1)] for x in ('web', 'shop', 'map', 'none')}
    weights = dict(WEIGHTS)
    weights['basis'] = {'period': f'12/4〜{label}', 'source': 'BigQuery', **{x: [v[1], v[0]] for x, v in tot.items()}}
    return {'bq_groups': {'through': label, 'by': g}, 'bq_bookings': {'until': label, 'list': books}, 'weights': weights}


def main():
    res = collect(last_day())
    print('BigQuery', res['bq_groups']['through'], 'まで')
    print('グループ（予約した人, 人数）', json.dumps(res['weights']['basis'], ensure_ascii=False))
    for k, v in res['bq_groups']['by'].items():
        print(' ', k, json.dumps(v))
    for b in res['bq_bookings']['list']:
        print(' 予約', json.dumps(b, ensure_ascii=False))
    if '--dry-run' in sys.argv:
        return
    pw = rc.password()
    data = json.loads(rc.decrypt(ENC.read_text(encoding='utf-8'), pw))
    data.update(res)
    with open(ENC, 'w', encoding='utf-8', newline='\n') as f:
        f.write(rc.encrypt(json.dumps(data, ensure_ascii=False, indent=1).encode('utf-8'), pw))
    print('data.enc に入れました（pushは git で）')


if __name__ == '__main__':
    main()
