#pragma once

#include <string>

class TokenCounter {
public:
    int count_tokens(const std::string& text) const;
};

std::string build_prompt(const std::string& user_query);
