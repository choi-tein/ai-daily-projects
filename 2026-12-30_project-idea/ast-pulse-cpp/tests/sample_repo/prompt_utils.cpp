#include "prompt_utils.hpp"

#include <sstream>

int TokenCounter::count_tokens(const std::string& text) const {
    std::istringstream stream(text);
    std::string word;
    int token_count = 0;
    while (stream >> word) {
        token_count += 1;
    }
    return token_count;
}

std::string build_prompt(const std::string& user_query) {
    TokenCounter counter;
    int estimated_tokens = counter.count_tokens(user_query);
    if (estimated_tokens == 0) {
        return "질문이 비어 있습니다.";
    }
    return "[질문] " + user_query;
}
