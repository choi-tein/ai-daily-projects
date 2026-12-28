#!/usr/bin/env python3
"""시뮬레이터 출력 결과를 검사하는 자동 테스트 모음.

표준 라이브러리만 사용하고, 이미 빌드된 실행 파일을 직접 호출한다.
검사 대상은 csv 모드와 json 모드의 출력 형식, 그리고 지연 시간 값의
기본적인 수치 규칙이다.

실행 방법:
    python3 tests/verify_sim_output.py
"""

import csv
import json
import math
import subprocess
import tempfile
import unittest
from pathlib import Path

# 이 파일의 위치를 기준으로 실행 파일을 찾는다. (../build/sim_tuner_cuda)
BINARY_PATH = Path(__file__).resolve().parent.parent / "build" / "sim_tuner_cuda"

# 검사에 사용하는 시나리오 개수와 기본 실행 시간 제한
SCENARIO_COUNT = 1024
RUN_TIMEOUT_SECONDS = 900.0

# csv 헤더 이름은 실행 파일마다 조금씩 다를 수 있으므로 같은 뜻을 가진
# 여러 표현을 미리 등록해 두고 하나씩 찾아본다.
CSV_COLUMN_ALIASES = {
    "scenario": ("scenario", "scenario_id", "scenario_index", "case", "case_id",
                 "index", "idx", "id", "row"),
    "utilization": ("utilization", "utilization_ratio", "util", "rho",
                    "gpu_utilization", "load", "occupancy"),
    "mean_delay": ("mean_delay", "mean_delay_ms", "avg_delay", "average_delay",
                   "mean_delay_time", "delay_mean", "mean"),
    "p95_delay": ("p95_delay", "p95_delay_ms", "percentile_95_delay",
                  "delay_p95", "p95"),
    "max_delay": ("max_delay", "max_delay_ms", "max_delay_time", "peak_delay",
                  "maximum_delay", "delay_max", "max"),
}

# json 결과에서 찾아야 하는 항목의 이름 후보
JSON_NUM_SCENARIO_ALIASES = ("num_scenarios", "scenario_count", "num_cases",
                             "case_count", "total_scenarios")
JSON_GPU_TIME_ALIASES = ("gpu_time_ms", "gpu_time", "elapsed_ms", "total_time_ms",
                         "runtime_ms", "total_gpu_time_ms")
JSON_RESULTS_ALIASES = ("results", "rows", "records", "scenarios", "items",
                        "per_scenario")


def _normalized_key(name):
    """이름에서 비교에 쓰지 않는 문자를 모두 제거해 간단하게 만든다."""
    return "".join(character for character in str(name).lower() if character.isalnum())


