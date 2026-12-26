#include "bm25_index.hpp"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <stdexcept>

#include <cstddef>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace hybrid_search {
namespace {

// 색인/검색에서 지원하는 확장자 목록. 여기만 고치면 지원 형식이 쉽게 늘어나도록 모았다.
const std::vector<std::string>& supported_extension_list() {
    static const std::vector<std::string> kSupportedExtensions = {
        ".md",      ".markdown", ".txt",    ".cpp",  ".cc",    ".cxx",
        ".hpp",     ".h",        ".c",      ".py",   ".rs",    ".js",
        ".ts",      ".json",     ".yaml",   ".yml",  ".toml",  ".cmake"};
    return kSupportedExtensions;
}

// steady_clock 시작 시점부터 지금까지의 경과 밀리초를 계산한다.
// 성능 측정이 search 로직과 섞이지 않도록 별도 함수로 분리했다.
double elapsed_milliseconds(const std::chrono::steady_clock::time_point& start_time) {
    const auto end_time = std::chrono::steady_clock::now();
    return std::chrono::duration<double, std::milli>(end_time - start_time).count();
}

}  // namespace

bool is_supported_extension(const std::string& extension) {
    // "." 없이 넘어오는 경우(.md vs md)도 같은 기준으로 비교하기 위해 접두어를 맞춰준다.
    std::string normalized_extension;
    normalized_extension.reserve(extension.size() + 1);
    if (!extension.empty() && extension.front() != '.') {
        normalized_extension.push_back('.');
    }

    // ".MD", ".Cpp" 처럼 대소문자가 달라도Recognize 해야 하므로 소문자로 통일한다.
    for (const char raw_byte : extension) {
        const unsigned char current_byte = static_cast<unsigned char>(raw_byte);
        normalized_extension.push_back(static_cast<char>(std::tolower(current_byte)));
    }

    const std::vector<std::string>& candidates = supported_extension_list();
    return std::find(candidates.begin(), candidates.end(), normalized_extension) != candidates.end();
}

std::vector<std::string> tokenize_text(const std::string& raw_text) {
    std::vector<std::string> tokens;
    std::string current_token;

    for (const char raw_byte : raw_text) {
        // 음수 char 값이 std::isspace/ispunct 인자에 들어가지 않도록 항상 unsigned로 변환한다.
        const unsigned char current_byte = static_cast<unsigned char>(raw_byte);

        // 128 이상 바이트는 UTF-8 인코딩의 일부다. 계속 이어붙여야 한국어 단어가 깨지지 않는다.
        if (current_byte >= 128) {
            current_token.push_back(raw_byte);
            continue;
        }

        // 공백과 구두점은 단어 경계이므로 지금까지 모은 토큰을 확정한다.
        if (std::isspace(current_byte) != 0 || std::ispunct(current_byte) != 0) {
            if (!current_token.empty()) {
                tokens.push_back(current_token);
                current_token.clear();
            }
            continue;
        }

        // 알파벳/숫자는 소문자 통일 후 토큰에 추가한다(대소문자 차이를 검색에서 제거 위함).
        if (std::isalnum(current_byte) != 0) {
            current_token.push_back(static_cast<char>(std::tolower(current_byte)));
            continue;
        }

        // 나머지(제어문자 등)도 경계로 취급해 비정상 문자가 토큰에 섞이지 않게 한다.
        if (!current_token.empty()) {
            tokens.push_back(current_token);
            current_token.clear();
        }
    }

    // 마지막 문자가 구분자가 없으면 마지막 토큰이 아직 버퍼에 남아있다.
    if (!current_token.empty()) {
        tokens.push_back(current_token);
    }
    return tokens;
}

std::string escape_json_string(const std::string& input_text) {
    std::ostringstream escaped_stream;

    for (const char raw_byte : input_text) {
        const unsigned char current_byte = static_cast<unsigned char>(raw_byte);

        switch (current_byte) {
            case '"':
                escaped_stream << "\\\"";
                break;
            case '\\':
                escaped_stream << "\\\\";
                break;
            case '\b':
                escaped_stream << "\\b";
                break;
            case '\f':
                escaped_stream << "\\f";
                break;
            case '\n':
                escaped_stream << "\\n";
                break;
            case '\r':
                escaped_stream << "\\r";
                break;
            case '\t':
                escaped_stream << "\\t";
                break;
            default:
                // 0x20 미만 제어문자는 JSON 문자열에 그대로 넣을 수 없으므로 \u00xx 로 escapes.
                if (current_byte < 0x20) {
                    escaped_stream << "\\u00" << std::hex << std::setw(2) << std::setfill('0')
                                   << static_cast<int>(current_byte) << std::dec;
                } else {
                    // UTF-8 멀티바이트 바이트는 그대로 통과시켜야 원문이 보존된다.
                    escaped_stream << raw_byte;
                }
                break;
        }
    }

    return escaped_stream.str();
}

