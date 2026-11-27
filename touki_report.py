#!/usr/bin/env python3
"""登記統計の集計CSVから可視化HTMLと通知文を作る。

相続登記は2024年4月の義務化で、施行日前の相続分にも2027年3月31日
という経過期限がある。レポートは、相続による所有権移転登記の
年次・月次の推移と地域別の内訳に、この期限までの残り期間を
必ず添えて出す。

利用条件（e-Stat利用規約＝政府標準利用規約（第2.0版））に従い、
出典と加工の明示をHTML末尾と通知文に入れる。本レポートは統計の
集計であり、個別の相続手続きに関する助言ではない。

使い方: python3 touki_report.py 集計CSVのあるディレクトリ 出力.html 通知文.txt
"""
import csv
import html
import json
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone

SOURCE = "出典：法務省「登記統計」（政府統計の総合窓口 e-Stat）をもとに作成"
DEADLINE = date(2027, 3, 31)
COLOR = "#3b6ea5"
AXIS = "#8A877C"
INK = "#1C1C1C"
MUTED = "#55534E"


def load_csv(path):
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k, v in list(r.items()):
            if k == "note" or k in ("ym", "bloc", "office", "row_kind"):
                continue
            r[k] = int(v) if v not in ("", None) else None
    return rows


def fmt(v):
    return format(v, ",") if v is not None else "—"


def svg_bars(items, unit="件"):
    """items: [(label, value), ...] の棒グラフ。"""
    w, h, pad = 960, 300, 44
    top = max((v for _, v in items if v), default=1)
    bw = (w - pad * 2) / max(len(items), 1)
    parts = ['<svg viewBox="0 0 %d %d" xmlns="http://www.w3.org/2000/svg" role="img">' % (w, h)]
    parts.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="%s"/>' % (pad, h - pad, w - pad, h - pad, AXIS))
    for i, (label, v) in enumerate(items):
        if v is None:
            continue
        x = pad + i * bw
        bh = (h - pad * 2) * v / top if top else 0
        y = h - pad - bh
        parts.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s"><title>%s: %s%s</title></rect>'
                     % (x + 1, y, max(bw - 2, 1), bh, COLOR, label, format(v, ","), unit))
        if bw >= 26:
            parts.append('<text x="%.1f" y="%.1f" font-size="12" text-anchor="middle" fill="%s">%s</text>'
                         % (x + bw / 2, y - 6, INK, format(v, ",")))
        parts.append('<text x="%.1f" y="%d" font-size="12" text-anchor="middle" fill="%s">%s</text>'
                     % (x + bw / 2, h - pad + 16, MUTED, label))
    parts.append("</svg>")
    return "".join(parts)


