# sentinel
Master Strategist 체계의 Sentinel 8신호 자동 산출 저장소.

- `engine/` 계산 엔진(v1.5, 2026-09-28 개정)·픽스처·실행기
- `state/latest.json` 최신 판정 (주간 브리핑의 유일한 입력) · `state/history.csv` 일자별 판정 누적 · `state/nonquant.json` 비정량 신호 판정(S1·S2·S3은 `engine/nonquant_compute.py`가 코드 판정, S5 판정과 미결 문구는 MS 세션이 직접 커밋, 엔진·임계표는 PR로만) · `state/nonquant_observed.json` 비정량 관측값(자동 실행이 Exa로 읽어 기록, `EXA_API_KEY` 필요) · `state/weekly_view.txt` 주간 브리핑용 최신 표
- `ssot/ref/` 비정량 판정용 기준 분포(CAPE 월간, FINRA 신용잔고) · `engine/weekly_view.py` 주간 브리핑용 표 생성(읽기 전용) · `briefings/weekly/` 일요일 표 스냅숏(전주 대조용) · `engine/briefing_facts.py` 데일리 브리핑 사실 수집기(판정 없음, 브리핑 세션이 실행)
- `ms/` MS 판단 원장과 자동 채점(`ms/calls.csv`는 MS 세션이 행 추가만, 채점은 워크플로 `ms-calls`가 매일과 원장 갱신 때 돌림, 판정 산출과 독립). 형식과 판독은 `ms/README.md`
- `cache/` 시계열 방어선(1차 취득 성공 시 자동 갱신)
- `ssot/SSOT.md` 임계표 정본
- 매일 05:30 KST 예약 실행(GitHub 예약은 4~24시간 지연이 잦음, 2026-11~12 실측), 데일리 브리핑 발행분이 올라오면(월~토 07:55경) 즉시 1회, 관측값이 올라오면 즉시 1회 추가 실행. 카운트 변동·신규 이탈·판정유보·소스 열화·분기 만료 D-3 이면 Issue 생성(메일 통지)

## 초기 설정 (상세는 SENTINEL_사용자조치안내 문서)
1. 저장소는 Public 으로 만든다 → 주간 브리핑이 `https://raw.githubusercontent.com/<아이디>/sentinel/main/state/latest.json` 을 토큰 없이 읽는다
2. Settings › Secrets and variables › Actions: `FRED_API_KEY`, `EXA_API_KEY`(비정량 자동 읽기) 등록
3. Actions 탭에서 `sentinel-daily` 수동 실행 1회 → state/latest.json 생성 확인
4. (선택) Private 저장소로 두려면 GIST_TOKEN·GIST_ID 를 추가 등록하면 공개 Gist 로 미러된다
5. 엔진·임계표 변경은 PR로만
