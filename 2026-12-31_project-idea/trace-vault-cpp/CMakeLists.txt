cmake_minimum_required(VERSION 3.16)
project(trace-vault-cpp LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

find_package(ZLIB REQUIRED)

add_executable(trace_vault
    src/codec.cpp
    src/segment_writer.cpp
    src/segment_reader.cpp
    src/sample_generator.cpp
    src/main.cpp
)

target_include_directories(trace_vault PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)
target_compile_options(trace_vault PRIVATE -O3 -Wall -Wextra -Wpedantic)
target_link_libraries(trace_vault PRIVATE ZLIB::ZLIB)

enable_testing()

add_executable(trace_vault_tests
    src/codec.cpp
    src/segment_writer.cpp
    src/segment_reader.cpp
    src/sample_generator.cpp
    tests/test_trace_vault.cpp
)

target_include_directories(trace_vault_tests PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)
target_compile_options(trace_vault_tests PRIVATE -O2 -Wall -Wextra -Wpedantic)
target_link_libraries(trace_vault_tests PRIVATE ZLIB::ZLIB)

add_test(NAME trace_vault_unit_tests COMMAND trace_vault_tests)
