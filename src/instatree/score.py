"""Score every known follow relation from 0 to 100."""

from collections import Counter
from itertools import pairwise
from math import exp, fsum, log, log2, log10

from .config import DEFAULT, Config
from .models import Link, Network


def score_links(net: Network, cfg: Config = DEFAULT) -> list[Link]:
    """One Link per unordered pair with a known follow; links to a hub seed are skipped."""
    hub = net.seed if net.mode == "hub" else None
    follows = {u: net.follows[u] for u in sorted(net.follows) if u in net.people}
    mutual: dict[str, set[str]] = {u: set() for u in net.people}
    pairs: set[tuple[str, str]] = set()
    for a, targets in follows.items():
        for b in targets:
            if a == b or b not in net.people:
                continue
            if a in follows.get(b, ()):
                mutual[a].add(b)
                pairs.add((min(a, b), max(a, b)))
            else:
                pairs.add((a, b))
    excluded = _popular(net, cfg) | {hub}
    friends = {u: zs - excluded for u, zs in mutual.items()}
    weight = {u: 1 / log2(1 + max(2, len(zs))) for u, zs in mutual.items()}
    return [
        _link(net, cfg, a, b, b in mutual[a], friends[a] & friends[b], weight)
        for a, b in sorted(pairs)
        if hub not in (a, b)
    ]


def _popular(net: Network, cfg: Config) -> set[str]:
    """Accounts followed by too many expanded people to say anything as a shared friend."""
    if len(net.expanded) < cfg.popular_min_expanded:
        return set()
    counts = Counter(v for u in net.expanded for v in net.follows.get(u, ()))
    return {v for v, n in counts.items() if n > cfg.popular_share * len(net.expanded)}


def _link(
    net: Network, cfg: Config, a: str, b: str, is_mutual: bool, shared: set[str], weight: dict[str, float]
) -> Link:
    """Build the Link for one pair; for non-mutual pairs a is the follower."""
    pa, pb = net.people[a], net.people[b]
    s = fsum(weight[z] for z in shared)
    score = cfg.circle_max * (1 - exp(-s / cfg.circle_scale))
    score += _pickiness(pa.following, pb.following, cfg)
    if is_mutual:
        kind = "mutual"
        score += _mutual_base(pa.following, pb.following, cfg)
    else:
        kind = "one_way" if b in net.expanded else "unconfirmed"
        score = min(score + _ratio_base(pa.followers, pb.followers, cfg), cfg.one_way_cap)
    score = round(float(min(max(score, 0), 100)), 1)
    return Link(a, b, kind, score, _label(kind, score, cfg), len(shared))


def _log_fraction(value: int, low: int, high: int) -> float:
    """Position of value between low and high on a log scale, clamped to 0..1."""
    return min(max(log(max(value, 1) / low) / log(high / low), 0.0), 1.0)


def _mutual_base(x: int | None, y: int | None, cfg: Config) -> float:
    known = [n for n in (x, y) if n is not None]
    if not known:
        return cfg.mutual_base
    drop = cfg.mutual_base - cfg.mutual_base_min
    return cfg.mutual_base - drop * _log_fraction(max(known), cfg.busy_from, cfg.busy_to)


def _pickiness(x: int | None, y: int | None, cfg: Config) -> float:
    if x is None or y is None:
        return 0.0
    return cfg.picky_max * (1 - _log_fraction(max(x, y), cfg.picky_full, cfg.picky_zero))


def _ratio_base(follower: int | None, followed: int | None, cfg: Config) -> float:
    """Base points interpolated from log10(follower's followers / followed's followers)."""
    if follower is None or followed is None:
        return cfg.unknown_ratio_points
    r = log10(max(follower, 1) / max(followed, 1))
    points = sorted(dict(cfg.ratio_points).items())
    if r <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in pairwise(points):
        if r <= x1:
            return y0 + (y1 - y0) * (r - x0) / (x1 - x0)
    return points[-1][1]


def _label(kind: str, score: float, cfg: Config) -> str:
    if kind == "mutual":
        if score >= cfg.close_at:
            return "close"
        return "friends" if score >= cfg.friends_at else "acquaintance"
    if kind == "one_way":
        return "likely" if score >= cfg.likely_at else "one-sided"
    return "unconfirmed"
