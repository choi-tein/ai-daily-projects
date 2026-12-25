"""BM25 CLI의 표준 입력/출력 계약(stdin 쿼리, stdout JSON)을 검증하는 테스트 코드."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

BM25_CLI_PATH = Path(__file__).resolve().parent.parent / 'build' / 'bm25_cli'


class TestBm25Cli(unittest.TestCase):
    """빌드된 bm25_cli 바이너리를 실제로 실행하면서 결과를 확인한다."""

    def write_text_file(self, target_dir: Path, file_name: str, content: str) -> Path:
        """임시 디렉터리에 텍스트 파일을 하나 생성하고 그 경로를 돌려준다."""
        file_path = target_dir / file_name
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding='utf-8')
        return file_path

    def run_cli(
        self,
        target_dir: str,
        queries: list[str],
        extra_args: list[str] | None = None,
    ) -> tuple[list[dict], str, str, int]:
        """CLI를 실행하고 stdout의 JSON 한 줄들을 파싱한 결과를 돌려주는 도우미."""
        command_line = [str(BM25_CLI_PATH), target_dir] + (extra_args or [])
        stdin_text = ''.join(f'{query}\n' for query in queries) + ':quit\n'

        completed_process = subprocess.run(
            command_line,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding='utf-8',
        )

        raw_stdout = completed_process.stdout
        raw_stderr = completed_process.stderr
        parsed_responses: list[dict] = []
        for stdout_line in raw_stdout.splitlines():
            if stdout_line.strip() == '':
                continue
            parsed_responses.append(json.loads(stdout_line))

        return parsed_responses, raw_stdout, raw_stderr, completed_process.returncode

    def test_english_keyword_ranking(self) -> None:
        """영문 두 단어가 한 줄에 모두 있는 문서가 1위로 올라오는지 본다."""
        markdown_text = (
            '# BM25 Scoring Notes\n'
            '\n'
            'This document explains bm25 ranking for local search results.\n'
            'Ranking depends on term frequency and document length.\n'
        )
        cpp_text = (
            '#include <iostream>\n'
            '\n'
            'int main() {\n'
            '    std::cout << "bm25" << std::endl;\n'
            '    return 0;\n'
            '}\n'
        )
        expected_line_number = next(
            index + 1
            for index, markdown_line in enumerate(markdown_text.splitlines())
            if 'bm25' in markdown_line.lower() and 'ranking' in markdown_line.lower()
        )

        with tempfile.TemporaryDirectory() as temporary_directory:
            directory_path = Path(temporary_directory)
            self.write_text_file(directory_path, 'notes.md', markdown_text)
            self.write_text_file(directory_path, 'example.cpp', cpp_text)

            responses, _, _, return_code = self.run_cli(
                str(directory_path),
                ['bm25 ranking'],
            )

        self.assertEqual(return_code, 0)
        self.assertEqual(len(responses), 1)

        response = responses[0]
        for expected_key in ('query', 'elapsed_ms', 'indexed_documents', 'results'):
            self.assertIn(expected_key, response)

        self.assertEqual(response['query'], 'bm25 ranking')
        self.assertIsInstance(response['elapsed_ms'], float)
        self.assertIsInstance(response['indexed_documents'], int)
        self.assertGreaterEqual(response['elapsed_ms'], 0.0)
        self.assertTrue(response['results'], '검색 결과가 비어 있지 않아야 한다.')

        top_result = response['results'][0]
        self.assertTrue(top_result['file_path'].endswith('notes.md'))
        self.assertEqual(top_result['line_number'], expected_line_number)
        self.assertGreater(top_result['score'], 0.0)

    def test_korean_keyword_search(self) -> None:
        """한글 키워드 검색이 동작하고 스니펫에 쿼리 문구가 담기는지 본다."""
        markdown_text = (
            '# 하이브리드 검색 프로젝트\n'
            '\n'
            '목표는 로컬 하이브리드 검색 엔진 구현이다.\n'
        )
        search_query = '하이브리드 검색'

        with tempfile.TemporaryDirectory() as temporary_directory:
            directory_path = Path(temporary_directory)
            self.write_text_file(directory_path, 'readme.md', markdown_text)

            responses, _, _, return_code = self.run_cli(
                str(directory_path),
                [search_query],
            )

        self.assertEqual(return_code, 0)
        self.assertEqual(len(responses), 1)

        response = responses[0]
        self.assertGreaterEqual(response['elapsed_ms'], 0.0)
        self.assertTrue(response['results'], '한글 검색 결과가 있어야 한다.')

        top_result = response['results'][0]
        self.assertIn(search_query, top_result['snippet'])

    def test_top_k_limit_option(self) -> None:
        """--top-k 옵션을 주면 반환되는 결과 개수가 그 값으로 제한된다."""
        markdown_text = ''.join(
            f'line {line_index}: bm25 keyword shows up here.\n'
            for line_index in range(1, 11)
        )

        with tempfile.TemporaryDirectory() as temporary_directory:
            directory_path = Path(temporary_directory)
            self.write_text_file(directory_path, 'many_lines.md', markdown_text)

            responses, _, _, return_code = self.run_cli(
                str(directory_path),
                ['bm25 keyword'],
                extra_args=['--top-k', '3'],
            )

        self.assertEqual(return_code, 0)
        self.assertEqual(len(responses), 1)
        self.assertEqual(len(responses[0]['results']), 3)

    def test_no_match_returns_empty_results(self) -> None:
        """색인되지 않은 단어로 검색하면 results가 빈 목록으로 나온다."""
        markdown_text = '# index sample\n\nthis line only talks about search.\n'

        with tempfile.TemporaryDirectory() as temporary_directory:
            directory_path = Path(temporary_directory)
            self.write_text_file(directory_path, 'sample.md', markdown_text)

            responses, _, _, return_code = self.run_cli(
                str(directory_path),
                ['nonexistenttokenxyz'],
            )

        self.assertEqual(return_code, 0)
        self.assertEqual(len(responses), 1)

        response = responses[0]
        self.assertEqual(response['results'], [])
        self.assertGreaterEqual(response['elapsed_ms'], 0.0)

    def test_missing_directory_returns_nonzero(self) -> None:
        """없는 디렉터리를 주면 0이 아닌 종료 코드와 안내 메시지를 stderr에 남긴다."""
        with tempfile.TemporaryDirectory() as temporary_directory:
            missing_directory = str(Path(temporary_directory) / 'no_such_directory')

            _, _, raw_stderr, return_code = self.run_cli(
                missing_directory,
                ['bm25 ranking'],
            )

        self.assertNotEqual(return_code, 0)
        self.assertNotEqual(raw_stderr.strip(), '')

    def test_json_escaping_special_chars(self) -> None:
        """따옴표와 역슬래시가 있는 라인이 깨지지 않는 JSON으로 출력되는지 본다."""
        expected_snippet_text = 'path = "C:\\temp\\demo"'
        markdown_text = (
            '# config sample\n'
            '\n'
            + expected_snippet_text + '\n'
            'note: backslash handling rules.\n'
        )

        with tempfile.TemporaryDirectory() as temporary_directory:
            directory_path = Path(temporary_directory)
            self.write_text_file(directory_path, 'config_notes.md', markdown_text)

            responses, raw_stdout, _, return_code = self.run_cli(
                str(directory_path),
                ['temp demo'],
            )

        self.assertEqual(return_code, 0)

        for stdout_line in raw_stdout.splitlines():
            if stdout_line.strip() != '':
                json.loads(stdout_line)

        self.assertEqual(len(responses), 1)

        response = responses[0]
        self.assertTrue(response['results'], '특수 문자 라인이 검색되어야 한다.')

        top_snippet = response['results'][0]['snippet']
        self.assertIn('C:\\temp\\demo', top_snippet)
        self.assertIn('"', top_snippet)


if __name__ == '__main__':
    unittest.main()
