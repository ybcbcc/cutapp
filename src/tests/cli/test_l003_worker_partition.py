from __future__ import annotations

from dataclasses import dataclass

import balanced_ai_video_review_runner as balanced_runner
import global_network_retry_runner as retry_runner
from cli.shared import worker_partition


@dataclass(frozen=True)
class WeightedItem:
    name: str
    size_bytes: int


def _names(buckets: list[list[WeightedItem]]) -> list[list[str]]:
    return [[item.name for item in bucket] for bucket in buckets]


def test_worker_partition_balances_items_by_size_then_count_then_index():
    items = [
        WeightedItem("a", 10),
        WeightedItem("b", 9),
        WeightedItem("c", 8),
        WeightedItem("d", 1),
        WeightedItem("e", 1),
    ]

    buckets = worker_partition.partition_by_size_bytes(items, worker_count=2)

    assert _names(buckets) == [["a", "d", "e"], ["b", "c"]]


def test_worker_partition_treats_zero_size_as_one_for_bucket_weight():
    items = [
        WeightedItem("zero-1", 0),
        WeightedItem("zero-2", 0),
        WeightedItem("one", 1),
    ]

    buckets = worker_partition.partition_by_size_bytes(items, worker_count=2)

    assert _names(buckets) == [["one", "zero-2"], ["zero-1"]]


def test_worker_partition_custom_weight_getter_keeps_stable_descending_order():
    items = ["a", "bbb", "cc", "d"]

    buckets = worker_partition.partition_by_weight(items, worker_count=2, weight_getter=len)

    assert buckets == [["bbb", "d"], ["cc", "a"]]


def test_runners_share_worker_partition_helper():
    assert balanced_runner.greedy_partition is worker_partition.partition_by_size_bytes
    assert retry_runner.greedy_partition is worker_partition.partition_by_size_bytes
