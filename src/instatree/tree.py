"""Spanning tree and roles over scored links."""

from collections import Counter

import networkx as nx

from .models import Link, Network

SEED = 7
EXACT_MAX_NODES = 500  # above this, betweenness is estimated from a sample
SAMPLE_NODES = 100


def _graph(nodes: list[str], links: list[Link]) -> nx.Graph:
    """Weighted graph built in sorted order; links with an end outside nodes are dropped."""
    graph = nx.Graph()
    graph.add_nodes_from(sorted(nodes))
    graph.add_weighted_edges_from(
        (link.a, link.b, link.score)
        for link in sorted(links, key=lambda x: (x.a, x.b))
        if link.a in graph and link.b in graph
    )
    return graph


def _without_hub(net: Network) -> list[str]:
    return [i for i in net.people if not (net.mode == "hub" and i == net.seed)]


def build_tree(net: Network, links: list[Link]) -> dict[str, str | None]:
    """Child -> parent over a maximum spanning tree; separate parts hang off the seed."""
    graph = _graph(_without_hub(net), links)
    forest = nx.maximum_spanning_tree(graph)
    total = dict(graph.degree(weight="weight"))
    parents: dict[str, str | None] = {net.seed: None}
    for part in nx.connected_components(forest):
        if net.seed in part:
            root = net.seed
        else:
            root = min(part, key=lambda i: (-total[i], i))
            parents[root] = net.seed
        parents.update((child, parent) for parent, child in nx.bfs_edges(forest, root))
    return parents


def find_roles(net: Network, links: list[Link]) -> dict:
    """Friend groups, the best connector and the most followed person."""
    graph = _graph(_without_hub(net), [x for x in links if x.kind == "mutual"])
    graph.remove_nodes_from(list(nx.isolates(graph)))
    groups: dict[str, int] = {}
    connector = None
    if graph:
        communities = nx.community.louvain_communities(graph, seed=SEED)
        ordered = sorted(communities, key=lambda c: (-len(c), min(c)))
        groups = {i: n for n, part in enumerate(ordered) for i in sorted(part)}
        sample = SAMPLE_NODES if len(graph) > EXACT_MAX_NODES else None
        between = nx.betweenness_centrality(graph, k=sample, seed=SEED)
        connector = min(between, key=lambda i: (-between[i], i))
    followed = Counter(
        v
        for u in net.expanded
        for v in net.follows.get(u, ())
        if v != u and v != net.seed and v in net.people
    )
    most = min(followed, key=lambda i: (-followed[i], i), default=None)
    return {"groups": groups, "connector": connector, "most_followed": most}
