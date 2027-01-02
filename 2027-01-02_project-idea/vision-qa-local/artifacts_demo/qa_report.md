# 시나리오 '사내 대시보드 로그인 및 문서 검색 QA' 품질 보증 보고서

`/home/tein/ai-sandbox/2027-01-02_project-idea/vision-qa-local/scenarios/login_search_scenario.json` 시나리오를 `simulated_local` 드라이버로 http://127.0.0.1:37137 화면에서 실행한 결과를 정리했습니다.

## 1. 요약

표로 먼저 결과를 확인합니다.

항목 | 내용
--- | ---
시나리오 | 사내 대시보드 로그인 및 문서 검색 QA
드라이버 | simulated_local
대상 URL | http://127.0.0.1:37137
시나리오 파일 | `/home/tein/ai-sandbox/2027-01-02_project-idea/vision-qa-local/scenarios/login_search_scenario.json`
1차 실행 결과 | 실패 (1/2단계 성공)
자가 치유 후 재실행 결과 | 통과 (3/3단계 성공)
콘솔 에러 수 | 0건

- 선택자를 자동으로 고쳐 재실행한 단계 수: 1단계

## 2. 1차 실행 단계별 결과

처음 실행에서 각 단계가 어땠는지 정리한 표입니다.

단계 ID | 설명 | 사용 셀렉터 | 통과 여부 | 오류 및 아티팩트
--- | --- | --- | --- | ---
`step_1_login` | 관리자 아이디와 비밀번호를 입력하고 로그인 버튼 클릭 | `button[data-testid='login-submit-btn']` | 통과 | 스크린샷: artifacts_demo/pass1_step_1_login_ok.png
`step_2_search_document` | 검색창에 'CUDA 양자화'를 입력하고 검색 버튼 클릭 (깨진 구버전 셀렉터 포함) | `#legacy-search-btn-v1` | 실패 | 오류: 선택자 '#legacy-search-btn-v1' 에 해당하는 요소를 페이지 'http://127.0.0.1:37137' 에서 찾지 못했습니다. / 스크린샷: artifacts_demo/pass1_step_2_search_document_failed.png / 접근성 트리: artifacts_demo/pass1_step_2_search_document_a11y.json

## 3. 자가 치유 분석 및 대체 셀렉터 제안

총 1개의 대체 셀렉터를 제안했습니다.

### 추천 1. 단계 `step_2_search_document`

항목 | 내용
--- | ---
깨진 셀렉터 | `#legacy-search-btn-v1`
제안 셀렉터 | `button[data-testid='search-submit-btn']`
선택 전략 | data-testid
VLM 백엔드 | local_heuristic_fallback
신뢰도 | 95%
바로 적용 가능 여부 | 예
분석 근거 | 규칙 평가에서 '문서 검색을 실행하는 검색 버튼' 지시와 가장 잘 맞았다 (역할이 button + 의도 단어 검색, search, btn 일치 + 끊긴 선택자 조각 search, btn 일치).

- 맞춘 접근성 노드 식별자: `node-010`
- 캡처 스크린샷 경로: `artifacts_demo/pass1_step_2_search_document_failed.png`
- 접근성 트리 스냅샷 경로: `artifacts_demo/pass1_step_2_search_document_a11y.json`

## 4. 자가 치유 후 재실행 검증 결과

제안한 선택자로 다시 실행했을 때의 결과입니다.

단계 ID | 설명 | 사용 셀렉터 | 통과 여부 | 자동 수정 여부
--- | --- | --- | --- | ---
`step_1_login` | 관리자 아이디와 비밀번호를 입력하고 로그인 버튼 클릭 | `button[data-testid='login-submit-btn']` | 통과 | 아니오
`step_2_search_document` | 검색창에 'CUDA 양자화'를 입력하고 검색 버튼 클릭 (깨진 구버전 셀렉터 포함) | `button[data-testid='search-submit-btn']` | 통과 | 예
`step_3_verify_result` | 검색 결과 영역에 예상 문서 제목이 표시되는지 검증 | `[data-testid='search-result-panel']` | 통과 | 아니오

## 5. 제안 패치 Diff

아래 내용을 시나리오 파일에 적용하면 선택자 수정이 완성됩니다.

```diff
--- a/login_search_scenario.json
+++ b/login_search_scenario.json
@@ -20,7 +20,7 @@
       "description": "검색창에 'CUDA 양자화'를 입력하고 검색 버튼 클릭 (깨진 구버전 셀렉터 포함)",
       "action": "search_submit",
       "input_selector": "input[data-testid='search-query-input']",
-      "selector": "#legacy-search-btn-v1",
+      "selector": "button[data-testid='search-submit-btn']",
       "input_value": "CUDA 양자화",
       "target_intent": "문서 검색을 실행하는 검색 버튼",
       "expected_role": "button"
```
