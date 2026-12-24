import math
from statistics import mean


def pct(values, p):
    s = sorted(v for v in values if v is not None)
    if not s:
        return None
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)]


def rate(num, den):
    return None if not den else num / den


def fmt(x, digits=3):
    return "n/a" if x is None else (f"{x:.{digits}f}" if isinstance(x, float) else str(x))


def pct_str(x):
    return "n/a" if x is None else f"{100 * x:.1f}%"


def avg(values):
    values = [v for v in values if v is not None]
    return mean(values) if values else None
