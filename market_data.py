"""
시가총액·거래대금 소스.
1순위 네이버 증권 모바일 API(로그인 불필요). 단위: marketValue 억원, accumulatedTradingValue 백만원 → 원으로 환산.
2순위 기존 dart_screener.load_market_data (FinanceDataReader/pykrx). 2026-12 기준 둘 다 깨져 있어 폴백일 뿐이다.
거래대금은 최근 거래일 하루치다(20일 평균 아님).
"""
import time

import pandas as pd
import requests

H = {"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"}
URL = "https://m.stock.naver.com/api/stocks/marketValue/{mk}"


def _num(s):
    try:
        return float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None


def load_naver(page_size=100, sleep=0.2) -> pd.DataFrame:
    rows = []
    for mk in ("KOSPI", "KOSDAQ"):
        page = 1
        while True:
            r = requests.get(URL.format(mk=mk), params={"page": page, "pageSize": page_size}, headers=H, timeout=20)
            r.raise_for_status()
            d = r.json()
            stocks = d.get("stocks", [])
            for s in stocks:
                if s.get("stockEndType") != "stock":
                    continue
                mv, tv = _num(s.get("marketValue")), _num(s.get("accumulatedTradingValue"))
                rows.append({"stock_code": s["itemCode"], "market": mk,
                             "market_cap": mv * 1e8 if mv is not None else None,
                             "trade_value": tv * 1e6 if tv is not None else None})
            total = int(d.get("totalCount", 0))
            if page * page_size >= total or not stocks:
                break
            page += 1
            time.sleep(sleep)
    df = pd.DataFrame(rows).dropna(subset=["market_cap"]).drop_duplicates("stock_code")
    print(f"[market] 네이버 시총 {len(df)}종목")
    return df


def load_market_data(fallback=None) -> pd.DataFrame:
    try:
        df = load_naver()
        if len(df) > 1000:
            return df
        print(f"[warn] 네이버 응답이 너무 적음({len(df)})")
    except Exception as e:
        print(f"[warn] 네이버 실패: {e}")
    if fallback is not None:
        df = fallback()
        if not df.empty:
            df["market"] = None
        return df
    return pd.DataFrame()