std::string make_snippet(const std::string& line_text, std::size_t max_length) {
    // 앞뒤 공백은 검색 결과 화면에서만 지저분해 보이므로 잘라낸다.
    std::size_t start_index = 0;
    std::size_t end_index = line_text.size();
    while (start_index < end_index &&
           std::isspace(static_cast<unsigned char>(line_text[start_index])) != 0) {
        ++start_index;
    }
    while (end_index > start_index &&
           std::isspace(static_cast<unsigned char>(line_text[end_index - 1])) != 0) {
        --end_index;
    }

    const std::string trimmed_text = line_text.substr(start_index, end_index - start_index);
    if (trimmed_text.size() <= max_length) {
        return trimmed_text;
    }

    const std::string truncation_marker = "...";
    // 표시 길이 안에 말줄임표가 들어가지 못하면 자를 여지가 없으므로 그냥 잘라서 반환한다.
    if (max_length <= truncation_marker.size()) {
        return trimmed_text.substr(0, max_length);
    }

    std::size_t keep_length = max_length - truncation_marker.size();
    // 잘라내는 첫 바이트가 UTF-8 continuation byte(10xxxxxx)면 문자 중간에서 끊은 것이다.
    // 문자 시작 바이트 앞까지 되돌려야 깨진 글자가snipped에 나오지 않는다.
    while (keep_length > 0 &&
           (static_cast<unsigned char>(trimmed_text[keep_length]) & 0xC0) == 0x80) {
        --keep_length;
    }

    return trimmed_text.substr(0, keep_length) + truncation_marker;
}

std::string format_search_response_json(const SearchResponse& response) {
    std::ostringstream json_stream;
    json_stream << std::fixed;

    json_stream << "{\"query\":\"" << escape_json_string(response.query) << "\""
                << ",\"elapsed_ms\":" << std::setprecision(3) << response.elapsed_ms
                << ",\"indexed_documents\":" << response.indexed_documents
                << ",\"results\":[";

    for (std::size_t result_index = 0; result_index < response.results.size(); ++result_index) {
        const SearchResult& result = response.results[result_index];
        // 배열 구분자는 요소 사이에 대해서만 필요하므로 인덱스로 판단한다.
        if (result_index > 0) {
            json_stream << ',';
        }
        json_stream << "{\"file_path\":\"" << escape_json_string(result.file_path) << "\""
                    << ",\"line_number\":" << result.line_number
                    << ",\"score\":" << std::setprecision(4) << result.score
                    << ",\"snippet\":\"" << escape_json_string(result.snippet) << "\"}";
    }

    json_stream << "]}";
    return json_stream.str();
}

Bm25Index::Bm25Index(double k1, double b) : bm25_k1_(k1), bm25_b_(b) {
    // k1이 음수면 점수 공식이 의미를 잃고, b가 0~1 밖이면 문서 길이 보정이 방향을 잃는다.
    if (k1 < 0.0) {
        throw std::invalid_argument("BM25 k1 값은 0 이상이어야 합니다.");
    }
    if (b < 0.0 || b > 1.0) {
        throw std::invalid_argument("BM25 b 값은 0.0 이상 1.0 이하여야 합니다.");
    }
}

void Bm25Index::add_document_line(const std::string& file_path,
                                 std::size_t line_number,
                                 const std::string& line_text) {
    const std::vector<std::string> tokens = tokenize_text(line_text);
    // 검색 단어로 남지 않는 줄(빈 줄, 기호만 있는 줄)은 색인에 넣어도 이득이 없다.
    if (tokens.empty()) {
        return;
    }

    // 문서 ID는 documents_ 벡터의 인덱스 그대로 사용해 별도 매핑표를 유지할 필요가 없게 한다.
    const std::size_t document_id = documents_.size();
    documents_.push_back(DocumentLine{file_path, line_number, line_text, tokens.size()});
    indexed_files_.insert(file_path);
    total_token_count_ += tokens.size();

    // 한 줄 안에서 단어 빈도를 먼저 집계해야 역색인에 동일 문서가 두 번 들어가지 않는다.
    std::unordered_map<std::string, std::size_t> term_frequency_by_term;
    for (const std::string& token : tokens) {
        ++term_frequency_by_term[token];
    }

    for (const auto& term_entry : term_frequency_by_term) {
        inverted_index_[term_entry.first].push_back(PostingEntry{document_id, term_frequency_by_term.at(term_entry.first)});
    }
}

