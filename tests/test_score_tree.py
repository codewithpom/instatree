"""Scoring, tree and role rules on small hand-made networks."""

import pytest

from instatree.models import Network, Person
from instatree.score import score_links
from instatree.tree import build_tree, find_roles


def network(counts: dict[str, tuple], follows: dict[str, str], expanded=None, seed="s", mode="person") -> Network:
    """counts: id -> (followers, following); follows: id -> space-separated ids."""
    people = {i: Person(i, f"u_{i}", *c) for i, c in counts.items()}
    edges = {i: set(f.split()) for i, f in follows.items()}
    return Network(seed, mode, people, edges, set(counts) if expanded is None else set(expanded), set())


def only_link(net: Network):
    links = [k for k in score_links(net) if net.seed not in (k.a, k.b)]
    assert len(links) == 1
    return links[0]


def pair(a: tuple, b: tuple, mutual: bool, expanded=None):
    counts = {"s": (100, 100), "a": a, "b": b}
    return only_link(network(counts, {"a": "b", "b": "a" if mutual else ""}, expanded))


def test_mutual_exact_values():
    assert pair((100, 100), (100, 100), True).score == pytest.approx(65, abs=0.1)
    assert pair((100, 100), (9000, 1000), True).score == pytest.approx(50, abs=0.1)
    assert pair((100, 100), (5000, 5000), True).score == pytest.approx(35, abs=0.1)


def test_popular_but_picky_beats_follows_everyone():
    assert pair((300, 200), (50_000, 200), True).score > pair((300, 200), (5000, 5000), True).score


@pytest.mark.parametrize(("a", "b", "points"), [(1000, 1000, 20), (100, 1000, 5), (1000, 100, 30), (10**6, 10, 30)])
def test_one_way_depends_on_relative_size(a, b, points):
    link = pair((a, 1000), (b, 1000), False)
    assert (link.a, link.b, link.kind) == ("a", "b", "one_way")
    assert link.score == pytest.approx(points, abs=0.1)
    assert link.label == "one-sided"


def test_unexpanded_side_is_unconfirmed_not_one_sided():
    link = pair((100, 1000), (None, None), False, expanded=["s", "a"])
    assert (link.kind, link.label) == ("unconfirmed", "unconfirmed")
    assert link.score == pytest.approx(15, abs=0.1)


def with_shared_friends(n: int, mutual: bool, size: tuple = (100, 100)):
    friends = [f"f{i}" for i in range(n)]
    counts = {"s": (100, 100), "a": size, "b": size, **{f: (100, 100) for f in friends}}
    # enough strangers that a shared friend is not "followed by over half"
    counts |= {f"x{i}": (100, 100) for i in range(60)}
    follows = {f: "a b" for f in friends}
    follows["a"] = " ".join(["b", *friends])
    follows["b"] = " ".join((["a"] if mutual else []) + friends)
    links = score_links(network(counts, follows))
    return next(k for k in links if {k.a, k.b} == {"a", "b"})


def test_shared_friends_raise_score_and_labels():
    few, many = with_shared_friends(1, True), with_shared_friends(12, True)
    assert many.shared == 12
    assert 65 < few.score < many.score <= 100
    assert (few.label, many.label) == ("close" if few.score >= 75 else "friends", "close")


def test_one_way_is_capped_and_likely():
    link = with_shared_friends(12, False)
    assert link.score == 45
    assert link.label == "likely"


def test_shared_circle_rescues_busy_mutual():
    assert with_shared_friends(0, True, (5000, 5000)).label == "acquaintance"
    assert with_shared_friends(12, True, (5000, 5000)).score > 50


def test_hub_and_popular_accounts_are_not_shared_friends():
    ids = [f"m{i}" for i in range(30)]
    counts = {i: (100, 100) for i in [*ids, "s", "star"]}
    follows = {i: "s star" for i in ids}
    follows["m0"] += " m1"
    follows["m1"] += " m0"
    follows["s"] = follows["star"] = " ".join(ids)
    links = score_links(network(counts, follows, mode="hub"))
    assert not [k for k in links if "s" in (k.a, k.b)]
    link = next(k for k in links if {k.a, k.b} == {"m0", "m1"})
    assert link.shared == 0
    assert link.score == pytest.approx(65, abs=0.1)


def assert_valid_tree(net: Network, parents: dict):
    assert set(parents) == set(net.people)
    assert [i for i, p in parents.items() if p is None] == [net.seed]
    for start in parents:
        seen, person = set(), start
        while person is not None:
            assert person not in seen, "loop"
            seen.add(person)
            person = parents[person]
        assert net.seed in seen


def test_tree_uses_strongest_links_and_keeps_everyone():
    counts = {i: (100, 100) for i in "sabcd"} | {"big": (5000, 5000), "lonely": (None, None)}
    follows = {"s": "a big", "a": "s b", "big": "s b", "b": "a big", "c": "d", "d": "c"}
    net = network(counts, follows)
    parents = build_tree(net, score_links(net))
    assert_valid_tree(net, parents)
    assert parents["b"] == "a"
    assert parents["lonely"] == "s"
    assert "s" in (parents["c"], parents["d"])


def test_hub_tree_does_not_hang_everyone_off_the_hub():
    counts = {i: (100, 100) for i in "sabcde"}
    net = network(counts, {"s": "", "a": "s b", "b": "s a c", "c": "s b", "d": "s e", "e": "s d"}, mode="hub")
    parents = build_tree(net, score_links(net))
    assert_valid_tree(net, parents)
    assert sum(p == "s" for p in parents.values()) == 2


def test_roles_find_groups_and_connector():
    left, right = "abcd", "efgh"
    follows = {i: " ".join(set(g) - {i}) + " s" for g in (left, right) for i in g}
    for i in left[:2] + right[:2]:
        follows[i] += " m"
    follows["m"] = "a b e f s"
    net = network({i: (100, 100) for i in "s" + left + right + "m"}, follows, mode="hub")
    roles = find_roles(net, score_links(net))
    groups = roles["groups"]
    assert len({groups[i] for i in left}) == len({groups[i] for i in right}) == 1
    assert groups["a"] != groups["e"]
    assert roles["connector"] == "m"
    assert roles["most_followed"] != "s"
