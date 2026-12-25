cmake_minimum_required(VERSION 3.16)
project(hybrid_search_bm25 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# 컴파일 경고를 켜서 초심자가 잠재적인 실수를 빨리 발견할 수 있도록 합니다.
add_executable(bm25_cli
    src/main.cpp
    src/bm25_index.cpp
)

target_include_directories(bm25_cli PRIVATE src)

if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(bm25_cli PRIVATE -Wall -Wextra -Wpedantic)
endif()
