// src/code_indexer.cpp
// 소스 트리 스캔과 심볼/호출 그래프 구축을 담당하는 구현 파일.
// 외부 의존성 없이 표준 라이브러리만 사용한다.

#include "code_indexer.hpp"

#include "source_parser.hpp"

#include <algorithm>
#include <atomic>
#include <cstddef>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <thread>
#include <unordered_map>
#include <vector>

namespace ast_pulse
{
namespace
{
    // 스캔에서 제외할 디렉터리 이름 목록.
    // 버전 관리 메타데이터, 편집기 설정, 빌드 산출물, 의존성 폴더, 가상환경 폴더가
    // 섞여 있으면 실제 소스 Exploration 비용만 커지고 결과도 오염되므로 미리 걸러낸다.
    bool should_skip_directory(const std::string& directory_name)
    {
        static const std::vector<std::string> skipped_names = {
            ".git", ".hg", ".svn", ".vscode", ".idea", ".cache",
            "build", "dist", "out", "target",
            "__pycache__", "node_modules", "venv", ".venv"
        };

        // 점으로 시작하는 이름은 대개 숨김 디렉터리이므로 예외적으로 취급한다.
        if (!directory_name.empty() && directory_name.front() == '.')
        {
            return true;
        }

        return std::find(skipped_names.begin(), skipped_names.end(), directory_name) != skipped_names.end();
    }

    // 문자열 하나를 JSON 리터럴에 안전하게 넣기 위한escape 처리.
    // 역슬래시와 따옴표를 못 다루면 출력 파일 전체가 깨지고,
    // 개행이나 제어문자가 들어가면 한 줄 단위 파싱 도구가 잘못된 결과를 낸다.
    std::string escape_json_string(const std::string& text)
    {
        std::string escaped;
        escaped.reserve(text.size() + 8);

        for (const char raw_character : text)
        {
            const unsigned char current = static_cast<unsigned char>(raw_character);

            switch (current)
            {
            case '\\':
                escaped += "\\\\";
                break;
            case '"':
                escaped += "\\\"";
                break;
            case '\n':
                escaped += "\\n";
                break;
            case '\r':
                escaped += "\\r";
                break;
            case '\t':
                escaped += "\\t";
                break;
            default:
                // 0x20 미만의 제어문자는 \u00XX 형태로 치환해 JSON 규칙을 지킨다.
                if (current < 0x20U)
                {
                    static const char* hexadecimal_digits = "0123456789abcdef";
                    escaped += "\\u00";
                    escaped += hexadecimal_digits[(current >> 4U) & 0x0FU];
                    escaped += hexadecimal_digits[current & 0x0FU];
                }
                else
                {
                    escaped += static_cast<char>(current);
                }
                break;
            }
        }

        return escaped;
    }

    void write_definition_json(std::ostream& output_stream, const SymbolDefinition& definition, const std::string& indent)
    {
        output_stream << indent << "{\n";
        output_stream << indent << "  \"symbol_name\": \"" << escape_json_string(definition.symbol_name) << "\",\n";
        output_stream << indent << "  \"symbol_kind\": \"" << escape_json_string(definition.symbol_kind) << "\",\n";
        output_stream << indent << "  \"language\": \"" << escape_json_string(definition.language) << "\",\n";
        output_stream << indent << "  \"file_path\": \"" << escape_json_string(definition.file_path) << "\",\n";
        output_stream << indent << "  \"line_number\": " << definition.line_number << "\n";
        output_stream << indent << "}";
    }

