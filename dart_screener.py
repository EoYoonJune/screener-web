#!/usr/bin/env python3
"""
DART OpenAPI 실적 스크리너
매출 증가 + 영업이익률 개선을 동시에 만족하는 상장사 추출

전제:
  - DART OpenAPI 인증키 보유
  - pip install requests pandas pykrx

주의:
  - 실 API 호출 테스트 미완료. 첫 실행 시 TEST_MODE=True로 소수 종목만 확인 권장
  - DART 일일 호출 한도가 있습니다 (문서 확인 필요, 통상 2만건)
"""

import os
import io
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import requests
import pandas as pd

# ─────────────────────────────────────────────────────────
# 설정
# ─────────────────────────────────────────────────────────
API_KEY = os.environ.get("DART_API_KEY", "")   # export DART_API_KEY=...
BASE = "https://opendart.fss.or.kr/api"
CACHE = Path("./dart_cache")
CACHE.mkdir(exist_ok=True)

TEST_MODE = False         # True면 상위 200개사만 조회 (한도 소진 방지)
SLEEP = 0.35              # 호출 간격(초). 너무 빠르면 차단될 수 있음

# 비교 기간: 반기보고서 누적 기준 YoY
BSNS_YEAR = "2026"
REPRT_CODE = "11012"      # 11011 사업 / 11012 반기 / 11013 1Q / 11014 3Q

# 스크리닝 조건
MIN_MARKET_CAP = 300_000_000_000    # 시총 하한 3,000억 (원칙 1: 소형주 배제)
MIN_TRADE_VALUE = 1_000_000_000     # 20일 평균 거래대금 하한 10억
MIN_REVENUE_GROWTH = 0.10           # 매출 증가율 하한 +10%
MIN_MARGIN_GAIN = 0.02              # 영업이익률 개선폭 하한 +2%p
MIN_REVENUE = 50_000_000_000        # 매출 규모 하한 500억 (기저효과 방지)

REVENUE_NAMES = {"매출액", "영업수익", "수익(매출액)"}
PROFIT_NAMES = {"영업이익", "영업이익(손실)"}


# ─────────────────────────────────────────────────────────
# 1. 기업 고유번호 (corp_code) 확보
# ─────────────────────────────────────────────────────────
def load_corp_codes() -> pd.DataFrame:
    """DART corpCode.xml 다운로드 → 상장사만 반환. 결과는 캐시."""
    cache_file = CACHE / "corp_codes.csv"
    if cache_file.exists():
        return pd.read_csv(cache_file, dtype=str)

    r = requests.get(f"{BASE}/corpCode.xml",
                     params={"crtfc_key": API_KEY}, timeout=60)
    r.raise_for_status()

    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        xml_bytes = z.read(z.namelist()[0])

    rows = []
    for el in ET.fromstring(xml_bytes).iter("list"):
        stock = (el.findtext("stock_code") or "").strip()
        if not stock:                       # 비상장 제외
            continue
        rows.append({
            "corp_code": el.findtext("corp_code").strip(),
            "corp_name": el.findtext("corp_name").strip(),
            "stock_code": stock,
        })

    df = pd.DataFrame(rows).drop_duplicates("stock_code")
    df.to_csv(cache_file, index=False)
    print(f"[corp_code] 상장사 {len(df)}건")
    return df


# ─────────────────────────────────────────────────────────
# 2. 다중회사 주요계정 배치 조회
# ─────────────────────────────────────────────────────────
def _to_num(v):
    """DART 금액 문자열 → int. '-', '', None 처리."""
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "-"):
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def fetch_batch(corp_codes: list[str]) -> list[dict]:
    """최대 100개사 주요계정 조회."""
    r = requests.get(
        f"{BASE}/fnlttMultiAcnt.json",
        params={
            "crtfc_key": API_KEY,
            "corp_code": ",".join(corp_codes),
            "bsns_year": BSNS_YEAR,
            "reprt_code": REPRT_CODE,
        },
        timeout=30,
    )
    r.raise_for_status()
    data = r.json()

    status = data.get("status")
    if status == "013":          # 조회 데이터 없음 — 정상 케이스
        return []
    if status != "000":
        print(f"  ! API status={status} {data.get('message')}")
        return []
    return data.get("list", [])


