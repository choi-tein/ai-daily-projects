// hybrid_search/src/bm25_index.hpp
// BM25 기반 키워드 검색 인덱스의 선언부 헤더.
// 이 헤더는 "무엇을 제공하는가"만 정의하고, 실제 동작은 bm25_index.cpp 에 구현한다.

#pragma once

#include <cstddef>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace hybrid_search {

// ---------------------------------------------------------------------------
// tunable 상수
// 이름에 k_ 접두어를 붙여 "값이 바뀌지 않는 설정값"임을 한눈에 알 수 있게 한다.
// ---------------------------------------------------------------------------

// BM25 단어 빈도 포화 계수 k1.
// 왜 필요한가: 토큰이 많이 나타날수록 점수가 무한히 커지는 것을 막아,
// 일정 수준을 넘으면 점수 증가가 포화( saturate )되도록 만든다.
// 값이 클수록 "단어 빈도가 높음"을 크게 평가한다. 1.2~2.0 이 일반적이며 1.5 사용.
constexpr double kDefaultBm25K1 = 1.5;

// 문서 길이 정규화 계수 b.
// 왜 필요한가: 긴 문서는 단어가 우연히 많이 등장할 확률이 높으므로,
// 평균 길이 대비 문서 길이에 비례해 점수를 감점한다.
// 0 이면 길이 무시, 1 이면 길이 정규화 완전 적용. 균형점인 0.75 사용.
constexpr double kDefaultBm25B = 0.75;

// 검색 결과 기본 개수.
// 왜 필요한가: 호출자가 top_k 를 지정하지 않았을 때 반환할 개수를 정한다.
// 너무 많으면 노이즈, 너무 적으면 재현율이 떨어지므로 5 를 기본값으로 둔다.
constexpr std::size_t kDefaultTopK = 5;

//.snippet(발췌) 최대 길이(문자 수).
// 왜 필요한가: CLI/로그에 출력할 때는 한 줄을 너무 길게 보여 주면 가독성이
// 나빠지므로, 160자 수준으로 잘라 "핵심만" 보여 주기 위함이다.
constexpr std::size_t kMaxSnippetLength = 160;

// 인덱싱 대상 파일 최대 크기(바이트). 2MiB.
// 왜 필요한가: 매우 큰 파일(빌드 산출물, 로그, 바이너리)을 읽으면 메모리와
// 시간이 폭증한다. 메모리 사용 상한을 명시적으로 두기 위한 안전장치다.
constexpr std::size_t kMaxFileSizeBytes = 2 * 1024 * 1024;

// ---------------------------------------------------------------------------
// 자료 구조
// ---------------------------------------------------------------------------

// 인덱싱된 "한 줄" 정보. BM25의 문서 문서(=line) 단위로 저장한다.
struct DocumentLine {
    std::string file_path;      // 원본 파일 경로(검색 결과 표시용)
    std::size_t line_number = 0; // 파일 내 줄 번호(1부터 시작, 사용자에게 보여 주기 위함)
    std::string text;           // 원문 줄 텍스트(발췌 생성용)
    std::size_t token_count = 0; // 이 줄의 토큰 수(문서 길이 정규화에 사용)
};

// 도치역(인버티드 인덱스)의 원소: "어떤 문서에, 단어가 몇 번 나왔는지"
struct PostingEntry {
    std::size_t document_id = 0;     // documents_ 벡터의 인덱스
    std::size_t term_frequency = 0;  // 해당 문서에서의 단어 출현 횟수(TF)
};

// 검색 결과 1건. "파일 경로 + 줄 번호 + 발췌 + 점수"를 그대로 화면에 보여 준다.
struct SearchResult {
    std::string file_path;   //_hit_된 파일 경로
    std::size_t line_number = 0; // _hit_된 줄 번호
    std::string snippet;     // 잘라낸 요약 텍스트
    double score = 0.0;      // BM25 유사도 점수(클수록relatedness가 높음)
};

// search()의 반환값: 쿼리 정보와 결과 전체를 한 번에 전달한다.
struct SearchResponse {
    std::string query;                  // 원본 쿼리 문자열
    double elapsed_ms = 0.0;            // 검색 소요 시간(밀리초) - 성능 측정용
    std::size_t indexed_documents = 0;  // 인덱싱된 줄(문서) 총 개수
    std::vector<SearchResult> results;  // 점수 내림차순으로 정렬된 결과
};

