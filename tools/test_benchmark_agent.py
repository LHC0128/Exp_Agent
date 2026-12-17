"""合成线圈数据与只读基准的契约。"""
from tools.benchmark_agent import benchmark, compact


def test_cost_benchmark_checks_same_data_and_counts_actual_reads():
    report, samples = benchmark()
    for name, count in (("compose", 3), ("compare", 4)):
        row = report[name]
        assert row["http_gets"] == len(samples[name]["raw"]) == count
        assert row["http_writes"] == 0
        assert row["raw_response_bytes"] == sum(len(compact(x)) for x in samples[name]["raw"])
        projected, = samples[name]["projected"]
        assert row["sdk_result_bytes"] == len(compact(projected)) < row["raw_response_bytes"]
