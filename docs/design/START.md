# AntiFlood 화면 작업 안내

화면을 고치기 전에 루트의 AGENTS.md, docs/DEVELOPMENT_SPEC.md, docs/DEVELOPMENT_PRINCIPLES.md를 읽고, 이 폴더의 [DESIGN_SPEC.md](DESIGN_SPEC.md)와 실제 코드를 대조한다. 레퍼런스 출처와 기록 방법은 [REFERENCES.md](REFERENCES.md)에 있다. 다시잇다(RE_CONNECT)의 디자인은 가져오지 않는다.

## 작업 순서

1. `git status`로 기존 변경을 확인한다.
2. 개발 서버를 띄우고 저장된 실행과 저장한 AI 분석을 열어 바꿀 화면을 직접 조작한다. 서울 전역 비교 실행 `00068f3409834941b21e6d1b39ba826e`과 저장 분석(강우 종료 후 침수, CPU 스레드 비교)을 기준 화면으로 쓴다.
3. 같은 실행, 시각, 탭, 뷰포트(1440x900, 1024x768, 768x1024)에서 수정 전후를 캡처해 비교한다. 브라우저 화면은 `localStorage`의 `antiflood.ui.v1`에 `runId`, `frameId`, `mode`를 넣어 같은 상태로 연다.
4. 요소마다 제거, 통합, 필요할 때 표시, 항상 표시 순서로 판단한 뒤 표현 계층을 고친다.
5. 실제 렌더링 글꼴은 개발자 도구의 렌더링 글꼴 정보(CDP `CSS.getPlatformFontsForNode`)로 확인한다.
6. 바뀐 화면, 확인한 조작, 남은 결함을 짧게 보고한다. 자동 검사 점수로 완료를 주장하지 않는다.

## 디자인 스킬

Impeccable의 distill(불필요한 요소 제거)과 polish(마감 점검), 품질 기준(craft floor)을 적용한다. Taste Skill(design-taste-frontend)은 랜딩 페이지용 규칙이 대부분이라 제품 UI에 맞는 규칙만 쓴다. 한 가지 버튼, 링크, 반경 체계, 두 단계를 넘지 않는 중첩, 같은 정렬선, 포인터에 반응하는 버튼, 키보드 포커스가 그 규칙이다. Hero, 사진, 셰이더, 스크롤 연출, 섹션 높이 같은 랜딩 페이지 검사는 적용하지 않는다.

제3자 화면 캡처와 Helvetica 파일은 이용 조건을 확인하기 전에는 커밋하지 않는다(`.gitignore`).