def _try_float(value):
    """값을 부동소수점으로 바꿔 돌려준다. 숫자로 읽을 수 없으면 None을 돌려준다."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _require_finite(value, label):
    """값이 정상적인 유한한 숫자인지 확인한 뒤 숫자로 돌려준다."""
    number = _try_float(value)
    if number is None:
        raise AssertionError(label + " 값을 숫자로 읽을 수 없습니다: " + repr(value))
    if math.isnan(number) or math.isinf(number):
        raise AssertionError(label + " 값이 정상적인 숫자가 아닙니다: " + repr(value))
    return number


def _resolve_columns(fieldnames, alias_table, label):
    """실제 헤더 이름과 필요한 항목 이름을 이어준다. 찾지 못하면 오류를 낸다."""
    lookup = {}
    for name in fieldnames:
        if name is None:
            continue
        lookup.setdefault(_normalized_key(name), name)

    resolved = {}
    missing = []
    for canonical, aliases in alias_table.items():
        for alias in aliases:
            actual = lookup.get(_normalized_key(alias))
            if actual is not None:
                resolved[canonical] = actual
                break
        else:
            missing.append(canonical)

    if missing:
        raise AssertionError(
            label + "에서 필요한 열을 찾지 못했습니다: " + ", ".join(missing)
            + " / 실제 헤더: " + ", ".join(str(name) for name in fieldnames)
        )
    return resolved


def _pick_json_key(container, aliases, predicate, label):
    """json 덩어리에서 조건에 맞는 첫 번째 키 이름을 돌려준다."""
    for alias in aliases:
        if alias in container and predicate(container[alias]):
            return alias
    raise AssertionError(
        label + " 항목을 json에서 찾지 못했습니다. 확인된 키: "
        + ", ".join(str(key) for key in container.keys())
    )


def read_csv_table(path):
    """csv 파일을 읽어 행 목록과 헤더 목록으로 돌려준다."""
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = [dict(row) for row in reader]
    return rows, fieldnames


class SimulatorOutputTests(unittest.TestCase):
    """실행 파일을 실제로 돌려보고 나오는 결과를 검사한다."""

    @classmethod
    def setUpClass(cls):
        """테스트가 쓸 임시 폴더와 저장 파일 경로를 미리 준비한다."""
        cls.temp_directory = tempfile.TemporaryDirectory(prefix="sim_tuner_check_")
        cls.csv_path = Path(cls.temp_directory.name) / "out.csv"
        cls.json_path = Path(cls.temp_directory.name) / "out.json"
        cls.cached_csv_rows = None
        cls.cached_csv_columns = None

    @classmethod
    def tearDownClass(cls):
        """임시 폴더를 정리한다."""
        cls.temp_directory.cleanup()

    def setUp(self):
        """실행 파일이 준비되었는지 확인한다."""
        self.assertTrue(
            BINARY_PATH.is_file(),
            "실행 파일을 찾을 수 없습니다: " + str(BINARY_PATH),
        )

    def run_simulator(self, arguments, timeout=RUN_TIMEOUT_SECONDS):
        """실행 파일을 지정된 인자로 호출하고 결과를 돌려준다."""
        command = [str(BINARY_PATH)] + [str(item) for item in arguments]
        return subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )

    def describe_failure(self, completed):
        """실패 메시지를 만들기 위해 표준 출력과 표준 오류를 요약한다."""
        def tail(text):
            if not text:
                return "(비어 있음)"
            lines = text.strip().splitlines()
            return " / ".join(lines[-5:])

        return (
            "종료 코드가 0이 아닙니다: " + str(completed.returncode)
            + " | 표준 출력: " + tail(completed.stdout)
            + " | 표준 오류: " + tail(completed.stderr)
        )

    def load_csv_output(self):
        """csv 모드를 한 번 실행하고 결과를 저장해 둔 뒤 돌려준다."""
        cls = type(self)
        if cls.cached_csv_rows is None:
            completed = self.run_simulator([
                "--scenarios", SCENARIO_COUNT,
                "--jobs", SCENARIO_COUNT,
                "--format", "csv",
                "--output", self.csv_path,
            ])
            self.assertEqual(completed.returncode, 0, self.describe_failure(completed))
            self.assertTrue(self.csv_path.is_file(), "csv 파일이 만들어지지 않았습니다.")
            cls.cached_csv_rows, cls.cached_csv_columns = read_csv_table(self.csv_path)
        return cls.cached_csv_rows, cls.cached_csv_columns

    def test_csv_mode_outputs_1024_valid_rows(self):
        """csv 모드가 1024개의 정상적인 행을 만들어내는지 검사한다."""
        completed = self.run_simulator([
            "--scenarios", SCENARIO_COUNT,
            "--jobs", SCENARIO_COUNT,
            "--format", "csv",
            "--output", self.csv_path,
        ])
        self.assertEqual(completed.returncode, 0, self.describe_failure(completed))
        self.assertTrue(self.csv_path.is_file(), "csv 파일이 만들어지지 않았습니다.")

        rows, columns = read_csv_table(self.csv_path)
        self.assertGreater(len(columns), 0, "csv 헤더가 비어 있습니다.")

        # 필요한 열이 모두 헤더에 있는지 먼저 확인한다.
        names = _resolve_columns(columns, CSV_COLUMN_ALIASES, "csv 헤더")

        self.assertEqual(len(rows), SCENARIO_COUNT, "csv 데이터 행 개가가 1024가 아닙니다.")

        utilization_column = names["utilization"]
        mean_column = names["mean_delay"]
        p95_column = names["p95_delay"]
        max_column = names["max_delay"]

        for position, row in enumerate(rows, start=1):
            label = str(position) + "번째 행"

            # 숫자로 읽히는 모든 칸이 유한한 값인지 확인한다.
            for column in columns:
                number = _try_float(row.get(column))
                if number is not None:
                    self.assertFalse(
                        math.isnan(number) or math.isinf(number),
                        label + "의 " + column + " 값이 정상적인 숫자가 아닙니다.",
                    )

            utilization = _require_finite(row.get(utilization_column), label + "의 사용률")
            mean_delay = _require_finite(row.get(mean_column), label + "의 평균 지연")
            p95_delay = _require_finite(row.get(p95_column), label + "의 95분위 지연")
            max_delay = _require_finite(row.get(max_column), label + "의 최대 지연")

            self.assertGreater(utilization, 0.0, label + "의 사용률이 0 이하입니다.")
            self.assertLess(utilization, 1.0, label + "의 사용률이 1 이상입니다.")
            self.assertGreaterEqual(mean_delay, 0.0, label + "의 평균 지연이 음수입니다.")
            self.assertGreaterEqual(p95_delay, mean_delay,
                                    label + "의 95분위 지연이 평균 지연보다 작습니다.")
            self.assertGreaterEqual(max_delay, p95_delay,
                                    label + "의 최대 지연이 95분위 지연보다 작습니다.")

        # 다른 검사에서도 같은 결과를 다시 쓰도록 저장해 둔다.
        type(self).cached_csv_rows = rows
        type(self).cached_csv_columns = columns

    def test_json_mode_outputs_valid_schema(self):
        """json 모드가 올바른 구조의 결과를 만들어내는지 검사한다."""
        completed = self.run_simulator([
            "--scenarios", SCENARIO_COUNT,
            "--jobs", 512,
            "--format", "json",
            "--output", self.json_path,
        ])
        self.assertEqual(completed.returncode, 0, self.describe_failure(completed))
        self.assertTrue(self.json_path.is_file(), "json 파일이 만들어지지 않았습니다.")

        try:
            payload = json.loads(self.json_path.read_text(encoding="utf-8"))
        except ValueError as error:
            self.fail("json 내용을 해석할 수 없습니다: " + str(error))

        self.assertIsInstance(payload, dict, "json 최상위 항목이 객체(딕셔너리)가 아닙니다.")

        count_key = _pick_json_key(
            payload,
            JSON_NUM_SCENARIO_ALIASES,
            lambda value: isinstance(value, int) and not isinstance(value, bool) and value > 0,
            "시나리오 개수",
        )
        self.assertEqual(payload[count_key], SCENARIO_COUNT, "시나리오 개가가 1024가 아닙니다.")

        time_key = _pick_json_key(
            payload,
            JSON_GPU_TIME_ALIASES,
            lambda value: _try_float(value) is not None,
            "계산 시간",
        )
        gpu_time = _require_finite(payload[time_key], "계산 시간")
        self.assertGreater(gpu_time, 0.0, "계산 시간이 0 이하입니다.")

        results_key = _pick_json_key(
            payload,
            JSON_RESULTS_ALIASES,
            lambda value: isinstance(value, list),
            "결과 목록",
        )
        results = payload[results_key]
        self.assertEqual(len(results), SCENARIO_COUNT, "결과 개가가 1024가 아닙니다.")
        for position, item in enumerate(results, start=1):
            self.assertIsInstance(
                item, dict,
                str(position) + "번째 결과 항목이 객체 형태가 아닙니다.",
            )

    def test_higher_utilization_increases_delay(self):
        """사용률이 높을수록 평균 지연도 커지는지 검사한다."""
        rows, columns = self.load_csv_output()
        names = _resolve_columns(columns, CSV_COLUMN_ALIASES, "csv 헤더")

        low_delays = []
        high_delays = []
        for row in rows:
            utilization = _require_finite(row.get(names["utilization"]), "사용률")
            mean_delay = _require_finite(row.get(names["mean_delay"]), "평균 지연")
            if utilization < 0.35:
                low_delays.append(mean_delay)
            elif utilization > 0.75:
                high_delays.append(mean_delay)

        self.assertTrue(low_delays, "사용률이 0.35보다 작은 경우를 찾지 못했습니다.")
        self.assertTrue(high_delays, "사용률이 0.75보다 큰 경우를 찾지 못했습니다.")

        low_average = math.fsum(low_delays) / len(low_delays)
        high_average = math.fsum(high_delays) / len(high_delays)

        self.assertGreater(
            high_average,
            low_average,
            "사용률이 높은 경우의 평균 지연이 낮지 않습니다. "
            "낮은 쪽 평균: " + repr(low_average) + ", 높은 쪽 평균: " + repr(high_average),
        )

    def test_invalid_arguments_fail_cleanly(self):
        """시나리오 개수가 0이면 실패 코드로 정상적으로 멈추는지 검사한다."""
        completed = self.run_simulator(["--scenarios", 0])
        self.assertNotEqual(
            completed.returncode, 0,
            "시나리오 개수가 0인데도 종료 코드가 0입니다.",
        )


if __name__ == '__main__':
    unittest.main(verbosity=2)