    void write_call_json(std::ostream& output_stream, const CallReference& call_reference, const std::string& indent)
    {
        output_stream << indent << "{\n";
        output_stream << indent << "  \"caller_symbol\": \"" << escape_json_string(call_reference.caller_symbol) << "\",\n";
        output_stream << indent << "  \"callee_symbol\": \"" << escape_json_string(call_reference.callee_symbol) << "\",\n";
        output_stream << indent << "  \"language\": \"" << escape_json_string(call_reference.language) << "\",\n";
        output_stream << indent << "  \"file_path\": \"" << escape_json_string(call_reference.file_path) << "\",\n";
        output_stream << indent << "  \"line_number\": " << call_reference.line_number << "\n";
        output_stream << indent << "}";
    }
} // namespace

std::vector<std::string> collect_source_files(const std::string& root_directory)
{
    std::vector<std::string> collected_files;
    std::error_code directory_error_code;

    const std::filesystem::path root_path(root_directory);
    if (!std::filesystem::exists(root_path, directory_error_code))
    {
        // 루트가 없거나 접근할 수 없으면 빈 목록을 반환해 호출부가 흐름을 이어가게 한다.
        return collected_files;
    }

    std::filesystem::recursive_directory_iterator iterator(
        root_path,
        std::filesystem::directory_options::skip_permission_denied,
        directory_error_code);
    if (directory_error_code)
    {
        return collected_files;
    }

    const std::filesystem::recursive_directory_iterator end_iterator;

    while (iterator != end_iterator)
    {
        const std::filesystem::directory_entry& entry = *iterator;
        std::error_code entry_error_code;

        if (entry_error_code)
        {
            iterator.increment(entry_error_code);
            continue;
        }

        if (entry.is_directory(entry_error_code))
        {
            if (entry_error_code || should_skip_directory(entry.path().filename().string()))
            {
                // 더 들어가지 않고 다음 형제로 바로 이동한다.
                iterator.disable_recursion_pending();
            }
            iterator.increment(entry_error_code);
            continue;
        }

        // 정규 파일만 대상으로 삼는다: 파이프, 소켓, 심볼릭 링크 Especial한 경우는 무시한다.
        if (entry.is_regular_file(entry_error_code) && !entry_error_code)
        {
            const std::string file_path_text = entry.path().string();
            if (!detect_language(file_path_text).empty())
            {
                collected_files.push_back(file_path_text);
            }
        }

        iterator.increment(entry_error_code);
        if (entry_error_code)
        {
            // 개별 항목 실패는 전체 스캔을 중단시킬 이유가 없으므로 그냥 넘어간다.
            continue;
        }
    }

    // 파일시스템 열거 순서는platform마다 다르므로 정렬해 결정적인 결과를 만든다.
    std::sort(collected_files.begin(), collected_files.end());
    collected_files.erase(
        std::unique(collected_files.begin(), collected_files.end()),
        collected_files.end());

    return collected_files;
}

CodeGraph build_code_graph(const std::vector<std::string>& file_paths, std::size_t thread_count)
{
    CodeGraph code_graph;

    const std::size_t total_file_count = file_paths.size();
    if (total_file_count == 0)
    {
        return code_graph;
    }

    // 요청 스레드 수가 0이면 순차 처리를 의미하는 1로 간주한다.
    std::size_t requested_worker_count = (thread_count == 0) ? 1 : thread_count;
    if (requested_worker_count > total_file_count)
    {
        //ไฟล์보다 많은 스레드는 의미가 없으므로 개수를 맞춘다.
        requested_worker_count = total_file_count;
    }
    if (requested_worker_count == 0)
    {
        requested_worker_count = 1;
    }

    // 각 스레드가 자기 담당 결과를 고정 슬롯에 기록하므로 병합 중뮤텍스가 필요 없다.
    std::vector<FileParseResult> parse_results(total_file_count);

    std::atomic<std::size_t> next_index(0);

    auto process_remaining_files = [&]()
    {
        for (;;)
        {
            const std::size_t current_index = next_index.fetch_add(1, std::memory_order_relaxed);
            if (current_index >= total_file_count)
            {
                break;
            }
            parse_results[current_index] = parse_source_file(file_paths[current_index]);
        }
    };

    std::vector<std::thread> worker_threads;
    worker_threads.reserve(requested_worker_count);

    try
    {
        for (std::size_t worker_number = 0; worker_number < requested_worker_count; ++worker_number)
        {
            worker_threads.emplace_back(process_remaining_files);
        }
    }
    catch (const std::system_error&)
    {
        // 스레드 생성이 실패해도 전체 분석을 포기하지 않고 남은 파일을 현재 스레드에서 처리한다.
    }

    for (std::thread& worker_thread : worker_threads)
    {
        worker_thread.join();
    }

    if (next_index.load(std::memory_order_relaxed) < total_file_count)
    {
        process_remaining_files();
    }

    // 스레드 완료 이후에는 단일 스레드에서만 결과를 병합한다.
    code_graph.definitions.reserve(parse_results.size());
    code_graph.calls.reserve(parse_results.size());

    for (const FileParseResult& parse_result : parse_results)
    {
        if (parse_result.has_error)
        {
            ++code_graph.failed_file_count;
        }
        else
        {
            ++code_graph.scanned_file_count;
        }

        code_graph.definitions.insert(
            code_graph.definitions.end(),
            parse_result.definitions.begin(),
            parse_result.definitions.end());
        code_graph.calls.insert(
            code_graph.calls.end(),
            parse_result.calls.begin(),
            parse_result.calls.end());
    }

    // 역색인은 "이 심볼이 바뀌면 어디가 영향받는가" 질의를 한 번의 해시 조회로 받기 위한 자료구조다.
    for (const CallReference& call_reference : code_graph.calls)
    {
        ImpactHit impact_hit;
        impact_hit.symbol_name = call_reference.callee_symbol;
        impact_hit.caller_symbol = call_reference.caller_symbol;
        impact_hit.file_path = call_reference.file_path;
        impact_hit.line_number = call_reference.line_number;
        impact_hit.language = call_reference.language;

        code_graph.reverse_index[call_reference.callee_symbol].push_back(impact_hit);
    }

    return code_graph;
}

std::vector<ImpactHit> find_impact_references(const CodeGraph& graph, const std::string& target_symbol)
{
    const auto index_it = graph.reverse_index.find(target_symbol);
    if (index_it == graph.reverse_index.end())
    {
        return std::vector<ImpactHit>();
    }

    std::vector<ImpactHit> impact_hits = index_it->second;

    // 출력 순서를 파일 경로와 줄번호 기준으로 고정해 비교가 dễ 되도록 만든다.
    std::sort(impact_hits.begin(), impact_hits.end(),
        [](const ImpactHit& left_hit, const ImpactHit& right_hit)
        {
            if (left_hit.file_path != right_hit.file_path)
            {
                return left_hit.file_path < right_hit.file_path;
            }
            return left_hit.line_number < right_hit.line_number;
        });

    return impact_hits;
}

bool export_graph_to_json(const CodeGraph& graph, const std::string& output_path, std::string& error_message)
{
    error_message.clear();

    const std::filesystem::path output_file_path(output_path);

    try
    {
        // 상위 폴더가 없으면 열기에 실패하므로 미리 만들어 둔다.
        const std::filesystem::path parent_directory = output_file_path.parent_path();
        if (!parent_directory.empty())
        {
            std::error_code create_directory_error_code;
            std::filesystem::create_directories(parent_directory, create_directory_error_code);
            if (create_directory_error_code)
            {
                error_message = "출력 파일의 상위 폴더를 만들지 못했습니다: " + parent_directory.string()
                    + " (" + create_directory_error_code.message() + ")";
                return false;
            }
        }
    }
    catch (const std::exception& exception)
    {
        error_message = std::string("출력 폴더 준비 중 예외 발생: ") + exception.what();
        return false;
    }

    std::ofstream output_stream(output_file_path, std::ios::out | std::ios::trunc);
    if (!output_stream.is_open())
    {
        error_message = "출력 파일을 열지 못했습니다: " + output_path;
        return false;
    }

    const std::string indent_unit = "  ";

    output_stream << "{\n";
    output_stream << indent_unit << "\"summary\": {\n";
    output_stream << indent_unit << "  \"scanned_files\": " << graph.scanned_file_count << ",\n";
    output_stream << indent_unit << "  \"failed_files\": " << graph.failed_file_count << ",\n";
    output_stream << indent_unit << "  \"definition_count\": " << graph.definitions.size() << ",\n";
    output_stream << indent_unit << "  \"call_count\": " << graph.calls.size() << "\n";
    output_stream << indent_unit << "},\n";

    output_stream << indent_unit << "\"definitions\": [";
    for (std::size_t index = 0; index < graph.definitions.size(); ++index)
    {
        output_stream << "\n";
        write_definition_json(output_stream, graph.definitions[index], indent_unit + indent_unit);
        if (index + 1 < graph.definitions.size())
        {
            output_stream << ",";
        }
    }
    if (!graph.definitions.empty())
    {
        output_stream << "\n";
    }
    output_stream << indent_unit << "],\n";

    output_stream << indent_unit << "\"calls\": [";
    for (std::size_t index = 0; index < graph.calls.size(); ++index)
    {
        output_stream << "\n";
        write_call_json(output_stream, graph.calls[index], indent_unit + indent_unit);
        if (index + 1 < graph.calls.size())
        {
            output_stream << ",";
        }
    }
    if (!graph.calls.empty())
    {
        output_stream << "\n";
    }
    output_stream << indent_unit << "]\n";
    output_stream << "}\n";

    output_stream.flush();
    if (!output_stream)
    {
        error_message = "JSON 기록 중 출력 스트림이 실패했습니다: " + output_path;
        output_stream.close();
        return false;
    }

    output_stream.close();
    if (!output_stream)
    {
        error_message = "출력 파일 종료 처리에 실패했습니다: " + output_path;
        return false;
    }

    return true;
}

} // namespace ast_pulse
