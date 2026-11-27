#!/usr/bin/env python3
"""登記統計の抽出結果から、相続登記の年次・月次・地域別の集計CSVを作る。

系列の定義:
- 相続による所有権の移転（souzoku）: 2024年4月に区分が分離されて
  からの系列。2024年の年次値は4〜12月の集計である点に注意。
- 継続系列（keizoku）: 「相続その他一般承継による所有権の移転」の
  系列を、2024年は3区分（相続その他一般承継＝1〜3月分、相続、
  一般承継（相続を除く。））の合計、2025年以降は相続＋一般承継
  （相続を除く。）の合計でつないだ、長期比較用の系列。
- 相続人申告の申出（shako）: 相続人申告登記の申出件数。

使い方: python3 touki_aggregate.py 蓄積先ディレクトリ 出力先ディレクトリ
出力: touki_annual.csv / touki_monthly.csv /
      touki_monthly_region.csv / touki_annual_region.csv
"""
import csv
import json
import os
import sys


def load_records(storage):
    path = os.path.join(storage, "parsed", "records.jsonl")
    records = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def val(records, **kw):
    """条件に合うレコードの count を返す（なければ None）。"""
    for r in records:
        if all(r.get(k) == v for k, v in kw.items()):
            return r.get("count")
    return None


def add(a, b):
    if a is None or b is None:
        return None
    return a + b


def write_csv(path, fieldnames, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for row in rows:
            w.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in fieldnames})


def main(storage, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    records = load_records(storage)

    # --- 年次（全国） ---
    years = sorted({r["year"] for r in records if r["kind"] == "annual_national"})
    annual = []
    for y in years:
        g = dict(kind="annual_national", year=y)
        s_land = val(records, target="land", category="souzoku", **g)
        s_bldg = val(records, target="bldg", category="souzoku", **g)
        so_land = val(records, target="land", category="souzoku_sonota", **g)
        so_bldg = val(records, target="bldg", category="souzoku_sonota", **g)
        i_land = val(records, target="land", category="ippan", **g)
        i_bldg = val(records, target="bldg", category="ippan", **g)
        souzoku = add(s_land, s_bldg)
        sonota = add(so_land, so_bldg)
        ippan = add(i_land, i_bldg)
        if sonota is not None and souzoku is None:
            keizoku = sonota
            note = ""
        elif sonota is not None and souzoku is not None:
            # 2024年: 相続その他一般承継は1〜3月分のみ。3区分の合計でつなぐ
            keizoku = sonota + souzoku + (ippan or 0)
            note = "「相続による」は2024年4〜12月の集計（区分分離のため）。継続系列は3区分の合計"
        elif souzoku is not None:
            keizoku = souzoku + (ippan or 0)
            note = ""
        else:
            keizoku = None
            note = ""
        annual.append({
            "year": y,
            "souzoku_land": s_land, "souzoku_bldg": s_bldg, "souzoku_total": souzoku,
            "keizoku_total": keizoku,
            "shako_total": add(val(records, target="land", category="shako", **g),
                               val(records, target="bldg", category="shako", **g)),
            "note": note,
        })
    write_csv(os.path.join(out_dir, "touki_annual.csv"),
              ["year", "souzoku_land", "souzoku_bldg", "souzoku_total",
               "keizoku_total", "shako_total", "note"], annual)

    # --- 月次（全国）と月次（管内別） ---
    months = sorted({r["period"] for r in records if r["kind"] == "monthly_region"})
    monthly = []
    monthly_region = []
    for ym in months:
        g = dict(kind="monthly_region", period=ym, row_kind="national", office="総数")
        monthly.append({
            "ym": ym,
            "souzoku_land": val(records, target="land", category="souzoku", **g),
            "souzoku_bldg": val(records, target="bldg", category="souzoku", **g),
            "souzoku_total": add(val(records, target="land", category="souzoku", **g),
                                 val(records, target="bldg", category="souzoku", **g)),
            "shako_total": add(val(records, target="land", category="shako", **g),
                               val(records, target="bldg", category="shako", **g)),
        })
        blocs = sorted({r["office"] for r in records
                        if r["kind"] == "monthly_region" and r["period"] == ym
                        and r["row_kind"] == "bloc"})
        for b in blocs:
            gb = dict(kind="monthly_region", period=ym, row_kind="bloc", office=b)
            monthly_region.append({
                "ym": ym, "bloc": b,
                "souzoku_total": add(val(records, target="land", category="souzoku", **gb),
                                     val(records, target="bldg", category="souzoku", **gb)),
            })
    write_csv(os.path.join(out_dir, "touki_monthly.csv"),
              ["ym", "souzoku_land", "souzoku_bldg", "souzoku_total", "shako_total"],
              monthly)
    write_csv(os.path.join(out_dir, "touki_monthly_region.csv"),
              ["ym", "bloc", "souzoku_total"], monthly_region)

    # --- 年次（地域別・地方法務局まで） ---
    region_rows = []
    for r in records:
        if r["kind"] != "annual_region" or r["category"] != "souzoku":
            continue
        region_rows.append(r)
    keys = sorted({(r["period"], r["row_kind"], r["office"]) for r in region_rows})
    annual_region = []
    for period, row_kind, office in keys:
        g = dict(kind="annual_region", period=period, row_kind=row_kind, office=office,
                 category="souzoku")
        sample = next(r for r in region_rows
                      if (r["period"], r["row_kind"], r["office"]) == (period, row_kind, office))
        annual_region.append({
            "year": int(period), "row_kind": row_kind, "office": office,
            "bloc": sample.get("bloc") or "",
            "souzoku_land": val(records, target="land", **g),
            "souzoku_bldg": val(records, target="bldg", **g),
            "souzoku_total": add(val(records, target="land", **g),
                                 val(records, target="bldg", **g)),
        })
    write_csv(os.path.join(out_dir, "touki_annual_region.csv"),
              ["year", "row_kind", "office", "bloc", "souzoku_land",
               "souzoku_bldg", "souzoku_total"], annual_region)

    print("annual: %d years, monthly: %d months, annual_region: %d rows"
          % (len(annual), len(monthly), len(annual_region)))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
