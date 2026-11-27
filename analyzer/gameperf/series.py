"""纯标准库的序列统计工具（无 numpy）。

所有函数都对 None 安全：缺测指标用 None 表示，绝不把"没采到"当 0。
"""

from __future__ import annotations

import bisect
import math
from typing import Iterable, Sequence


def mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return math.fsum(values) / len(values)


def median(values: Sequence[float]) -> float | None:
    return percentile(values, 50.0)


def percentile(values: Sequence[float], p: float) -> float | None:
    """线性插值分位数，p 取 0..100。conversion: 排序副本。"""
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    p = min(100.0, max(0.0, p))
    pos = (len(xs) - 1) * p / 100.0
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(xs) - 1)
    frac = pos - lo
    return xs[lo] * (1.0 - frac) + xs[hi] * frac


def percentile_sorted(sorted_values: Sequence[float], p: float) -> float | None:
    """已排序序列的分位数 —— 同一条序列要取多个分位时，排序只付一次。"""
    n = len(sorted_values)
    if n == 0:
        return None
    if n == 1:
        return sorted_values[0]
    p = min(100.0, max(0.0, p))
    pos = (n - 1) * p / 100.0
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac


def p95(values: Sequence[float]) -> float | None:
    return percentile(values, 95.0)


def stdev(values: Sequence[float]) -> float:
    if len(values) < 2:
        return 0.0
    m = mean(values) or 0.0
    return math.sqrt(math.fsum((v - m) ** 2 for v in values) / (len(values) - 1))


def mad(values: Sequence[float], center: float | None = None) -> float:
    """绝对中位差：对尖峰稳健的离散度，比 stdev 更适合帧时间。"""
    if not values:
        return 0.0
    c = median(values) if center is None else center
    if c is None:
        return 0.0
    return median([abs(v - c) for v in values]) or 0.0


def robust_upper(values: Sequence[float], k: float = 4.0) -> float:
    """median + k*MAD 作为"正常波动上界"。"""
    if not values:
        return 0.0
    c = median(values) or 0.0
    return c + k * mad(values, c)


def rolling_median(values: Sequence[float], window: int) -> list[float]:
    """居中滑动中位数。窗口不足半数时用可用样本，避免边界假尖峰。"""
    n = len(values)
    if n == 0:
        return []
    if window <= 1:
        return list(values)
    half = window // 2
    out = [0.0] * n
    win: list[float] = []
    lo = hi = 0
    for i in range(n):
        left = 0 if i < half else i - half
        right = min(n, i + half + 1)
        while hi < right:
            bisect.insort(win, values[hi])
            hi += 1
        while lo < left:
            del win[bisect.bisect_left(win, values[lo])]
            lo += 1
        m = len(win)
        out[i] = win[m // 2] if m % 2 else (win[m // 2 - 1] + win[m // 2]) / 2.0
    return out


def decimate_indices(values: Sequence[float], max_points: int) -> list[int] | None:
    """超长序列的降采样索引：每桶保留 min/max 出现的原始下标。

    返回 None 表示无需降采样。保留极值是为了不让尖峰在图上消失。
    """
    n = len(values)
    if n <= max_points or max_points < 8:
        return None
    buckets = max(2, max_points // 2)
    size = math.ceil(n / buckets)
    keep: list[int] = []
    for start in range(0, n, size):
        end = min(n, start + size)
        lo = hi = start
        for i in range(start + 1, end):
            if values[i] < values[lo]:
                lo = i
            if values[i] > values[hi]:
                hi = i
        keep.extend(sorted({lo, hi}))
    return keep


def take(values: Sequence[float] | None, indices: Iterable[int] | None) -> list[float] | None:
    if values is None:
        return None
    if indices is None:
        return list(values)
    return [values[i] for i in indices]


def fmt_ms(value: float | None, digits: int = 1) -> str:
    return "—" if value is None else f"{value:.{digits}f} ms"


def fmt_num(value: float | None, digits: int = 1) -> str:
    return "—" if value is None else f"{value:.{digits}f}"
