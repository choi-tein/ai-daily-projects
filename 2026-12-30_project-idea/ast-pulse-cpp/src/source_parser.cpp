// 소스 파일을 한 줄씩 읽으면서 심볼 정의와 호출 관계를 만들어내는 파서 구현이다.
// 외부 라이브러리 없이 표준 라이브러리만 사용하고, 문법이 조금 어색해도
// 분석을 중간에 멈추지 않는 느슨한 휴리스틱 방식을 택한다.
// 이 파일의 목적은 정확한 컴파일 수준 해석이 아니라 호출 그래프의 재료 모으기다.

#include "source_parser.hpp"

#include <cctype>
#include <filesystem>
#include <fstream>
#include <string>
#include <unordered_set>
#include <utility>
#include <vector>

namespace ast_pulse {
namespace {

// std::string::npos 와 섞이지 않도록 파싱 실패를 나타내는 값 separately 정의한다.
constexpr std::size_t no_position = static_cast<std::size_t>(-1);

// 정의된 심볼을 갖지 않는 최상위 코드를 부를 때 쓰는 이름.
constexpr const char* global_scope_symbol = "<global>";

// ---------------------------------------------------------------------------
// 문자와 식별자를 다루는 공통 도구
// ---------------------------------------------------------------------------

char convert_to_lower_case(char character)
{
    // std::tolower 는 부호 없는 문자를 받아야 동작이 명확해지므로 먼저 변환한다.
    return static_cast<char>(std::tolower(static_cast<unsigned char>(character)));
}

std::string convert_to_lower_case(std::string text)
{
    for (char& character : text) {
        character = convert_to_lower_case(character);
    }
    return text;
}

bool is_space_character(char character)
{
    return character == ' ' || character == '\t' || character == '\r'
        || character == '\f' || character == '\v';
}

bool is_identifier_start_character(char character)
{
    const unsigned char unsigned_character = static_cast<unsigned char>(character);
    return std::isalpha(unsigned_character) != 0 || character == '_';
}

bool is_identifier_character(char character)
{
    const unsigned char unsigned_character = static_cast<unsigned char>(character);
    return std::isalnum(unsigned_character) != 0 || character == '_';
}

std::string trim_surrounding_spaces(const std::string& text)
{
    std::size_t first_position = 0;
    while (first_position < text.size() && is_space_character(text[first_position])) {
        ++first_position;
    }
    std::size_t last_position = text.size();
    while (last_position > first_position && is_space_character(text[last_position - 1])) {
        --last_position;
    }
    return text.substr(first_position, last_position - first_position);
}

void skip_space_characters(const std::string& text, std::size_t& cursor)
{
    while (cursor < text.size() && is_space_character(text[cursor])) {
        ++cursor;
    }
}

// 키워드는 반드시 독립된 단어여야 하므로 뒤 문자가 식별자 문자가 아닌지까지 확인한다.
// 그래야 "classifier" 같은 이름에서 "class" 를 오해하지 않는다.
bool read_keyword_at(const std::string& text, const std::string& keyword, std::size_t& cursor)
{
    if (keyword.empty() || cursor + keyword.size() > text.size()) {
        return false;
    }
    if (text.compare(cursor, keyword.size(), keyword) != 0) {
        return false;
    }
    const std::size_t keyword_end = cursor + keyword.size();
    if (keyword_end < text.size() && is_identifier_character(text[keyword_end])) {
        return false;
    }
    cursor = keyword_end;
    return true;
}

std::string read_identifier_at(const std::string& text, std::size_t& cursor)
{
    if (cursor >= text.size() || !is_identifier_start_character(text[cursor])) {
        return std::string();
    }
    const std::size_t identifier_start = cursor;
    while (cursor < text.size() && is_identifier_character(text[cursor])) {
        ++cursor;
    }
    return text.substr(identifier_start, cursor - identifier_start);
}

std::size_t find_matching_closing_paren(const std::string& text, std::size_t opening_paren)
{
    // 중첩된 괄호를 세기 때문에 기본값 인자 같은 complicated 형태도 안전하게 지나간다.
    int nesting_count = 0;
    for (std::size_t cursor = opening_paren; cursor < text.size(); ++cursor) {
        if (text[cursor] == '(') {
            ++nesting_count;
        } else if (text[cursor] == ')') {
            --nesting_count;
            if (nesting_count == 0) {
                return cursor;
            }
        }
    }
    return no_position;
}

// 따옴표로 begun 된 문자열이나 문자 리터럴의 끝 위치를 돌려준다.
// 안의 내용은 주석처럼 취급해서 제거해야 "if (" 같은 가짜 호출이 생기지 않는다.
std::size_t find_end_of_quoted_literal(const std::string& text, std::size_t quote_position)
{
    const char quote_character = text[quote_position];
    std::size_t cursor = quote_position + 1;
    while (cursor < text.size()) {
        if (text[cursor] == '\\') {
            cursor += 2;  // 역슬래시 뒤 문자는 따옴표를 끝내지 않는다.
            continue;
        }
        if (text[cursor] == quote_character) {
            return cursor + 1;
        }
        ++cursor;
    }
    // 줄이 끝나도 따옴표가 닫히지 않았다면 닫힌 것으로 보고 다음 줄부터 다시 시작한다.
    return text.size();
}

// ---------------------------------------------------------------------------
// 언어별 키워드 표
// ---------------------------------------------------------------------------

// 호출 후보에서 빼야 하는 단어. 호출은 아니지만 괄호가 따라오는 제어 단어들을 모았다.
const std::unordered_set<std::string> python_keyword_set = {
    "if", "elif", "else", "for", "while", "return", "with", "assert", "yield",
    "except", "lambda", "def", "class", "and", "or", "not", "in", "is",
    "try", "finally", "raise", "pass", "break", "continue", "import", "from",
    "as", "global", "nonlocal", "del", "await", "async", "match", "case",
    "None", "True", "False"
};

// print 는 키워드가 아니라 진짜 함수이므로 표에 넣지 않는다.
const std::unordered_set<std::string> cpp_keyword_set = {
    "if", "for", "while", "switch", "catch", "else", "do", "return", "case",
    "default", "goto", "try", "throw", "new", "delete", "sizeof", "alignof",
    "typeid", "decltype", "static_assert", "noexcept", "co_await", "co_return",
    "co_yield", "operator", "template", "typename", "class", "struct", "union",
    "enum", "namespace", "using", "typedef", "explicit", "virtual", "friend",
    "static_cast", "dynamic_cast", "const_cast", "reinterpret_cast",
    "and", "or", "not", "concept", "requires"
};

// ---------------------------------------------------------------------------
// 주석과 문자열 걷어내기
// ---------------------------------------------------------------------------

std::string strip_cpp_noise_from_line(const std::string& raw_line, bool& is_inside_block_comment)
{
    // 블록 주석이 여러 줄에 걸쳐 이어질 수 있으므로 상태를 줄 밖에서 계속 들고 다닌다.
    std::string cleaned_text;
    cleaned_text.reserve(raw_line.size());

    std::size_t cursor = 0;
    while (cursor < raw_line.size()) {
        const char current_character = raw_line[cursor];
        const char following_character = (cursor + 1 < raw_line.size()) ? raw_line[cursor + 1] : '\0';

        if (is_inside_block_comment) {
            if (current_character == '*' && following_character == '/') {
                is_inside_block_comment = false;
                cursor += 2;
            } else {
                ++cursor;
            }
            continue;
        }
        if (current_character == '/' && following_character == '/') {
            break;  // 줄 끝까지 남는 글은 모두 주석이다.
        }
        if (current_character == '/' && following_character == '*') {
            is_inside_block_comment = true;
            cursor += 2;
            continue;
        }
        if (current_character == '"' || current_character == '\'') {
            cursor = find_end_of_quoted_literal(raw_line, cursor);
            continue;  // 리터럴 내용은 코드에 넣지 않는다.
        }
        cleaned_text.push_back(current_character);
        ++cursor;
    }
    return cleaned_text;
}

std::string strip_python_noise_from_line(const std::string& raw_line,
                                         bool& is_inside_triple_quote,
                                         std::string& active_triple_quote_marker)
{
    // 독스트링처럼 큰따옴표 세 개로 이어지는 문단은 한 줄이 끝나도 계속 주석이다.
    std::string cleaned_text;
    cleaned_text.reserve(raw_line.size());

    std::size_t cursor = 0;
    while (cursor < raw_line.size()) {
        if (is_inside_triple_quote) {
            const std::size_t marker_length = active_triple_quote_marker.size();
            if (cursor + marker_length <= raw_line.size()
                && raw_line.compare(cursor, marker_length, active_triple_quote_marker) == 0) {
                is_inside_triple_quote = false;
                active_triple_quote_marker.clear();
                cursor += marker_length;  // 닫히는 표기 뒤부터는 정상 코드다.
            } else {
                ++cursor;
            }
            continue;
        }
        if (raw_line.compare(cursor, 3, "\"\"\"") == 0) {
            is_inside_triple_quote = true;
            active_triple_quote_marker = "\"\"\"";
            cursor += 3;
            continue;
        }
        if (raw_line.compare(cursor, 3, "'''") == 0) {
            is_inside_triple_quote = true;
            active_triple_quote_marker = "'''";
            cursor += 3;
            continue;
        }
        if (raw_line[cursor] == '#') {
            break;  // 나머지 줄은 모두 주석
        }
        if (raw_line[cursor] == '"' || raw_line[cursor] == '\'') {
            cursor = find_end_of_quoted_literal(raw_line, cursor);
            continue;
        }
        cleaned_text.push_back(raw_line[cursor]);
        ++cursor;
    }
    return cleaned_text;
}

std::size_t count_python_indentation_width(const std::string& raw_line)
{
    // 탭은 칸 수로 환산해야 스페이스와 섞인 파일에서도 깊이가 어긋나지 않는다.
    std::size_t indentation_width = 0;
    for (char character : raw_line) {
        if (character == ' ') {
            indentation_width += 1;
        } else if (character == '\t') {
            indentation_width += 4;
        } else {
            break;
        }
    }
    return indentation_width;
}

int count_net_brace_change(const std::string& code_text)
{
    int brace_change = 0;
    for (char character : code_text) {
        if (character == '{') {
            ++brace_change;
        } else if (character == '}') {
            --brace_change;
        }
    }
    return brace_change;
}

// ---------------------------------------------------------------------------
// 결과 기록 도구
// ---------------------------------------------------------------------------

SymbolDefinition make_symbol_definition(const std::string& symbol_name,
                                        const std::string& symbol_kind,
                                        const std::string& language,
                                        const std::string& file_path,
                                        std::size_t line_number)
{
    SymbolDefinition symbol_definition;
    symbol_definition.symbol_name = symbol_name;
    symbol_definition.symbol_kind = symbol_kind;
    symbol_definition.language = language;
    symbol_definition.file_path = file_path;
    symbol_definition.line_number = line_number;
    return symbol_definition;
}

CallReference make_call_reference(const std::string& caller_symbol,
                                  const std::string& callee_symbol,
                                  const std::string& language,
                                  const std::string& file_path,
                                  std::size_t line_number)
{
    CallReference call_reference;
    call_reference.caller_symbol = caller_symbol;
    call_reference.callee_symbol = callee_symbol;
    call_reference.language = language;
    call_reference.file_path = file_path;
    call_reference.line_number = line_number;
    return call_reference;
}

// ---------------------------------------------------------------------------
// python 줄 처리
// ---------------------------------------------------------------------------

struct PythonScopeFrame {
    std::size_t indentation_width = 0;
    std::string symbol_name;
};

struct PythonLineState {
    std::vector<PythonScopeFrame> scope_frames;
    bool is_inside_triple_quote = false;
    std::string active_triple_quote_marker;
};

std::string find_python_caller_symbol(const PythonLineState& state)
{
    if (state.scope_frames.empty()) {
        return global_scope_symbol;
    }
    return state.scope_frames.back().symbol_name;
}

void append_python_calls(const std::string& code_text,
                         const std::string& definition_name,
                         const std::string& caller_symbol,
                         const std::string& language,
                         const std::string& file_path,
                         std::size_t line_number,
                         FileParseResult& parse_result)
{
    std::size_t cursor = 0;
    while (cursor < code_text.size()) {
        if (!is_identifier_start_character(code_text[cursor])) {
            ++cursor;
            continue;
        }
        const std::string candidate_name = read_identifier_at(code_text, cursor);

        // 식별자 바로 뒤(띄어쓰기는 건너뛴다)가 여는 괄호일 때만 호출로 본다.
        std::size_t probe_cursor = cursor;
        skip_space_characters(code_text, probe_cursor);
        if (probe_cursor >= code_text.size() || code_text[probe_cursor] != '(') {
            continue;
        }
        if (python_keyword_set.count(candidate_name) > 0) {
            continue;
        }
        if (candidate_name == definition_name) {
            continue;  // def 줄의 자기 이름은 호출이 아니다.
        }
        parse_result.calls.push_back(
            make_call_reference(caller_symbol, candidate_name, language, file_path, line_number));
    }
}

void consume_python_line(PythonLineState& state,
                         const std::string& raw_line,
                         std::size_t line_number,
                         const std::string& language,
                         const std::string& file_path,
                         FileParseResult& parse_result)
{
    const std::size_t indentation_width = count_python_indentation_width(raw_line);
    const std::string trimmed_code =
        trim_surrounding_spaces(strip_python_noise_from_line(
            raw_line, state.is_inside_triple_quote, state.active_triple_quote_marker));

    // 빈 줄이나 주석만 있는 줄은 범위 판단에 영향 주지 않게 그냥 넘어간다.
    if (trimmed_code.empty()) {
        return;
    }

    // 이 줄의 들여쓰기가 좁아지면 종료된 범위들을 정리해야 호출자가 정확해진다.
    while (!state.scope_frames.empty()
        && indentation_width <= state.scope_frames.back().indentation_width) {
        state.scope_frames.pop_back();
    }

    const std::string caller_symbol = find_python_caller_symbol(state);

    std::size_t class_cursor = 0;
    bool is_class_definition = read_keyword_at(trimmed_code, "class", class_cursor);
    std::size_t definition_cursor = is_class_definition ? class_cursor : 0;
    bool has_definition_keyword = is_class_definition;

    if (!has_definition_keyword) {
        // 'async def' 는 async 말을 먼저 넘겨야 def 를 만날 수 있다.
        std::size_t async_cursor = 0;
        if (read_keyword_at(trimmed_code, "async", async_cursor)) {
            skip_space_characters(trimmed_code, async_cursor);
            definition_cursor = async_cursor;
        }
        has_definition_keyword = read_keyword_at(trimmed_code, "def", definition_cursor);
    }

    std::string definition_name;
    if (has_definition_keyword) {
        skip_space_characters(trimmed_code, definition_cursor);
        definition_name = read_identifier_at(trimmed_code, definition_cursor);
    }

    if (!definition_name.empty()) {
        const std::string symbol_kind = is_class_definition ? "class" : "function";
        parse_result.definitions.push_back(
            make_symbol_definition(definition_name, symbol_kind, language, file_path, line_number));
        // 정의한 이름 자체를 이후 줄들의 호출자로 삼기 위해 범위에 넣는다.
        state.scope_frames.push_back(PythonScopeFrame{indentation_width, definition_name});
    }

    append_python_calls(trimmed_code, definition_name, caller_symbol, language, file_path,
                        line_number, parse_result);
}

// ---------------------------------------------------------------------------
// c++ 줄 처리
// ---------------------------------------------------------------------------

struct CppScopeFrame {
    std::string symbol_name;
    int brace_depth_before_body = 0;
};

struct CppLineState {
    std::vector<CppScopeFrame> scope_frames;
    int brace_depth = 0;
    bool is_inside_block_comment = false;
};

std::string find_cpp_caller_symbol(const CppLineState& state)
{
    if (state.scope_frames.empty()) {
        return global_scope_symbol;
    }
    return state.scope_frames.back().symbol_name;
}

// 여는 괄호 뒤에 남는 조각이 선언의 꼬리인지 판단한다.
// const, noexcept, override, final 처럼 이름 뒤에 붙는 말만 남아 있으면 몸통이
// 다음 줄에 열리는 정의일 수 있다고 본다.
bool is_cpp_signature_tail(const std::string& tail_text)
{
    if (tail_text.empty()) {
        return true;
    }
    if (tail_text[0] == ':') {
        return true;  // 생성자 초기화 목록이 같은 줄에서 이어진다.
    }
    std::size_t cursor = 0;
    while (true) {
        skip_space_characters(tail_text, cursor);
        if (cursor >= tail_text.size()) {
            break;
        }
        const std::string tail_word = read_identifier_at(tail_text, cursor);
        if (tail_word.empty()) {
            return false;
        }
        if (tail_word != "const" && tail_word != "volatile"
            && tail_word != "noexcept" && tail_word != "override" && tail_word != "final") {
            return false;
        }
    }
    return true;
}

bool try_read_cpp_function_definition(const std::string& code_text, std::string& definition_name)
{
    // 초기화 목록 줄 ': value_(value)' 은 정의가 아니므로 먼저 거른다.
    if (!code_text.empty() && code_text[0] == ':') {
        return false;
    }

    const std::size_t opening_paren = code_text.find('(');
    if (opening_paren == no_position) {
        return false;
    }

    // 여는 괄호 바로 앞의 식별자가 함수 이름이다.
    // 이렇게 읽으면 반환 타입이나 클래스 이름(Widget::name 에서의 Widget)이 자동으로 건너뛰어진다.
    std::size_t name_end = opening_paren;
    while (name_end > 0 && is_space_character(code_text[name_end - 1])) {
        --name_end;
    }
    std::size_t name_start = name_end;
    while (name_start > 0 && is_identifier_character(code_text[name_start - 1])) {
        --name_start;
    }
    if (name_start == name_end) {
        return false;  // 괄호 앞에 이름이 없다. 람다나 제어문일 가능성이 크다.
    }
    const std::string candidate_name = code_text.substr(name_start, name_end - name_start);
    if (cpp_keyword_set.count(candidate_name) > 0) {
        return false;  // if, for, switch 같은 제어 단어는 정의가 아니다.
    }

    const std::size_t closing_paren = find_matching_closing_paren(code_text, opening_paren);
    if (closing_paren == no_position) {
        return false;
    }

    const std::string tail_text = trim_surrounding_spaces(code_text.substr(closing_paren + 1));
    const std::size_t semicolon_position = tail_text.find(';');
    const std::size_t brace_position = tail_text.find('{');

    if (brace_position != no_position
        && (semicolon_position == no_position || brace_position < semicolon_position)) {
        definition_name = candidate_name;  // 같은 줄에서 몸통이 열린다.
        return true;
    }
    if (semicolon_position != no_position) {
        return false;  // 세미콜론으로 끝나는 선언이나 다른 문장이다.
    }
    if (!is_cpp_signature_tail(tail_text)) {
        return false;
    }
    definition_name = candidate_name;  // 몸통이 다음 줄에 열리는 정의다.
    return true;
}

bool try_read_cpp_type_definition(const std::string& code_text, std::string& definition_name)
{
    std::size_t cursor = 0;
    const bool has_class_keyword = read_keyword_at(code_text, "class", cursor);
    if (!has_class_keyword && !read_keyword_at(code_text, "struct", cursor)) {
        return false;
    }

    skip_space_characters(code_text, cursor);
    const std::string type_name = read_identifier_at(code_text, cursor);
    if (type_name.empty()) {
        return false;  // 익명 형은 이름이 없어서 그래프에 넣을 수 없다.
    }

    skip_space_characters(code_text, cursor);
    if (cursor < code_text.size() && code_text[cursor] == ';') {
        return false;  // 이름 뒤에 바로 세미콜론이면 전방 선언이므로 정의가 아니다.
    }
    if (cursor >= code_text.size()) {
        definition_name = type_name;  // 몸통이 다음 줄에 열린다.
        return true;
    }
    const char follower = code_text[cursor];
    if (follower == '{' || follower == ':' || follower == '<' || follower == '[') {
        definition_name = type_name;
        return true;
    }
    std::size_t final_cursor = cursor;
    if (read_keyword_at(code_text, "final", final_cursor)) {
        definition_name = type_name;
        return true;
    }
    // 이름 뒤에 다른 말이 오면 구성원 선언(예: 'struct Node* next;')일 가능성이 높다.
    return false;
}

void append_cpp_calls(const std::string& code_text,
                      const std::string& definition_name,
                      const std::string& caller_symbol,
                      const std::string& language,
                      const std::string& file_path,
                      std::size_t line_number,
                      FileParseResult& parse_result)
{
    std::size_t cursor = 0;
    while (cursor < code_text.size()) {
        if (!is_identifier_start_character(code_text[cursor])) {
            ++cursor;
            continue;
        }
        const std::string candidate_name = read_identifier_at(code_text, cursor);

        std::size_t probe_cursor = cursor;
        skip_space_characters(code_text, probe_cursor);
        if (probe_cursor >= code_text.size() || code_text[probe_cursor] != '(') {
            continue;
        }
        if (cpp_keyword_set.count(candidate_name) > 0) {
            continue;
        }
        if (candidate_name == definition_name) {
            continue;  // 정의 줄의 자기 이름은 호출이 아니다.
        }
        //receiver 이름은 붙이지 않고 함수 이름만 남긴다. 정의를 이름만 기록하므로
        //호출 쪽과 같은 이름 규칙을 써야 두 기록을 이어서 연결할 수 있기 때문이다.
        parse_result.calls.push_back(
            make_call_reference(caller_symbol, candidate_name, language, file_path, line_number));
    }
}

void consume_cpp_line(CppLineState& state,
                      const std::string& raw_line,
                      std::size_t line_number,
                      const std::string& language,
                      const std::string& file_path,
                      FileParseResult& parse_result)
{
    const std::string code_text = strip_cpp_noise_from_line(raw_line, state.is_inside_block_comment);
    const std::string trimmed_code = trim_surrounding_spaces(code_text);
    const int brace_change = count_net_brace_change(code_text);

    // 몸통을 지나쳐 버린 범위는 정리해야 다음 줄의 호출자가 어긋나지 않는다.
    while (!state.scope_frames.empty()
        && state.brace_depth <= state.scope_frames.back().brace_depth_before_body) {
        state.scope_frames.pop_back();
    }

    if (trimmed_code.empty()) {
        return;
    }

    // 전처리 지시어 줄은 정의나 호출과 무관하므로 분석 대상에서 뺀다.
    const bool is_preprocessor_line = (trimmed_code[0] == '#');

    std::string definition_name;
    if (!is_preprocessor_line) {
        if (try_read_cpp_type_definition(trimmed_code, definition_name)) {
            parse_result.definitions.push_back(
                make_symbol_definition(definition_name, "class", language, file_path, line_number));
        } else if (try_read_cpp_function_definition(trimmed_code, definition_name)) {
            parse_result.definitions.push_back(
                make_symbol_definition(definition_name, "function", language, file_path, line_number));
        }
    }

    if (!definition_name.empty()) {
        // 이 줄의 괄호를 세기 전의 깊이를 저장해야 닫히는 시점을 정확히 알 수 있다.
        state.scope_frames.push_back(CppScopeFrame{definition_name, state.brace_depth});
    }

    const std::string caller_symbol = find_cpp_caller_symbol(state);
    if (!is_preprocessor_line) {
        append_cpp_calls(trimmed_code, definition_name, caller_symbol, language, file_path,
                         line_number, parse_result);
    }

    state.brace_depth += brace_change;
}

}  // namespace

// ---------------------------------------------------------------------------
// 공개 함수
// ---------------------------------------------------------------------------

std::string detect_language(const std::string& file_path)
{
    // 확장자 대소문자가 섞여 있어도 같은 언어로 다루도록 소문자로 맞춰 비교한다.
    const std::string lower_case_extension =
        convert_to_lower_case(std::filesystem::path(file_path).extension().string());

    static const std::unordered_set<std::string> cpp_extension_set = {
        ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".hh", ".hxx"
    };
    if (cpp_extension_set.count(lower_case_extension) > 0) {
        return "cpp";
    }
    if (lower_case_extension == ".py") {
        return "python";
    }
    return "";
}

FileParseResult parse_source_file(const std::string& file_path)
{
    FileParseResult parse_result;
    parse_result.file_path = file_path;
    parse_result.language = detect_language(file_path);

    if (parse_result.language.empty()) {
        parse_result.has_error = true;
        parse_result.error_message = "확장자로 언어를 판별할 수 없어 분석하지 않습니다: " + file_path;
        return parse_result;
    }

    std::ifstream source_stream(file_path);
    if (!source_stream) {
        parse_result.has_error = true;
        parse_result.error_message = "소스 파일을 열 수 없습니다: " + file_path;
        return parse_result;
    }

    // 언어마다 줄 단위 상태(주석 진행, 범위 스택)가 다르므로 상태를 따로 만들어 유지한다.
    PythonLineState python_state;
    CppLineState cpp_state;

    std::string current_line;
    std::size_t line_number = 0;
    while (std::getline(source_stream, current_line)) {
        ++line_number;
        // 윈도우 줄바꿈이 남기는 캐리지 리턴은 코드 해석을 해치므로 먼저 제거한다.
        if (!current_line.empty() && current_line.back() == '\r') {
            current_line.pop_back();
        }
        if (parse_result.language == "python") {
            consume_python_line(python_state, current_line, line_number, parse_result.language,
                                file_path, parse_result);
        } else {
            consume_cpp_line(cpp_state, current_line, line_number, parse_result.language,
                             file_path, parse_result);
        }
    }

    return parse_result;
}

}  // namespace ast_pulse
