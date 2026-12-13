"""
실적 스크리너 웹 (Streamlit 한 화면)
data/metrics.csv(배치 결과)를 읽어 조건만 필터한다. DART 호출 없음.
"""
import json
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"

st.set_page_config(page_title="실적 스크리너", page_icon="📈", layout="wide")


# ───────── 설정(시크릿은 없으면 기본값) ─────────
def secret(key, default):
    try:
        return st.secrets.get(key, default)
    except Exception:
        return default


AMP_KEY = secret("AMPLITUDE_API_KEY", "")
SHOW_PRESETS = str(secret("SHOW_PRESETS", "false")).lower() == "true"

PRESETS = {
    "보수적": dict(rev_growth=10.0, margin_gain=2.0, market_cap=3000, trade_value=10, revenue=500, qoq=False),
    "성장": dict(rev_growth=30.0, margin_gain=2.0, market_cap=1000, trade_value=5, revenue=300, qoq=False),
    "QoQ 턴어라운드": dict(rev_growth=0.0, margin_gain=0.0, market_cap=1000, trade_value=5, revenue=300, qoq=True),
}
DEFAULT = PRESETS["보수적"]


# ───────── 데이터 ─────────
@st.cache_data(ttl=3600)
def load():
    df = pd.read_csv(DATA / "metrics.csv", dtype={"stock_code": str})
    meta = json.loads((DATA / "meta.json").read_text(encoding="utf-8"))
    return df, meta


# ───────── Amplitude ─────────
def track(event, props=None):
    """브라우저에서 amplitude.track 호출. 키가 없으면 아무것도 안 한다."""
    if not AMP_KEY:
        return
    payload = json.dumps(props or {}, ensure_ascii=False)
    components.html(f"""
<script src="https://cdn.amplitude.com/libs/analytics-browser-2.11.0-min.js.gz"></script>
<script>
  amplitude.init("{AMP_KEY}", {{ defaultTracking: false, serverZone: "US" }});
  amplitude.track("{event}", {payload});
</script>""", height=0, width=0)


ss = st.session_state
if "seen" not in ss:
    ss.seen = True
    track("page_view")
for k, v in DEFAULT.items():
    ss.setdefault(k, v)
ss.setdefault("last_filter", None)
ss.setdefault("last_search", "")
ss.setdefault("pending_events", [])


def apply_preset(name):
    for k, v in PRESETS[name].items():
        ss[k] = v
    ss.pending_events.append(("preset_click", {"preset": name}))


# ───────── 화면 ─────────
try:
    df, meta = load()
except FileNotFoundError:
    st.error("데이터 파일이 없습니다. build_data.py를 먼저 실행하세요.")
    st.stop()

st.title("실적 스크리너")
st.caption(
    f"기준: {meta['period']} 보고서, {meta['compare']} 대비 · 상장사 {meta['companies']:,}사 · "
    f"데이터 생성 {meta['generated_at']} · 출처 DART 전자공시, KRX"
)

q = st.text_input(
    "종목 검색", key="search",
    placeholder="회사명 또는 종목코드 (입력하면 조건을 무시하고 전체에서 찾습니다)",
).strip()

if SHOW_PRESETS:
    st.write("빠른 조건")
    cols = st.columns(len(PRESETS) + 3)
    for i, name in enumerate(PRESETS):
        cols[i].button(name, on_click=apply_preset, args=(name,), use_container_width=True)

with st.container(border=True):
    c1, c2, c3, c4, c5, c6 = st.columns(6)
    c1.number_input("매출 증가율 ≥ (%)", step=5.0, key="rev_growth")
    c2.number_input("영업이익률 개선 ≥ (%p)", step=1.0, key="margin_gain")
    c3.number_input("시가총액 ≥ (억)", step=500, key="market_cap")
    c4.number_input("거래대금 ≥ (억)", step=5, key="trade_value")
    c5.number_input("매출 규모 ≥ (억)", step=100, key="revenue")
    c6.checkbox("QoQ 개선만", key="qoq", disabled=not meta.get("has_qoq", False),
                help="직전 분기보다 당분기 매출과 영업이익이 모두 늘어난 회사만")

