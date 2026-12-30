cmake_minimum_required(VERSION 3.16)
project(ast_pulse_cpp LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# 경고 옵션을 켜서 초심자가 잠재적인 실수를 쉽게 발견할 수 있게 합니다.
add_compile_options(-Wall -Wextra -Wpedantic)

find_package(Threads REQUIRED)

add_executable(ast_pulse
    src/main.cpp
    src/source_parser.cpp
    src/code_indexer.cpp
)

target_include_directories(ast_pulse PRIVATE src)
target_link_libraries(ast_pulse PRIVATE Threads::Threads)
