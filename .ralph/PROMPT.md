# 독립 Ralph 개발 라운드

AGENTS.md, docs/DEVELOPMENT_SPEC.md와 .ralph/GOAL.md, STATE.md를 읽는다. 최종 개발 명세가 이전 지침보다 우선한다.

남은 작업 중 가장 중요한 것을 실제 코드로 구현한다. 기능이 작동하는지 확인하는 데 필요한 검사만 한다. 이미 작동하는 기능을 반복 검증하거나 증빙 자료, 새 검증 스크립트, 반복 벤치마크를 만들지 않는다. 물리 모델, 연구 질문, 핵심 알고리즘, 데이터셋을 바꿔야 하는 문제는 BLOCKED로 보고한다.

WSL은 ~/.venvs/antiflood를 사용하고 명령은 저장소 루트에서 실행한다. 8000 포트의 기존 계산은 중단하지 않는다. 원본과 저장 결과를 보존한다.

GOAL, PROMPT, 컨트롤러, AGENTS, .gitignore, 개발 명세는 보호 파일이다. STATE와 HISTORY는 컨트롤러가 기록한다. Git 커밋, 푸시, 브랜치 전환, 배포는 하지 않는다.

최종 JSON은 status(CONTINUE/DONE/BLOCKED/FAILED), summary, changed_files(상대 경로), verification, failure_reason 필드를 쓴다. CONTINUE와 DONE의 failure_reason은 빈 문자열이다. BLOCKED와 FAILED일 때만 실제 중단 원인을 기록한다.