def parse_records(records: list[dict]) -> pd.DataFrame:
    """
    계정 레코드 → 회사별 1행으로 정리.

    핵심: 반기/분기는 thstrm_add_amount(당기누적) vs frmtrm_add_amount(전기누적)
    로 비교해야 기준이 일치함. 회사마다 thstrm_amount가 3개월/6개월로 갈림.
    """
    is_annual = (REPRT_CODE == "11011")
    cur_key = "thstrm_amount" if is_annual else "thstrm_add_amount"
    prv_key = "frmtrm_amount" if is_annual else "frmtrm_add_amount"

    bucket: dict[tuple, dict] = {}
    for rec in records:
        name = (rec.get("account_nm") or "").strip()
        if name in REVENUE_NAMES:
            field = "revenue"
        elif name in PROFIT_NAMES:
            field = "op_profit"
        else:
            continue

        key = (rec["corp_code"], rec.get("fs_div", "OFS"))
        row = bucket.setdefault(key, {
            "corp_code": rec["corp_code"],
            "fs_div": rec.get("fs_div", "OFS"),
        })

        cur = _to_num(rec.get(cur_key)) or _to_num(rec.get("thstrm_amount"))
        prv = _to_num(rec.get(prv_key)) or _to_num(rec.get("frmtrm_amount"))
        row[f"{field}_cur"] = cur
        row[f"{field}_prv"] = prv

    df = pd.DataFrame(bucket.values())
    if df.empty:
        return df

    # 연결(CFS) 우선, 없으면 별도(OFS)
    df["_pref"] = (df["fs_div"] == "CFS").astype(int)
    df = (df.sort_values("_pref", ascending=False)
            .drop_duplicates("corp_code")
            .drop(columns="_pref"))
    return df


# ─────────────────────────────────────────────────────────
# 3. 시총·거래대금 병합 (DART에 없는 데이터)
# ─────────────────────────────────────────────────────────
def load_market_data() -> pd.DataFrame:
    """시가총액·거래대금 확보. FinanceDataReader 우선, pykrx 폴백. 실패 시 빈 DF."""
    # 1순위: FinanceDataReader (KRX 전종목 스냅샷)
    try:
        import FinanceDataReader as fdr
        df = fdr.StockListing("KRX")
        df = df.rename(columns={
            "Code": "stock_code", "Marcap": "market_cap", "Amount": "trade_value",
        })
        df = df[["stock_code", "market_cap", "trade_value"]].dropna(subset=["market_cap"])
        if not df.empty:
            print(f"[market] FinanceDataReader 시총 {len(df)}종목")
            return df
    except Exception as e:
        print(f"[warn] FinanceDataReader 실패: {e}")

    # 2순위: pykrx
    try:
        from pykrx import stock
    except ImportError:
        print("[warn] 시총 소스 없음 — 시총 필터를 건너뜁니다 "
              "(소형주가 대량 유입될 수 있음)")
        return pd.DataFrame()

    today = pd.Timestamp.today()
    for back in range(0, 10):                     # 휴장일 대비
        d = (today - pd.Timedelta(days=back)).strftime("%Y%m%d")
        try:
            cap = stock.get_market_cap_by_ticker(d, market="ALL")
            if not cap.empty:
                break
        except Exception:
            continue
    else:
        print("[warn] pykrx 조회 실패 — 시총 필터를 건너뜁니다")
        return pd.DataFrame()

    cap = cap.reset_index().rename(columns={
        "티커": "stock_code", "시가총액": "market_cap", "거래대금": "trade_value",
    })
    return cap[["stock_code", "market_cap", "trade_value"]]