def render_page(title, kicker, h1, lede, body, foot):
    """共通レポートテンプレート（analysis-hub）でページを組み立てる。

    テンプレートが見つからない環境（パーツ単体での利用）では、
    最小限の埋め込み様式にフォールバックする。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    tpl_path = os.path.join(here, "..", "analysis-hub", "report_template.html")
    try:
        with open(tpl_path, encoding="utf-8") as f:
            tpl = f.read()
    except OSError:
        tpl = None
    if tpl is None:
        return ("<!DOCTYPE html>\n<html lang=\"ja\"><head><meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
                "<title>%s</title></head><body><h1>%s</h1>%s%s<footer>%s</footer></body></html>"
                % (title, h1, lede, body, foot))
    page = tpl
    for key, val in (("{{TITLE}}", title), ("{{KICKER}}", kicker), ("{{H1}}", h1),
                     ("{{LEDE}}", lede), ("{{BODY}}", body), ("{{FOOT}}", foot)):
        page = page.replace(key, val)
    return page


def section(no, label, title, inner):
    return ('<section class="sec"><div class="sec-head">'
            '<span class="sec-no">%s</span><span class="sec-label">%s</span><h2>%s</h2>'
            '</div>%s</section>' % (no, label, title, inner))


def table(headers, rows, txt_cols=()):
    ths = "".join('<th%s>%s</th>' % (' class="txt"' if i in txt_cols else "", html.escape(h))
                  for i, h in enumerate(headers))
    trs = []
    for row in rows:
        tds = "".join('<td%s>%s</td>' % (' class="txt"' if i in txt_cols else "", html.escape(str(c)))
                      for i, c in enumerate(row))
        trs.append("<tr>%s</tr>" % tds)
    return ('<div class="table-wrap"><table class="data"><thead><tr>%s</tr></thead>'
            "<tbody>%s</tbody></table></div>" % (ths, "".join(trs)))


def main(derived_dir, html_out, notify_out):
    annual = load_csv(os.path.join(derived_dir, "touki_annual.csv"))
    monthly = load_csv(os.path.join(derived_dir, "touki_monthly.csv"))
    monthly_region = load_csv(os.path.join(derived_dir, "touki_monthly_region.csv"))
    annual_region = load_csv(os.path.join(derived_dir, "touki_annual_region.csv"))

    today = datetime.now(timezone(timedelta(hours=9))).date()
    days_left = (DEADLINE - today).days
    deadline_text = ("相続登記義務化の経過期限（2027年3月31日）まで残り %s 日" % format(days_left, ",")
                     if days_left >= 0 else "相続登記義務化の経過期限（2027年3月31日）は過ぎています")

    if not annual and not monthly:
        notify_text = "\n".join([
            "【相続登記まとめ】",
            "集計データがまだありません。収集の実行が前提です。",
            deadline_text,
            SOURCE,
        ])
        body = '<section class="sec"><p>集計データがまだありません。</p></section>'
        html_doc = render_page("相続登記の推移まとめ", "REGISTRATION STATISTICS / INHERITANCE",
                               "相続登記の推移まとめ", "", body, "<p>%s</p>" % SOURCE)
        with open(html_out, "w", encoding="utf-8") as f:
            f.write(html_doc)
        with open(notify_out, "w", encoding="utf-8") as f:
            f.write(notify_text + "\n")
        print(notify_text)
        return

    latest_annual = annual[-1] if annual else None
    latest_month = monthly[-1] if monthly else None

    lines = ["【相続登記まとめ】", "集計日: %s" % today.strftime("%Y-%m-%d")]
    if latest_annual and latest_annual["souzoku_total"] is not None:
        lines.append("%s年（年報）の相続による所有権移転登記: %s件（土地 %s件＋建物 %s件）" % (
            latest_annual["year"], fmt(latest_annual["souzoku_total"]),
            fmt(latest_annual["souzoku_land"]), fmt(latest_annual["souzoku_bldg"])))
        if latest_annual["shako_total"] is not None:
            lines.append("相続人申告の申出（%s年）: %s件" % (latest_annual["year"], fmt(latest_annual["shako_total"])))
    if latest_month:
        lines.append("直近月 %s（月報・暫定）: %s件（土地 %s件＋建物 %s件）" % (
            latest_month["ym"], fmt(latest_month["souzoku_total"]),
            fmt(latest_month["souzoku_land"]), fmt(latest_month["souzoku_bldg"])))
    lines.append(deadline_text)
    lines.append(SOURCE)
    notify_text = "\n".join(lines)

    lede = ""
    if latest_annual and latest_annual["souzoku_total"] is not None:
        lede = ('<p class="lede">%s年の相続による所有権移転登記は %s件。%s。</p>'
                % (latest_annual["year"], fmt(latest_annual["souzoku_total"]), deadline_text))

    body = ""
    if annual:
        rows = [[str(r["year"]), fmt(r["keizoku_total"]), fmt(r["souzoku_total"]), fmt(r["shako_total"])]
                for r in annual]
        chart = '<div class="chart">%s</div>' % svg_bars(
            [(str(r["year"]), r["keizoku_total"]) for r in annual])
        inner = (table(["年", "相続その他一般承継による移転（継続系列）", "相続による移転", "相続人申告の申出"], rows)
                 + chart
                 + '<p>継続系列は、2024年3月までの旧区分「相続その他一般承継による所有権の移転」を、'
                   '2024年は3区分の合計、2025年以降は「相続による移転」と「一般承継（相続を除く。）'
                   'による移転」の合計でつないだ長期比較用の系列です。「相続による移転」の2024年の値は'
                   '区分が分離された2024年4〜12月の集計です。</p>')
        body += section("01", "ANNUAL", "年次推移（全国）", inner)
    if monthly:
        recent = monthly[-12:]
        rows = [[r["ym"], fmt(r["souzoku_total"]), fmt(r["souzoku_land"]),
                 fmt(r["souzoku_bldg"]), fmt(r["shako_total"])] for r in recent]
        chart = '<div class="chart">%s</div>' % svg_bars(
            [(r["ym"][2:], r["souzoku_total"]) for r in monthly])
        inner = (table(["月", "相続による移転（計）", "土地", "建物", "相続人申告の申出"], rows)
                 + chart
                 + '<p>月報の値は暫定値で、年報の公表時に確定値へ置き換わります。</p>')
        body += section("02", "MONTHLY", "月次推移（全国、2024年4月〜）", inner)
    if annual_region:
        latest_year = max(r["year"] for r in annual_region)
        blocs = [r for r in annual_region if r["year"] == latest_year and r["row_kind"] == "bloc"]
        blocs.sort(key=lambda r: -(r["souzoku_total"] or 0))
        rows = [[r["office"], fmt(r["souzoku_total"]), fmt(r["souzoku_land"]), fmt(r["souzoku_bldg"])]
                for r in blocs]
        offices = [r for r in annual_region if r["year"] == latest_year and r["row_kind"] == "office"]
        offices.sort(key=lambda r: -(r["souzoku_total"] or 0))
        rows2 = [[r["office"], fmt(r["souzoku_total"])] for r in offices[:10]]
        inner = (table(["法務局管内", "%s年 相続による移転（計）" % latest_year, "土地", "建物"],
                       rows, txt_cols=(0,))
                 + table(["地方法務局（上位10）", "%s年 相続による移転（計）" % latest_year],
                         rows2, txt_cols=(0,)))
        body += section("03", "REGION", "地域別（%s年・年報）" % latest_year, inner)

    foot = ("<p>%s</p>"
            "<p>件数は登記が完了した件数です。月報は暫定値を含みます。"
            "本レポートは統計の集計であり、個別の相続手続きに関する助言ではありません。</p>" % SOURCE)
    html_doc = render_page("相続登記の推移まとめ", "REGISTRATION STATISTICS / INHERITANCE",
                           "相続登記の推移まとめ", lede, body, foot)
    with open(html_out, "w", encoding="utf-8") as f:
        f.write(html_doc)
    with open(notify_out, "w", encoding="utf-8") as f:
        f.write(notify_text + "\n")
    print(notify_text)

    url = os.environ.get("DISCORD_WEBHOOK_URL")
    if url:
        req = urllib.request.Request(url, data=json.dumps({"content": notify_text}).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "touki-tools/0.1"})
        urllib.request.urlopen(req, timeout=30)
        print("notified: discord webhook")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3])
