# 제목 없는 문서

## 문서 정보

- 파일 이름: `sample_paper.pdf`
- 전체 페이지 수: 2
- 추출된 노드 수: 6
- 추출된 관계 수: 5

## 요약

요약이 아직 없습니다.

## 문서 섹션

| 섹션 제목 | 시작 페이지 |
| --- | --- |
| Overview | 1 |
| 1. Introduction | 1 |
| 2. Method | 1 |
| 3. Evaluation | 2 |
| 4. Limitations | 2 |
| 5. Conclusion | 2 |

## 핵심 개념

- **Overview**: Local Knowledge Graphs for Technical Documents (근거 페이지: 1)
- **1. Introduction**: Retrieval-augmented generation often fails when answers span multiple chunks of a long technical paper. Flat chunking breaks the link between a method descripti (근거 페이지: 1)
- **2. Method**: The pipeline parses PDF layout blocks and extracts triples in JSON format with three relation types: concept, claim, and limitation. A lightweight model labels  (근거 페이지: 1)

## 주장

- **3. Evaluation**: On a 120-paper benchmark the graph improves multi-hop reasoning accuracy by 18 percent over plain chunk retrieval. Median query latency stays under 90 milliseco (근거 페이지: 2)
- **5. Conclusion**: A local SQLite-backed graph makes technical document retrieval both private and structurally aware at practical latency. (근거 페이지: 2)

## 한계점

- **4. Limitations**: Scanned PDFs still require OCR before extraction can start, and entity normalization remains difficult when the same concept appears with different abbreviation (근거 페이지: 2)

## 관계 목록

| 출발 항목 | 관계 | 도착 항목 | 설명 | 근거 페이지 |
| --- | --- | --- | --- | --- |
| 없음 | supports | 없음 | Overview에서 1. Introduction로 이어지는 흐름 | 1 |
| 없음 | supports | 없음 | 1. Introduction에서 2. Method로 이어지는 흐름 | 1 |
| 없음 | supports | 없음 | 2. Method에서 3. Evaluation로 이어지는 흐름 | 2 |
| 없음 | limits | 없음 | 3. Evaluation에서 4. Limitations로 이어지는 흐름 | 2 |
| 없음 | supports | 없음 | 4. Limitations에서 5. Conclusion로 이어지는 흐름 | 2 |
