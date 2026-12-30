#include "prompt_utils.hpp"

#include <iostream>

void run_agent_step(const std::string& query) {
    std::string prompt = build_prompt(query);
    TokenCounter counter;
    int total = counter.count_tokens(prompt);
    std::cout << prompt << " (tokens=" << total << ")\n";
}

int main() {
    run_agent_step("함수 호출 그래프를 분석해 주세요");
    return 0;
}
