#!/usr/bin/env python3
"""法務省 登記統計の公開ファイルを取得し、相続登記まわりを蓄積する。

取得経路（アプリケーションID不要の公式ファイル経路）:
  1. 法務省「登記統計 統計表」一覧ページ
     https://www.moj.go.jp/housei/toukei/toukei_ichiran_touki.html
     から、e-Stat のファイル一覧（lid）を年報・月報ぶん拾う。
  2. e-Stat のファイル一覧ページから、対象の統計表（stat_infid）を
     表題で特定する。
  3. e-Stat のファイルダウンロード
     （/stat-search/file-download?statInfId=...&fileKind=4 = Excel）
     で統計表を取得する。

対象の統計表（総括・不動産・その他）:
  - 年報 第4表・第5表「種類別 土地／建物に関する登記の件数及び個数」
    （最新年報のファイルに直近10年分が入っている。全国・年次）
  - 年報 第13表・第14表「法務局及び地方法務局管内別・種類別
    土地／建物の権利に関する登記の件数及び個数」（地域別・年次）
  - 月報 第5表・第6表「法務局及び地方法務局管内別・種類別
    土地／建物の権利に関する登記の件数及び個数」
    （地域別・月次。総数の行から全国の月次も得られる）
  抽出する区分は、相続による所有権の移転、一般承継（相続を除く。）
  による所有権の移転、相続その他一般承継による所有権の移転
  （2024年3月までの旧区分）、相続人申告の申出の登記。

利用条件: e-Stat利用規約（政府標準利用規約（第2.0版）に準拠、
CC BY 4.0互換）。出典の記載と、編集・加工した旨の記載が条件。
数値データは著作権の対象外。取得は月次周期の範囲で、間隔を空ける。

使い方: python3 touki_collect.py 蓄積先ディレクトリ
蓄積先には raw/（取得したExcel）、parsed/records.jsonl（抽出結果）、
manifest.json（取得ファイルの一覧とハッシュ）、runs.jsonl を置く。
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
ICHIRAN_URL = "https://www.moj.go.jp/housei/toukei/toukei_ichiran_touki.html"
LIST_URL = "https://www.e-stat.go.jp/stat-search/files?page=1&layout=datalist&lid={lid}"
DOWNLOAD_URL = "https://www.e-stat.go.jp/stat-search/file-download?statInfId={infid}&fileKind=4"
SLEEP_SEC = 0.7

# 月報の蓄積開始月（相続と一般承継の区分が分離された月）
MONTHLY_START = (2024, 4)
# 年報の地域別を取る年（この年数ぶんの年報一覧を引く）
ANNUAL_REGION_YEARS = 2

ZEN2HAN = str.maketrans("０１２３４５６７８９", "0123456789")

CATEGORY_KEYS = [
    ("souzoku_sonota", lambda s: s.startswith("相続その他一般承継")),
    ("souzoku", lambda s: s.startswith("相続による")),
    ("ippan", lambda s: s.startswith("一般承継（相続を除く。）")),
    ("shako", lambda s: "相続人申告" in s and "申出" in s),
]


def norm(text):
    return re.sub(r"\s+", "", str(text or "")).replace("　", "")


def fetch(url, binary=False):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    return data if binary else data.decode("utf-8", errors="ignore")


def parse_ichiran(html):
    """統計表一覧ページから、総括・不動産・その他の年報lidと月報lidを拾う。"""
    tokens = re.findall(r"<h[23][^>]*>(.*?)</h[23]>|<a[^>]+href=\"([^\"]+)\"[^>]*>(.*?)</a>",
                        html, re.S)
    section = ""
    annual = {}
    monthly = []
    for head, href, text in tokens:
        if head:
            section = re.sub(r"<[^>]+>", "", head).strip()
            continue
        if not section.startswith("総括"):
            continue
        t = re.sub(r"<[^>]+>", "", text).strip()
        m = re.search(r"lid=(\d+)", href or "")
        if not m:
            continue
        lid = m.group(1)
        ym = re.fullmatch(r"２０(\d\d)年", t)
        if ym:
            annual[2000 + int(ym.group(1))] = lid
        elif re.fullmatch(r"\d+月", t.translate(ZEN2HAN)):
            monthly.append(lid)
    # 月報リンクは2007年1月から月順に並んでいる前提で年月へ対応づける
    monthly_map = {}
    for i, lid in enumerate(monthly):
        monthly_map[(2007 + i // 12, i % 12 + 1)] = lid
    return annual, monthly_map


def parse_list_page(html):
    """e-Statのファイル一覧ページから (stat_infid, 表題) を拾う。"""
    out = {}
    for href, text in re.findall(r"href=\"([^\"]+)\"[^>]*>([^<]{4,120})<", html):
        m = re.search(r"stat_infid=(\d+)", href)
        if m:
            out[m.group(1)] = norm(text)
    return out


def find_infid(datasets, title_norm):
    """表題の前方一致で探す（年報の種類別表は「(平成28年～令和7年)」等の
    期間サフィックスが表題に付くため）。"""
    for infid, title in datasets.items():
        if title.startswith(title_norm):
            return infid
    return None


def wareki_to_year(label):
    s = norm(label).replace("元年", "1年")
    m = re.fullmatch(r"令和(\d+)年", s)
    if m:
        return 2018 + int(m.group(1))
    m = re.fullmatch(r"平成(\d+)年", s)
    if m:
        return 1988 + int(m.group(1))
    return None


def to_int(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).replace(",", "").strip()
    if s in ("", "…", "-", "―"):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def category_key(label_norm):
    for key, pred in CATEGORY_KEYS:
        if pred(label_norm):
            return key
    return None


def parse_national_annual(path, target):
    """年報 第4表・第5表（種類別、年が列）から対象区分の件数を抽出する。"""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    year_cols = {}
    for row in rows[:6]:
        for ci, cell in enumerate(row):
            y = wareki_to_year(cell) if cell else None
            if y:
                year_cols[ci] = y
    if not year_cols:
        raise ValueError("年次列が見つからない: %s" % path)
    records = []
    for row in rows:
        if len(row) < 4 or norm(row[3]) != "件数":
            continue
        label = norm(row[1]) + norm(row[2])
        key = category_key(label)
        if not key:
            continue
        for ci, year in year_cols.items():
            if ci < len(row):
                records.append({
                    "kind": "annual_national", "target": target,
                    "year": year, "category": key,
                    "count": to_int(row[ci]),
                })
    return records


def parse_region(path, target, kind, period):
    """管内別・種類別表（区分が列、管内が行）から対象区分の件数を抽出する。"""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    header_idx = None
    for i, row in enumerate(rows[:8]):
        if any(cell and "相続による" in norm(cell) for cell in row):
            header_idx = i
            break
    if header_idx is None:
        raise ValueError("区分見出し行が見つからない: %s" % path)
    header = rows[header_idx]
    unit_idx = None
    for j in range(header_idx + 1, min(header_idx + 4, len(rows))):
        if any(cell and norm(cell) == "件数" for cell in rows[j]):
            unit_idx = j
            break
    if unit_idx is None:
        raise ValueError("件数・個数の行が見つからない: %s" % path)
    unit_row = rows[unit_idx]
    cat_cols = {}
    for ci, cell in enumerate(header):
        if not cell:
            continue
        key = category_key(norm(cell))
        if key and ci not in cat_cols.values():
            if ci < len(unit_row) and norm(unit_row[ci]) == "件数":
                cat_cols[key] = ci
    if "souzoku" not in cat_cols and "souzoku_sonota" not in cat_cols:
        raise ValueError("相続区分の列が見つからない: %s" % path)
    records = []
    bloc = None
    for row in rows[unit_idx + 1:]:
        if len(row) < 2:
            continue
        office = norm(row[1])
        if not office:
            continue
        if office == "総数":
            row_kind, row_bloc = "national", None
        elif office.endswith("法務局管内"):
            row_kind, row_bloc = "bloc", office
            bloc = office
        else:
            row_kind, row_bloc = "office", bloc
        for key, ci in cat_cols.items():
            if ci < len(row):
                records.append({
                    "kind": kind, "target": target, "period": period,
                    "row_kind": row_kind, "office": office, "bloc": row_bloc,
                    "category": key, "count": to_int(row[ci]),
                })
    return records


def main(storage):
    raw_dir = os.path.join(storage, "raw")
    parsed_dir = os.path.join(storage, "parsed")
    os.makedirs(raw_dir, exist_ok=True)
    os.makedirs(parsed_dir, exist_ok=True)

    html = fetch(ICHIRAN_URL)
    annual_lids, monthly_lids = parse_ichiran(html)
    if not annual_lids or not monthly_lids:
        raise SystemExit("統計表一覧ページからlidを取得できなかった")
    latest_annual_year = max(annual_lids)
    region_years = sorted(annual_lids)[-ANNUAL_REGION_YEARS:]

    jobs = []  # (kind, target, period, lid, title_norm)
    T = {
        "nat_land": norm("種類別 土地に関する登記の件数及び個数"),
        "nat_bldg": norm("種類別 建物に関する登記の件数及び個数"),
        "reg_land": norm("法務局及び地方法務局管内別・種類別 土地の権利に関する登記の件数及び個数"),
        "reg_bldg": norm("法務局及び地方法務局管内別・種類別 建物の権利に関する登記の件数及び個数"),
    }
    jobs.append(("annual_national", "land", str(latest_annual_year),
                 annual_lids[latest_annual_year], T["nat_land"]))
    jobs.append(("annual_national", "bldg", str(latest_annual_year),
                 annual_lids[latest_annual_year], T["nat_bldg"]))
    for y in region_years:
        jobs.append(("annual_region", "land", str(y), annual_lids[y], T["reg_land"]))
        jobs.append(("annual_region", "bldg", str(y), annual_lids[y], T["reg_bldg"]))
    for (y, m) in sorted(monthly_lids):
        if (y, m) >= MONTHLY_START:
            jobs.append(("monthly_region", "land", "%04d-%02d" % (y, m),
                         monthly_lids[(y, m)], T["reg_land"]))
            jobs.append(("monthly_region", "bldg", "%04d-%02d" % (y, m),
                         monthly_lids[(y, m)], T["reg_bldg"]))

    list_cache = {}
    manifest = []
    records = []
    for kind, target, period, lid, title_norm in jobs:
        if lid not in list_cache:
            time.sleep(SLEEP_SEC)
            list_cache[lid] = parse_list_page(fetch(LIST_URL.format(lid=lid)))
        infid = find_infid(list_cache[lid], title_norm)
        if not infid:
            print("WARN: 表が見つからない lid=%s title=%s" % (lid, title_norm), file=sys.stderr)
            continue
        fname = "%s_%s_%s.xlsx" % (kind, period, infid)
        fpath = os.path.join(raw_dir, fname)
        time.sleep(SLEEP_SEC)
        data = fetch(DOWNLOAD_URL.format(infid=infid), binary=True)
        with open(fpath, "wb") as f:
            f.write(data)
        manifest.append({
            "file": fname, "stat_infid": infid, "lid": lid,
            "kind": kind, "target": target, "period": period,
            "title": title_norm,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "url": DOWNLOAD_URL.format(infid=infid),
        })
        if kind == "annual_national":
            recs = parse_national_annual(fpath, target)
        else:
            recs = parse_region(fpath, target, kind, period)
        for r in recs:
            r["source_file"] = fname
        records += recs
        print("fetched %s (%s records)" % (fname, len(recs)))

    with open(os.path.join(parsed_dir, "records.jsonl"), "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    with open(os.path.join(storage, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"files": manifest}, f, ensure_ascii=False, indent=1)
    now = datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")
    with open(os.path.join(storage, "runs.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": now, "files": len(manifest), "records": len(records)},
                           ensure_ascii=False) + "\n")
    print("done: %d files, %d records" % (len(manifest), len(records)))


if __name__ == "__main__":
    main(sys.argv[1])