// ---------------------------------------------------------------------------
// 헬퍼 함수 (구현은 bm25_index.cpp)
// ---------------------------------------------------------------------------

// 확장자가 인덱싱 대상(텍스트 파일)인지 판별한다.
// 입력: extension - ".cpp" 처럼 점이 포함된 소문자 확장자
// 출력: 인덱싱 가능하면 true, 아니면 false
bool is_supported_extension(const std::string& extension);

// 원문 텍스트를 소문자/숫자/언더스크림 외 제거 후 토큰으로 분리한다.
// 입력: raw_text - 원문 한 줄 또는 파일 전체
// 출력: 소문자로 정규화된 토큰 목록(순서 보존)
std::vector<std::string> tokenize_text(const std::string& raw_text);

// JSON 문자열로 안전하도록 특수문자(따옴표, 백슬래시, 개행 등)를 escape 한다.
// 입력: input_text - 원문 문자열
// 출력: JSON 리터럴 안에 넣어도 안전한 이스케이프 문자열
std::string escape_json_string(const std::string& input_text);

// 긴 줄을 잘라 읽기 쉬운 발췌(snippet)를 만든다.
// 입력: line_text - 원문 줄, max_length - 최대 길이(기본 kMaxSnippetLength)
// 출력: kMaxSnippetLength 이하로 자른 발췌 문자열
std::string make_snippet(const std::string& line_text, std::size_t max_length = kMaxSnippetLength);

// SearchResponse 를 JSON 텍스트로 변환한다.
// 입력: response - 직렬화할 검색 응답
// 출력: JSON 형식의 문자열(클라이언트로 그대로 전송 가능)
std::string format_search_response_json(const SearchResponse& response);

// ---------------------------------------------------------------------------
// Bm25Index
// ---------------------------------------------------------------------------

// BM25 검색 인덱스. 텍스트 줄 단위로 문서를 등록하고 키워드 검색을 수행한다.
class Bm25Index {
public:
    // 인덱스를 생성한다.
    // 입력: k1 - BM25 빈도 포화 계수(기본 kDefaultBm25K1)
    //       b  - BM25 문서 길이 정규화 계수(기본 kDefaultBm25B)
    explicit Bm25Index(double k1 = kDefaultBm25K1, double b = kDefaultBm25B);

    // root_directory_path 아래에서 지원 확장자 파일을 재귀로 훑어 인덱싱한다.
    // 입력: root_directory_path - 검색할 최상위 디렉터리 경로
    // 출력: 새로 인덱싱에 추가된 줄(문서) 개수
    std::size_t index_directory(const std::string& root_directory_path);

    // 한 줄을 문서로 등록하고 도치역/통계를 갱신한다.
    // 입력: file_path - 파일 경로, line_number - 줄 번호(1부터), line_text - 줄 원문
    // 출력: 없음
    void add_document_line(const std::string& file_path,
                           std::size_t line_number,
                           const std::string& line_text);

    // 쿼리 토큰에 대해 BM25 점수를 계산하고 상위 k건만 반환한다.
    // 입력: query_text - 검색어(공백 구분 단어), top_k - 반환할 최대 결과 수
    // 출력: 점수 내림차순 정렬된 SearchResponse
    SearchResponse search(const std::string& query_text, std::size_t top_k = kDefaultTopK) const;

    // 인덱싱된 총 줄(문서) 개수를 반환한다.
    std::size_t get_document_count() const;

    // 인덱싱에 참여한 파일 개수를 반환한다.
    std::size_t get_file_count() const;

private:
    // 단일 파일을 읽어 add_document_line 으로 등록한다.
    // 입력: file_path - 인덱싱할 파일 경로
    // 출력: 추가된 줄 개수(스킵된 경우 0)
    bool index_file(const std::string& file_path);

    double bm25_k1_;                                        // 빈도 포화 계수 k1
    double bm25_b_;                                         // 문서 길이 정규화 계수 b
    std::vector<DocumentLine> documents_;                   // 문서(줄) 저장소
    std::unordered_map<std::string, std::vector<PostingEntry>> inverted_index_; // 단어 -> 등재 목록
    std::unordered_set<std::string> indexed_files_;         // 이미 인덱싱한 파일(중복 방지)
    std::size_t total_token_count_ = 0;                     // 전체 토큰 수(평균 문서 길이 계산용)
};

}  // namespace hybrid_search