bool Bm25Index::index_file(const std::string& file_path) {
    std::error_code status_error;
    const std::filesystem::file_status file_status =
        std::filesystem::status(file_path, status_error);
    // 접근 거부, 깨진 심볼릭 링크 등으로 상태 조회가 실패하면 조용히 건너뛴다.
    if (status_error) {
        return false;
    }
    // 디렉토리나 special file은 줄 단위 색인 대상이 아니므로 regular file만 허용한다.
    if (!std::filesystem::exists(file_status) || !std::filesystem::is_regular_file(file_status)) {
        return false;
    }

    std::error_code size_error;
    const auto file_size = std::filesystem::file_size(file_path, size_error);
    if (size_error) {
        return false;
    }
    // 비정상적으로 큰 파일은 메모리를 과도하게 점유하므로 색인에서 제외한다.
    if (file_size > kMaxFileSizeBytes) {
        return false;
    }

    std::ifstream input_stream(file_path);
    if (!input_stream.is_open()) {
        return false;
    }

    std::string line_text;
    std::size_t line_number = 0;
    // getline은 개행 문자를 제거하므로 줄 본문에 \n이 남지 않는다.
    while (std::getline(input_stream, line_text)) {
        ++line_number;  // 사람이 읽는 줄번호는 0이 아니라 1부터 시작해야 한다.
        add_document_line(file_path, line_number, line_text);
    }
    return true;
}

std::size_t Bm25Index::index_directory(const std::string& root_directory_path) {
    std::error_code path_error;
    if (!std::filesystem::exists(root_directory_path, path_error) || path_error) {
        throw std::runtime_error("경로를 찾을 수 없습니다: " + root_directory_path);
    }
    if (!std::filesystem::is_directory(root_directory_path, path_error)) {
        throw std::runtime_error("디렉토리가 아닙니다: " + root_directory_path);
    }

    // 권한 없는 하위 디렉토리는 예외 대신 건너뛰어야 색인 전체가 중단되지 않는다.
    std::filesystem::recursive_directory_iterator directory_iterator(
        root_directory_path,
        std::filesystem::directory_options::skip_permission_denied,
        path_error);
    if (path_error) {
        throw std::runtime_error("디렉토리를 열 수 없습니다: " + root_directory_path);
    }

    for (; directory_iterator != std::filesystem::recursive_directory_iterator();
         directory_iterator.increment(path_error)) {
        // 순회 도중 접근 오류가 났다면 현재까지의 결과로 종료하는 편이사용자 경험에 낫다.
        if (path_error) {
            break;
        }

        const std::filesystem::path current_path = directory_iterator->path();
        const std::string entry_name = current_path.filename().string();

        std::error_code entry_error;
        if (directory_iterator->is_directory(entry_error)) {
            // "." 같은 루트 표기는 유지하고, 그 외 숨김 디렉토리(.git, .venv)는 노이즈가 커서 제외한다.
            const bool is_hidden_directory = entry_name.size() > 1 && entry_name.front() == '.';
            if (is_hidden_directory || entry_name == "build") {
                // 하위를 explored하지 않도록 표시해야 불필요한 순회가 발생하지 않는다.
                directory_iterator.disable_recursion_pending();
                continue;
            }
        }

        if (!directory_iterator->is_regular_file(entry_error)) {
            continue;
        }
        if (!is_supported_extension(current_path.extension().string())) {
            continue;
        }

        index_file(current_path.string());
    }

    return documents_.size();
}

