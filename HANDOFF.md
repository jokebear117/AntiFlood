# 작업 인계: UI/UX와 Solar 분석 개선 (2026-12-01)

Claude Code에서 진행하던 작업을 이어받기 위한 기록이다. 원래 요구사항은 [HANDOFF_GUIDELINES.md](HANDOFF_GUIDELINES.md)의 "AntiFlood UI/UX 및 Solar 분석 시스템 개선 지침"(1~20절) 전문이며 먼저 끝까지 읽는다. 핵심은 불필요한 UI 제거, Solar 분석 완결성, 결과의 표, 차트, 지도 표현, 내부 정보(근거 ID, 진행 로그) 비노출이다. 작업이 끝나면 이 파일을 지운다.

## 현재 상태

브랜치 `solar/analysis-plan`. 커밋하지 않은 변경이 작업 트리에 있다(`git diff --stat`으로 확인). 아직 커밋하지 않았다.

### 끝난 작업

백엔드 (`src/antiflood/`)
- `metrics.py`: 강우 종료 후 침수 지표 3개 추가. `post_rain_flood_h`(지역 누적 강우 95% 도달 시각부터 침수 면적이 그때의 10% 이하가 될 때까지), `rain_end_flooded_area_m2`, `post_rain_remaining_share`. 기록 끝까지 줄지 않으면 censored로 표시한다. 이유: 2022-08-08 사건은 0.01 mm 약한 비가 기록 끝 직전까지 이어져 "마지막 강우 시각" 기준은 쓸모가 없다.
- `analysis_plan.py`: 계획 도구에 `asks`(질문의 요구 항목, kind=value/series/relation) 추가. `requirements()`가 빠진 지표 추가, series면 `series_metric`, relation이면 `correlate`를 채운다. `validate(session, raw, goal)`는 질문에 없는 자치구 `within`과, 질문이 두 방식을 모두 말할 때의 `where.mode`를 버린다(Solar가 예시의 "마포구"를 복사하던 문제).
- `analysis_executor.py`: `coverage`(요청 항목별 수행 여부와 이유), `view`(map 또는 report) 추가. 표에 강우 종료 시각과 censored 표시, 정렬 동률은 잔존 비율로 구분. `summary_text`는 표를 반복하지 않는 한 줄로 축소, 실험은 `experiment_direction()`. 조사 처리 `with_and`, `josa`, `ro` 추가.
- `agent.py`: 해석 도구를 `answer`(문자열), `answer_evidence_ids`, `insights`, `caveats`로 변경. 해석 프롬프트를 "표에 없는 관계를 설명" 중심으로 재작성. `check_answer`는 문장 단위로 검사해 수치 3개 이상 나열(답변은 4개 이상), 인과 단정(`CAUSAL`), 화면에 이미 있는 한계 반복(`GENERIC`, 지표 caution)을 버린다. `compose()`와 `plain()`은 근거 ID, 상투어, 가운데 점, 줄표를 제거한다.

프론트엔드 (`web/`)
- AI 결과: 진행 로그와 근거 ID 목록 제거. 답변은 결론, 해석, 주의 순. 계산하지 못한 요청 항목만 경고로 표시. 표는 정렬 열 안에 막대를 넣고 같은 내용의 막대 차트는 그리지 않는다. 지도 옆에서는 지역, 시각, 정렬 값 열만 보이고 "넓게 보기"(`#report`, 지도 위에 덮는 넓은 결과 화면)에서 전체 열을 보인다. `view=report` 결과는 자동으로 넓은 화면에 열린다. 표의 지역을 누르면 지도에서 선택하고 AI 무지개 링을 그린다. 시계열 차트에 강우 종료 표시, 차트를 누르면 그 시각으로 이동.
- "계산 기준과 한계"에 결과, 범위, 시각, 조건, 지표 정의, 보정, 한계를 표시한다.
- 사용자 노출 문자열의 가운데 점과 줄표를 쉼표, `~`, `-`로 바꿨다.

## 바로 다음 할 일

1. `analysis_executor.py`의 `display()`에 `s` 단위를 `초`로 표시하는 분기를 추가한다(현재 "150.8 s"). `experiment_direction()`에서 마지막이 아닌 절의 어미를 "줄었고/늘었고/같았고"로 바꾼다(현재 "줄었습니다, ...줄었습니다").
2. 서버를 다시 띄워 두 질문으로 확인한다(서울 전역 실행 `00068f3409834941b21e6d1b39ba826e`을 기록 탭에서 연다).
   - "비가 그친 뒤에도 침수가 오래 남은 행정동 5곳을 찾아 수심 변화와 배수능력을 보여줘." 기대: 서울 426개 동 대상, 요청 항목 4개 모두 계산, 표, 수심 변화 차트, 산점도, 지도 연결.
   - "CPU 스레드 수를 바꾸면 Reference와 Optimized의 계산 시간과 속도 배율이 어떻게 달라져?" 기대: 넓은 결과 화면 자동, 두 방식 열이 모두 표에 있음, 답변 첫 문장이 살아남음.
