#!/usr/bin/env python3
"""
배치: DART 주요계정을 전 상장사에 대해 받아 지표 테이블(필터 전)을 data/ 에 저장한다.
웹(app.py)은 이 CSV만 읽고 조건 필터만 한다. 웹에서 DART를 직접 호출하지 않는다.

사용:
  DART_API_KEY=... python build_data.py --year 2026 --reprt 11014
  reprt: 11013 1분기 / 11012 반기 / 11014 3분기 / 11011 사업보고서
QoQ(직전 분기 대비)는 11012(반기−1분기), 11014(3분기−반기)일 때만 계산한다.

dart_screener.py(원본 사본)의 함수를 그대로 가져다 쓴다(수정 없음).
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))                 # dart_screener.py (원본 사본, 수정 없음)
import dart_screener as ds                     # noqa: E402
import market_data                             # noqa: E402

ds.CACHE = HERE / "dart_cache"                 # 캐시는 이 폴더 안에
ds.CACHE.mkdir(exist_ok=True)

API_KEY = os.environ.get("DART_API_KEY", "")
BASE = "https://opendart.fss.or.kr/api"
SLEEP = 0.35
DATA = HERE / "data"

PERIOD_LABEL = {"11013": "1분기", "11012": "상반기", "11014": "3분기", "11011": "연간"}
PREV_CUM = {"11012": "11013", "11014": "11012"}   # 직전 누적 보고서(QoQ 산출용)


def fetch_period(codes, year, reprt):
    recs = []
    batches = [codes[i:i + 100] for i in range(0, len(codes), 100)]
    for i, batch in enumerate(batches, 1):
        print(f"  [{year}/{reprt}] 배치 {i}/{len(batches)}", end="\r", flush=True)
        r = requests.get(f"{BASE}/fnlttMultiAcnt.json",
                         params={"crtfc_key": API_KEY, "corp_code": ",".join(batch),
                                 "bsns_year": year, "reprt_code": reprt}, timeout=30)
        r.raise_for_status()
        d = r.json()
        if d.get("status") == "000":
            recs += d.get("list", [])
        elif d.get("status") != "013":
            print(f"\n  ! status={d.get('status')} {d.get('message')}")
        time.sleep(SLEEP)
    print()
    return recs


def to_company_df(recs, annual, suffix=""):
    cur_key = "thstrm_amount" if annual else "thstrm_add_amount"
    prv_key = "frmtrm_amount" if annual else "frmtrm_add_amount"
    bucket = {}
    for rec in recs:
        name = (rec.get("account_nm") or "").strip()
        if name in ds.REVENUE_NAMES:
            field = "revenue"
        elif name in ds.PROFIT_NAMES:
            field = "op_profit"
        else:
            continue
        key = (rec["corp_code"], rec.get("fs_div", "OFS"))
        row = bucket.setdefault(key, {"corp_code": rec["corp_code"], "fs_div": rec.get("fs_div", "OFS")})
        row[f"{field}_cur"] = ds._to_num(rec.get(cur_key)) or ds._to_num(rec.get("thstrm_amount"))
        row[f"{field}_prv"] = ds._to_num(rec.get(prv_key)) or ds._to_num(rec.get("frmtrm_amount"))
    df = pd.DataFrame(bucket.values())
    if df.empty:
        return df
    df["_p"] = (df["fs_div"] == "CFS").astype(int)
    df = df.sort_values("_p", ascending=False).drop_duplicates("corp_code").drop(columns="_p")
    if suffix:
        df = df.rename(columns={c: c + suffix for c in df.columns if c not in ("corp_code", "fs_div")})
    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", required=True)
    ap.add_argument("--reprt", required=True, choices=list(PERIOD_LABEL))
    a = ap.parse_args()
    if not API_KEY:
        raise SystemExit("DART_API_KEY 환경변수를 설정하세요.")

    corps = ds.load_corp_codes()
    mkt = market_data.load_market_data(fallback=ds.load_market_data)
    if mkt.empty:
        raise SystemExit("시총 데이터를 못 받았습니다. 네트워크/네이버 API 확인.")
    corps = corps[corps["stock_code"].isin(set(mkt["stock_code"]))].copy()
    print(f"[live] 상장사 {len(corps)}사")
    codes = corps["corp_code"].tolist()

    annual = a.reprt == "11011"
    cur = to_company_df(fetch_period(codes, a.year, a.reprt), annual)
    if cur.empty:
        raise SystemExit(f"{a.year}/{a.reprt} 데이터 없음. 아직 공시 전일 수 있습니다.")

    fin = cur.merge(corps, on="corp_code", how="left")
    need = ["revenue_cur", "revenue_prv", "op_profit_cur", "op_profit_prv"]
    fin = fin.dropna(subset=need)
    fin = fin[(fin["revenue_cur"] > 0) & (fin["revenue_prv"] > 0)].copy()
    fin["margin_cur"] = fin["op_profit_cur"] / fin["revenue_cur"]
    fin["margin_prv"] = fin["op_profit_prv"] / fin["revenue_prv"]
    fin["margin_gain"] = fin["margin_cur"] - fin["margin_prv"]
    fin["rev_growth"] = fin["revenue_cur"] / fin["revenue_prv"] - 1

    # QoQ: 당기 누적 − 직전 누적 = 당분기 단독, 직전 분기 단독과 비교
    has_qoq = a.reprt in PREV_CUM
    if has_qoq:
        prev = to_company_df(fetch_period(codes, a.year, PREV_CUM[a.reprt]), False, suffix="_pc")
        fin = fin.merge(prev.drop(columns="fs_div"), on="corp_code", how="left")
        if a.reprt == "11012":
            # 직전 분기 단독 = 1분기 누적 그 자체
            fin["rev_q_prev"] = fin["revenue_cur_pc"]
            fin["op_q_prev"] = fin["op_profit_cur_pc"]
        else:
            # 3분기: 직전 분기(2Q) 단독 = 반기 누적 − 1분기 누적 → 1분기도 필요
            q1 = to_company_df(fetch_period(codes, a.year, "11013"), False, suffix="_q1")
            fin = fin.merge(q1.drop(columns="fs_div"), on="corp_code", how="left")
            fin["rev_q_prev"] = fin["revenue_cur_pc"] - fin["revenue_cur_q1"]
            fin["op_q_prev"] = fin["op_profit_cur_pc"] - fin["op_profit_cur_q1"]
        fin["rev_q_cur"] = fin["revenue_cur"] - fin["revenue_cur_pc"]
        fin["op_q_cur"] = fin["op_profit_cur"] - fin["op_profit_cur_pc"]
        fin["rev_qoq"] = fin["rev_q_cur"] / fin["rev_q_prev"] - 1
        fin["op_qoq_delta"] = fin["op_q_cur"] - fin["op_q_prev"]
        fin["qoq_better"] = (fin["rev_q_prev"].notna() & (fin["rev_q_cur"] > fin["rev_q_prev"])
                             & (fin["op_q_cur"] > fin["op_q_prev"]))
    else:
        for c in ["rev_q_prev", "op_q_prev", "rev_q_cur", "op_q_cur", "rev_qoq", "op_qoq_delta"]:
            fin[c] = None
        fin["qoq_better"] = False

    fin = fin.merge(mkt, on="stock_code", how="left")

    cols = ["corp_name", "stock_code", "market", "fs_div",
            "revenue_prv", "revenue_cur", "rev_growth",
            "op_profit_prv", "op_profit_cur", "margin_prv", "margin_cur", "margin_gain",
            "rev_q_prev", "rev_q_cur", "op_q_prev", "op_q_cur", "rev_qoq", "op_qoq_delta", "qoq_better",
            "market_cap", "trade_value"]
    out = fin[cols].sort_values("margin_gain", ascending=False)
    DATA.mkdir(exist_ok=True)
    out.to_csv(DATA / "metrics.csv", index=False, encoding="utf-8")

    kst = timezone(timedelta(hours=9))
    meta = {
        "year": a.year, "reprt": a.reprt,
        "period": f"{a.year}년 {PERIOD_LABEL[a.reprt]}",
        "compare": "전년 동기 누적" if not annual else "전년",
        "has_qoq": bool(has_qoq),
        "companies": int(len(out)),
        "generated_at": datetime.now(kst).strftime("%Y-%m-%d %H:%M KST"),
    }
    (DATA / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"저장: data/metrics.csv ({len(out)}사), data/meta.json {meta['period']}")


if __name__ == "__main__":
    main()