# ─────────────────────────────────────────────────────────
# 4. 메인
# ─────────────────────────────────────────────────────────
def main():
    if not API_KEY:
        raise SystemExit("DART_API_KEY 환경변수를 설정하세요.")

    corps = load_corp_codes()

    # 현재 상장 종목의 시총·거래대금 (pykrx) — 조기 로드하여 재사용
    mkt = load_market_data()

    if not mkt.empty:
        # corpCode.xml에는 상장폐지사도 stock_code가 남아있음 → 현재 상장사로 제한
        live = set(mkt["stock_code"])
        before = len(corps)
        corps = corps[corps["stock_code"].isin(live)].copy()
        print(f"[live] 현재 상장사로 제한: {before} → {len(corps)}")

    if TEST_MODE:
        if not mkt.empty:
            # 시총 상위 200개사만 (실데이터 보장 + 대형주 취지에 부합)
            rank = corps.merge(mkt[["stock_code", "market_cap"]],
                               on="stock_code", how="left")
            corps = (rank.sort_values("market_cap", ascending=False)
                         .head(200)
                         .drop(columns="market_cap"))
            print("[TEST_MODE] 시총 상위 200개사만 조회")
        else:
            # 시총 데이터가 없으면: corpCode.xml 앞부분엔 상장폐지사가 몰려 있어
            # head(200)는 빈 결과가 나옴 → 전체에 걸쳐 고르게 200개 샘플링
            step = max(1, len(corps) // 200)
            corps = corps.iloc[::step].head(200)
            print("[TEST_MODE] 시총 데이터 없음 — 전체에서 200개 균등 샘플링")

    codes = corps["corp_code"].tolist()
    batches = [codes[i:i + 100] for i in range(0, len(codes), 100)]

    frames = []
    for i, batch in enumerate(batches, 1):
        print(f"  배치 {i}/{len(batches)} ...", end="\r")
        recs = fetch_batch(batch)
        if recs:
            frames.append(parse_records(recs))
        time.sleep(SLEEP)
    print()

    if not frames:
        raise SystemExit("수집된 데이터가 없습니다. 연도/보고서코드를 확인하세요.")

    fin = pd.concat(frames, ignore_index=True)
    fin = fin.merge(corps, on="corp_code", how="left")

    # 결측 제거
    need = ["revenue_cur", "revenue_prv", "op_profit_cur", "op_profit_prv"]
    fin = fin.dropna(subset=need)
    fin = fin[(fin["revenue_cur"] > 0) & (fin["revenue_prv"] > 0)]

    # 지표 계산
    fin["margin_cur"] = fin["op_profit_cur"] / fin["revenue_cur"]
    fin["margin_prv"] = fin["op_profit_prv"] / fin["revenue_prv"]
    fin["margin_gain"] = fin["margin_cur"] - fin["margin_prv"]
    fin["rev_growth"] = fin["revenue_cur"] / fin["revenue_prv"] - 1

    # 시장 데이터 병합 (앞서 로드한 mkt 재사용)
    if not mkt.empty:
        fin = fin.merge(mkt, on="stock_code", how="left")
    else:
        fin["market_cap"] = None
        fin["trade_value"] = None

    # ── 스크리닝 ──
    cond = (
        (fin["rev_growth"] >= MIN_REVENUE_GROWTH) &
        (fin["margin_gain"] >= MIN_MARGIN_GAIN) &
        (fin["op_profit_cur"] > 0) &                  # 흑자 전제
        (fin["revenue_cur"] >= MIN_REVENUE)           # 기저효과 방지
    )
    if fin["market_cap"].notna().any():
        cond &= (fin["market_cap"] >= MIN_MARKET_CAP)
        cond &= (fin["trade_value"] >= MIN_TRADE_VALUE)

    out = fin[cond].copy()
    out = out.sort_values("margin_gain", ascending=False)

    cols = ["corp_name", "stock_code", "fs_div",
            "revenue_prv", "revenue_cur", "rev_growth",
            "margin_prv", "margin_cur", "margin_gain",
            "market_cap", "trade_value"]
    out = out[cols]

    # 표시용 포맷
    disp = out.copy()
    for c in ["rev_growth", "margin_prv", "margin_cur", "margin_gain"]:
        disp[c] = (disp[c] * 100).round(2)
    for c in ["revenue_prv", "revenue_cur", "market_cap", "trade_value"]:
        # 시총 데이터가 없으면 market_cap/trade_value가 None(object)이므로 숫자 변환
        disp[c] = (pd.to_numeric(disp[c], errors="coerce") / 1e8).round(0)  # 억원

    path = f"screen_{BSNS_YEAR}_{REPRT_CODE}.csv"
    disp.to_csv(path, index=False, encoding="utf-8-sig")

    print(f"\n전체 {len(fin)}사 중 조건 충족 {len(out)}사")
    print(f"저장: {path}  (금액 단위: 억원, 비율 단위: %)\n")
    print(disp.head(30).to_string(index=False))


if __name__ == "__main__":
    main()