SearchResponse Bm25Index::search(const std::string& query_text, std::size_t top_k) const {
    // 검색 소요 시간을 응답에 담아야 CLI/서버 모두에서 성능을 확인할 수 있다.
    const auto start_time = std::chrono::steady_clock::now();

    SearchResponse response;
    response.query = query_text;
    response.indexed_documents = documents_.size();

    // 같은 단어가 쿼리에 반복되면 점수가 부풀어 오르므로 순서를 유지하며 중복을 제거한다.
    std::vector<std::string> unique_query_tokens;
    std::unordered_set<std::string> already_seen_tokens;
    for (const std::string& query_token : tokenize_text(query_text)) {
        if (already_seen_tokens.insert(query_token).second) {
            unique_query_tokens.push_back(query_token);
        }
    }

    // 색인이 비어 있거나 검색어/요청 결과가 없으면 빈 결과로 즉시 반환한다.
    if (documents_.empty() || unique_query_tokens.empty() || top_k == 0) {
        response.elapsed_ms = elapsed_milliseconds(start_time);
        return response;
    }

    const double average_document_length =
        static_cast<double>(total_token_count_) / static_cast<double>(documents_.size());

    // 문서별 누적 점수를 모은 뒤 한 번에 정렬하면 후보 선별이 단순해진다.
    std::unordered_map<std::size_t, double> score_by_document;
    for (const std::string& query_token : unique_query_tokens) {
        const auto term_entry = inverted_index_.find(query_token);
        // 색인에 없는 단어는 어떤 문서에도 점수를 기여하지 않는다.
        if (term_entry == inverted_index_.end()) {
            continue;
        }

        const double document_frequency = static_cast<double>(term_entry->second.size());
        // IDF: 드물게 나타나는 단어가 변별력이 크므로 log 스케일로 가중치를 준다.
        const double inverse_document_frequency = std::log(
            (static_cast<double>(documents_.size()) - document_frequency + 0.5) /
                (document_frequency + 0.5) +
            1.0);

        for (const PostingEntry& posting : term_entry->second) {
            const double document_token_frequency = static_cast<double>(posting.term_frequency);
            const double document_length =
                static_cast<double>(documents_[posting.document_id].token_count);
            const double length_ratio = document_length / average_document_length;

            // BM25: 단어 빈도 포화 + 문서 길이 정규화 점수 공식.
            const double score = inverse_document_frequency *
                                 (document_token_frequency * (bm25_k1_ + 1.0)) /
                                 (document_token_frequency + bm25_k1_ * (1.0 - bm25_b_ + bm25_b_ * length_ratio));
            score_by_document[posting.document_id] += score;
        }
    }

    std::vector<std::pair<std::size_t, double>> candidates(score_by_document.begin(),
                                                           score_by_document.end());
    // 점수 내림차순, 동점이면 파일 경로와 줄번호 순으로 정렬해야 결과가 항상 동일하게 나온다.
    std::sort(candidates.begin(), candidates.end(),
              [this](const std::pair<std::size_t, double>& left_candidate,
                     const std::pair<std::size_t, double>& right_candidate) {
                  if (left_candidate.second != right_candidate.second) {
                      return left_candidate.second > right_candidate.second;
                  }
                  const DocumentLine& left_line = documents_[left_candidate.first];
                  const DocumentLine& right_line = documents_[right_candidate.first];
                  if (left_line.file_path != right_line.file_path) {
                      return left_line.file_path < right_line.file_path;
                  }
                  return left_line.line_number < right_line.line_number;
              });

    const std::size_t result_count = std::min(top_k, candidates.size());
    response.results.reserve(result_count);
    for (std::size_t rank_index = 0; rank_index < result_count; ++rank_index) {
        const DocumentLine& matched_line = documents_[candidates[rank_index].first];

        SearchResult search_result;
        search_result.file_path = matched_line.file_path;
        search_result.line_number = matched_line.line_number;
        search_result.score = candidates[rank_index].second;
        // 화면 표시용이므로snipped 길이를 제한해 로그가 чита하게 유지한다.
        search_result.snippet = make_snippet(matched_line.text, kMaxSnippetLength);
        response.results.push_back(std::move(search_result));
    }

    response.elapsed_ms = elapsed_milliseconds(start_time);
    return response;
}

std::size_t Bm25Index::get_document_count() const {
    // 색인된 줄(문서) 개수. CLI 요약 출력에서 바로 사용할 수 있다.
    return documents_.size();
}

std::size_t Bm25Index::get_file_count() const {
    // 같은 파일의 여러 줄은 파일 하나로 집계해야 커버리지를 정확히 보여준다.
    return indexed_files_.size();
}

}  // namespace hybrid_search