3. 대시보드 나머지 탭 distill(아직 안 함): 비교 탭의 중복 수치(단축률과 배율, 물 흐름과 유량 반영 감소율), 지도 범례의 설명 문구, 실행 탭의 `label-unit`, 지역 탭의 안내 문구 등을 화면에서 실제로 보고 제거 또는 통합한다. 지침 4절의 판단 순서(제거, 통합, 필요할 때만, 항상 표시)를 따른다.
4. 시각 다듬기: 넓은 결과 화면의 표 열 폭과 차트 크기, 실험 xy 차트 글자 크기를 브라우저에서 확인한다.
5. 검증: `python scripts/check-analysis.py <실행 ID>`(WSL)로 분석 계산을 독립 계산과 비교한다. 전체 Solar 평가(`scripts/solar-cases.py`)는 기능을 마친 뒤 한 번만 돌린다.
6. 문서: `AGENTS.md`에 디자인과 분석 원칙을 짧게 반영하고, `docs/RUNNING.md`의 "AI 분석"과 "분석 에이전트" 절(답변의 `[E1, E2]` 설명, "분석 과정" 설명 등)을 현재 동작에 맞게 고친다. README를 고칠 때는 `docs/README_RULES.md`를 먼저 읽는다.
7. 변경을 검토하고 커밋한다.

## 실행과 확인 방법

- 개발 서버: `.claude/launch.json`의 `antiflood-dev`(WSL에서 `ANTIFLOOD_PORT=8001 python -m antiflood.api`). 포트 8000의 PID 276은 사용자가 띄운 서버이니 건드리지 않는다. 서버를 멈춘 뒤에도 WSL 안에 python이 남으면 포트가 막히니 `ps aux | grep antiflood.api`로 확인한다.
- 파이썬 문법 확인: `python -c "import ast;ast.parse(open('<파일>',encoding='utf-8').read())"`, 자바스크립트: `node --check web/app.js`.
- Solar 없이 계획 실행만 확인하는 스크립트 예: 세션 생성(`analysis.Session(Path("outputs/frames"), data.dataset_dir(), run_id, {})`) 뒤 `analysis_plan.from_tool("plan_regional", {...})`, `validate`, `analysis_executor.execute`. WSL venv(`~/.venvs/antiflood`)에서 실행한다.
- 분석 상태 확인: `GET /api/agent/analyses/<id>`의 `interpretation.rejected`에 버려진 문장과 이유가 있다.

## 시행착오에서 얻은 판단 기준

- Solar는 계획 프롬프트 예시의 고유명사(예: "마포구")를 질문과 무관하게 복사한다. 예시를 고치기보다 서버 검증에서 질문에 없는 범위를 버리는 방식이 확실하다.
- Solar의 해석 답변은 프롬프트로 금지해도 표의 수치를 나열한다. 서버의 문장 단위 검사(`check_answer`)가 실제 품질을 지킨다. 거른 문장은 `interpretation.rejected`에서 확인한다.
- Solar가 `answer`를 객체 필드로 받으면 자주 비워 둔다. 문자열 필드로 바꾼 뒤 채우는지 다시 확인해야 한다.
- 수치 검사의 날짜 패턴이 "12.5시간"의 "5시"를 시각으로 오인했다(`(?!간)`로 수정). 단위나 패턴을 바꾸면 이런 오인을 함께 본다.
- 이 사건에서 상위 지역 대부분은 기록이 끝날 때까지 침수가 남는다(서울 전역 실행에서 상위 5곳 모두 censored). 지속 시간 값만으로 순위를 비교하면 안 되고, "이상" 표기와 잔존 비율을 함께 보여야 한다.
- `강남역 주변` 실행(`2c143583...`)은 34개 동만 포함한다. 서울 단위 질문은 `00068f34...` 실행으로 확인한다.
- 오른쪽 패널(약 360px) 표는 3열을 넘으면 줄바꿈이 심해진다. 전체 열은 넓은 결과 화면에서만 보인다.
- 넓은 화면의 SVG 차트는 viewBox 400 기준이라 폭이 커지면 글자도 커진다. 차트 칸 폭을 520px 안팎으로 제한한다.
- 표와 막대 차트가 같은 값이면 하나만 둔다. 관계(산점도)와 시간 변화(시계열)만 차트로 남긴다.
- 사용자는 근거 ID, Solar 요청 횟수, 단계 로그를 원하지 않는다. 진행 중에는 "질문을 분석으로 옮기는 중"처럼 한 줄만 보인다.
- Bash heredoc 안의 Python 문자열에서 `\\n`, `\\s`가 의도와 다르게 바뀐 적이 있다. 정규식이나 이스케이프가 들어간 편집은 파일 편집 도구나 별도 스크립트 파일로 한다.

## 주의

- Impeccable 스킬은 설치 때 Snyk가 Critical Risk로 표시해 바이너리 스크립트를 실행하지 않고 문서(distill, craft-floor)만 참고했다. Taste Skill은 랜딩 페이지용 규칙이 대부분이라 타이포와 정렬 원칙만 참고한다.
- 다시잇다(RE_CONNECT) 디자인 레퍼런스는 쓰지 않는다. 기존 색상, 지도 스타일, 오른쪽 조작 구조, AI 무지개 그라데이션은 유지한다.
- `.env`의 API 키 값은 어디에도 쓰지 않는다.
