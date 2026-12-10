"""Statistics of the evaluation (thesis 6.2.4, 6.3.1). Pure functions, no SciPy needed.

- Cohen's kappa with a large-sample 95 % interval: SE = sqrt(Po(1-Po) / (n (1-Pe)^2)).
  This reproduces the intervals of Table 6.2 (e.g. kappa 0.780, CI [0.730, 0.830]).
- the stratified estimator of a proportion and its variance with finite-population
  correction, weighting each section by its share of the evaluation frame;
- McNemar's test with continuity correction on the discordant pairs b and c.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Hashable, Sequence
from dataclasses import dataclass

Z95 = 1.959963984540054


@dataclass(frozen=True)
class Kappa:
    n: int
    observed: float        # Po, raw agreement
    expected: float        # Pe, chance agreement from the marginals
    kappa: float
    ci_low: float
    ci_high: float
    categories: int


def cohen_kappa(a: Sequence[Hashable], b: Sequence[Hashable]) -> Kappa:
    if len(a) != len(b) or not a:
        raise ValueError("need two equally long, non-empty label sequences")
    n = len(a)
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[v] * cb[v] for v in ca.keys() | cb.keys()) / n**2
    kappa, low, high = kappa_interval(po, pe, n)
    return Kappa(n, po, pe, kappa, low, high, len(ca.keys() | cb.keys()))


def kappa_interval(po: float, pe: float, n: int) -> tuple[float, float, float]:
    """(kappa, lower, upper) from raw agreement, chance agreement and sample size."""
    if pe >= 1:
        return 1.0, 1.0, 1.0
    kappa = (po - pe) / (1 - pe)
    half = Z95 * math.sqrt(po * (1 - po) / (n * (1 - pe) ** 2))
    return kappa, kappa - half, kappa + half


@dataclass(frozen=True)
class Estimate:
    value: float
    ci_low: float
    ci_high: float


def stratified_proportion(
    outcomes: dict[str, Sequence[bool]], population: dict[str, int]
) -> Estimate:
    """Weighted estimate over strata h: y = sum W_h p_h,
    Var(y) = sum W_h^2 (1 - n_h/N_h) s_h^2 / n_h, with W_h = N_h / N over sampled strata."""
    strata = [h for h, values in outcomes.items() if len(values) > 0]
    total = sum(population[h] for h in strata)
    value = variance = 0.0
    for h in strata:
        values = [float(v) for v in outcomes[h]]
        n_h, N_h = len(values), population[h]
        w_h = N_h / total
        p_h = sum(values) / n_h
        s2_h = sum((v - p_h) ** 2 for v in values) / (n_h - 1) if n_h > 1 else 0.0
        value += w_h * p_h
        variance += w_h**2 * (1 - n_h / N_h) * s2_h / n_h
    half = Z95 * math.sqrt(variance)
    return Estimate(value, value - half, value + half)


@dataclass(frozen=True)
class McNemar:
    b: int                 # only the first system matches
    c: int                 # only the second system matches
    chi2: float
    p_value: float


def mcnemar(first: Sequence[bool], second: Sequence[bool]) -> McNemar:
    b = sum(1 for x, y in zip(first, second, strict=True) if x and not y)
    c = sum(1 for x, y in zip(first, second, strict=True) if y and not x)
    if b + c == 0:
        return McNemar(b, c, 0.0, 1.0)
    chi2 = max(0, abs(b - c) - 1) ** 2 / (b + c)
    return McNemar(b, c, chi2, math.erfc(math.sqrt(chi2 / 2)))   # chi-square survival, 1 df
