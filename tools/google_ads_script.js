// ウィンターセール レポート用（Google広告の「スクリプト」に貼るもの）
// 毎朝、12/4〜前の日までの「キャンペーンごとの費用・クリック数」をスプレッドシートに書き出す。
// GitHubの自動更新（毎朝11時）がこのシートを読んで、レポートの広告費に入れる。

var SHEET_URL = 'https://docs.google.com/spreadsheets/d/1HbsjQZxW2Fq68XdlWs60qH1YbrqdJ76bgqjF6i6ahbE/edit';
var START = '2026-12-04';
var END = '2026-12-27';

function main() {
  var tz = AdsApp.currentAccount().getTimeZone();
  var yesterday = Utilities.formatDate(new Date(Date.now() - 24 * 3600 * 1000), tz, 'yyyy-MM-dd');
  var end = yesterday < END ? yesterday : END;

  var q = "SELECT segments.date, campaign.name, metrics.cost_micros, metrics.clicks, metrics.impressions " +
          "FROM campaign WHERE segments.date BETWEEN '" + START + "' AND '" + end + "' " +
          "AND metrics.impressions > 0";
  var rows = [['日付', 'キャンペーン', '費用', 'クリック', '表示']];
  var it = AdsApp.search(q);
  while (it.hasNext()) {
    var r = it.next();
    rows.push([
      r.segments.date,
      r.campaign.name,
      Math.round(Number(r.metrics.costMicros) / 1000000),
      Number(r.metrics.clicks),
      Number(r.metrics.impressions)
    ]);
  }

  var sh = SpreadsheetApp.openByUrl(SHEET_URL).getSheets()[0];
  sh.clear();
  sh.getRange(1, 1, rows.length, 1).setNumberFormat('@');  // 日付を文字のまま入れる
  sh.getRange(1, 1, rows.length, 5).setValues(rows);
  sh.getRange(1, 7).setValue('更新：' + Utilities.formatDate(new Date(), tz, 'yyyy-MM-dd HH:mm'));
  Logger.log((rows.length - 1) + '行を書き出しました');
}
