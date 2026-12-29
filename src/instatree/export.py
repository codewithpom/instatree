"""One account's own lists, trimmed to the seed's circle, for `instatree merge`."""

from instatree.config import DEFAULT
from instatree.models import Person, Source


def export_me(source: Source, seed: str, limit: int = DEFAULT.seed_followers_limit) -> dict:
    """Keep only the followed accounts that are in the seed's circle, mutual, or the seed.

    `source` also needs a `viewer` attribute: the exporter's username.
    """
    me = source.profile(source.viewer)
    following = source.following(me.id)
    follower_ids = {p.id for p in source.followers(me.id, limit)}
    target = source.profile(seed)
    keep = follower_ids | {p.id for p in source.followers(target.id, limit)} | {target.id}
    by_id = {p.id: p for p in following if p.id in keep and p.id != me.id}
    kept = [by_id[i] for i in sorted(by_id)]
    return {
        "version": 1,
        "seed": target.username,
        "exporter": me.id,
        "people": [_entry(p) for p in (me, *kept)],
        "follows": {me.id: [p.id for p in kept]},
    }


def _entry(p: Person) -> dict:
    return {
        "id": p.id,
        "username": p.username,
        "followers": p.followers,
        "following": p.following,
        "private": p.private,
    }