f = {k: ss[k] for k in DEFAULT}
cond = (
    (df["rev_growth"] * 100 >= f["rev_growth"])
    & (df["margin_gain"] * 100 >= f["margin_gain"])
    & (df["op_profit_cur"] > 0)
    & (df["revenue_cur"] >= f["revenue"] * 1e8)
    & (df["market_cap"].fillna(0) >= f["market_cap"] * 1e8)
    & (df["trade_value"].fillna(0) >= f["trade_value"] * 1e8)
)
if f["qoq"]:
    cond &= df["qoq_better"].fillna(False).astype(bool)
out = df[cond].copy()

# 조건이 바뀐 렌더에서만 filter_apply 이벤트
key = json.dumps(f, sort_keys=True)
if ss.last_filter is not None and key != ss.last_filter:
    ss.pending_events.append(("filter_apply", {**f, "result_count": int(len(out))}))
ss.last_filter = key

# 종목 검색: 입력이 있으면 조건을 무시하고 전체에서 회사명·종목코드로 찾는다
if q:
    ql = q.lower()
    mask = (
        df["corp_name"].str.lower().str.contains(ql, na=False)
        | df["stock_code"].astype(str).str.contains(q, na=False)
    )
    view = df[mask].copy()
else:
    view = out
if q and q != ss.last_search:
    ss.pending_events.append(("stock_search", {"q": q, "result_count": int(len(view))}))
ss.last_search = q


def eok(s):
    return (pd.to_numeric(s, errors="coerce") / 1e8).round(0)


disp = pd.DataFrame({
    "회사명": view["corp_name"],
    "종목코드": view["stock_code"],
    "시장": view["market"] if "market" in view else "",
    "매출(전년동기, 억)": eok(view["revenue_prv"]),
    "매출(당기, 억)": eok(view["revenue_cur"]),
    "매출 증가율(%)": (view["rev_growth"] * 100).round(1),
    "영업이익률(전년동기, %)": (view["margin_prv"] * 100).round(1),
    "영업이익률(당기, %)": (view["margin_cur"] * 100).round(1),
    "이익률 개선(%p)": (view["margin_gain"] * 100).round(1),
    "QoQ 개선": view["qoq_better"].map({True: "O", False: ""}) if meta.get("has_qoq") else "",
    "시가총액(억)": eok(view["market_cap"]),
    "거래대금(억)": eok(view["trade_value"]),
    "재무제표": view["fs_div"].map({"CFS": "연결", "OFS": "별도"}),
})

if q:
    st.subheader(f"'{q}' 검색 {len(disp):,}사  (조건 무시 · 전체 {len(df):,}사)")
else:
    st.subheader(f"조건 충족 {len(disp):,}사  (전체 {len(df):,}사)")
num = {c: st.column_config.NumberColumn(format="localized") for c in disp.columns
       if c.endswith("억)") or c.endswith("%)") or c.endswith("%p)")}
st.dataframe(disp, use_container_width=True, hide_index=True, height=560,
             column_config={"종목코드": st.column_config.TextColumn(), **num})

csv = disp.to_csv(index=False, encoding="utf-8-sig").encode("utf-8-sig")
st.download_button("CSV 다운로드", csv, file_name=f"screener_{meta['year']}_{meta['reprt']}.csv",
                   mime="text/csv",
                   on_click=lambda: ss.pending_events.append(("csv_download", {"result_count": int(len(disp))})))

st.caption(
    "영업이익이 흑자인 회사만 보여 줍니다. 연결재무제표가 있으면 연결, 없으면 별도 기준입니다. "
    "분기·반기 수치는 누적 기준이고, QoQ는 누적 차이로 당분기 단독을 계산한 값입니다. "
    "시가총액·거래대금은 네이버 증권 기준 최근 거래일 값입니다. "
    "공시 데이터를 정리해 보여 주는 도구이며 투자 권유가 아닙니다. 투자 판단과 책임은 본인에게 있습니다."
)

for ev, props in ss.pending_events:
    track(ev, props)
ss.pending_events = []
