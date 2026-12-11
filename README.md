# 실적 스크리너 (웹)

DART 전자공시의 분기 실적으로 「매출이 늘고 영업이익률이 좋아진 상장사」를 조건으로 걸러 보는 화면입니다.
시가총액·거래대금은 네이버 증권(최근 거래일) 값을 씁니다. 투자 권유가 아닙니다.

## 구조
- `build_data.py` 하루 1회 배치. DART 주요계정을 전 상장사에 대해 받아 `data/metrics.csv`(필터 전 지표 테이블)와 `data/meta.json`을 만듭니다.
- `market_data.py` 시가총액·거래대금 소스(네이버 증권 모바일 API, 로그인 불필요).
- `app.py` Streamlit 화면. CSV만 읽고 조건 필터·표·CSV 다운로드. DART를 직접 호출하지 않습니다.
- `dart_screener.py` 원래 CLI 스크리너의 사본. 함수만 가져다 쓰고 고치지 않습니다.

## 실행
```
set DART_API_KEY=발급키           # 배치에만 필요. 코드·CSV에 넣지 않습니다
python build_data.py --year 2026 --reprt 11014
streamlit run app.py
```
reprt: 11013 1분기, 11012 반기, 11014 3분기, 11011 사업보고서.

## 배포
Streamlit Community Cloud. 시크릿은 `.streamlit/secrets.toml.example` 참고(AMPLITUDE_API_KEY, SHOW_PRESETS).
데이터 갱신은 `.github/workflows/build_data.yml`이 매일 돌려 CSV를 커밋합니다(저장소 시크릿 DART_API_KEY 필요).
