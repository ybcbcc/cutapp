from __future__ import annotations

from typing import Callable, Sequence, TypeVar


T = TypeVar("T")


def partition_by_weight(
    items: Sequence[T],
    worker_count: int,
    weight_getter: Callable[[T], int],
) -> list[list[T]]:
    buckets: list[list[T]] = [[] for _ in range(worker_count)]
    bucket_weights = [0 for _ in range(worker_count)]
    bucket_counts = [0 for _ in range(worker_count)]

    for item in sorted(items, key=weight_getter, reverse=True):
        target_index = min(
            range(worker_count),
            key=lambda idx: (bucket_weights[idx], bucket_counts[idx], idx),
        )
        buckets[target_index].append(item)
        bucket_weights[target_index] += max(weight_getter(item), 1)
        bucket_counts[target_index] += 1
    return buckets


def partition_by_size_bytes(items: Sequence[T], worker_count: int) -> list[list[T]]:
    return partition_by_weight(
        items,
        worker_count,
        lambda item: int(getattr(item, "size_bytes")),
    )


__all__ = ["partition_by_size_bytes", "partition_by_weight"]
