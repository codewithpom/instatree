"""Likely gender from a bio, a name or a username, for counting and colouring.

Each guess is a probability with its source, never a fact about a person. Below
`THRESHOLD` the answer is unknown. Steps, first confident one wins:

1. a correction the user saved (`fixes`)
2. pronouns in the bio ("she/her", "he/him")
3. a first name in the display name, from the name table
4. a name at the start of the username, from the name table
5. the ending of the display name's first word (for names the table lacks)

Two name tables, see data/NOTICE.md: female and male records per first name in the
Indian electoral rolls (naampy v2_1k, CC0: doi:10.7910/DVN/WZGJBM), and the female
share of 2.5 million names worldwide from WIPO's World Gender-Name Dictionary 2.0
(CC BY 3.0 IGO). Where both know a name, the two shares are averaged.
"""

from __future__ import annotations

import gzip
import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass
from functools import cache
from importlib.resources import files

from instatree.models import Person

FEMALE, MALE = "female", "male"
GENDERS = (FEMALE, MALE)
THRESHOLD = 0.75
# How far a source is trusted: a probability is pulled towards 0.5 by this factor.
TRUST = {"name": 1.0, "username": 0.85, "pattern": 0.85}
_PRIOR_WEIGHT = 5  # how many names' worth of trust a shorter ending's estimate gets
# Words of page and brand names that are not first names, so their endings mean nothing.
_NOT_NAMES = {
    "academy", "art", "arts", "boutique", "cafe", "club", "college", "daily", "event", "events",
    "fan", "fans", "fashion", "film", "films", "food", "foodie", "gamer", "gamers", "games", "gaming",
    "india", "life", "zone",
    "media", "meme", "memes", "music", "news", "official", "page", "photo", "photography", "photos",
    "school", "shop", "store", "studio", "studios", "style", "team", "tech", "travel", "travels",
    "university", "world",
}  # fmt: skip
_HONORIFICS = {"dr", "er", "adv", "prof", "the"}
# Titles before a name, and words after a first name, that say which it is.
_TITLES = {
    "mrs": FEMALE, "ms": FEMALE, "miss": FEMALE, "smt": FEMALE, "shrimati": FEMALE, "ku": FEMALE,
    "mr": MALE, "shri": MALE, "sh": MALE,
}  # fmt: skip
_MARKERS = {
    "kaur": FEMALE, "kumari": FEMALE, "devi": FEMALE, "khatoon": FEMALE, "khatun": FEMALE,
    "begum": FEMALE, "bano": FEMALE, "bibi": FEMALE, "kumar": MALE,
}  # fmt: skip
# Words usernames start with that are not part of the name: "its_riya", "iamrahul".
_LEADS = ("iamthe", "iam", "its", "im", "the", "real", "official", "mr", "mrs", "miss", "ms", "dr")
# After a first name the tables don't know: "Badnath Prasad", "Moral Bai". Weaker than
# _MARKERS because many women's surnames are Singh or Prasad too ("Priya Singh").
_WEAK_MARKERS = {
    "singh": MALE, "prasad": MALE, "prashad": MALE, "parshad": MALE, "ram": MALE, "ali": MALE,
    "uddin": MALE, "ahmed": MALE, "ahmad": MALE, "bai": FEMALE, "ben": FEMALE, "rani": FEMALE,
}  # fmt: skip
_SHE = re.compile(r"\bshe\s*/\s*(?:her|hers)\b", re.IGNORECASE)
_HE = re.compile(r"\bhe\s*/\s*(?:him|his)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Guess:
    gender: str | None  # FEMALE, MALE or None (unknown)
    confidence: float  # probability of `gender`; 0 when unknown
    source: str  # "fix", "bio", "name", "username", "pattern" or ""


UNKNOWN = Guess(None, 0.0, "")


@cache
def name_table() -> dict[str, tuple[int, int]]:
    """First name -> (female records, male records)."""
    data = files(__package__).joinpath("data", "names_in.tsv.gz").read_bytes()
    lines = gzip.decompress(data).decode("ascii").splitlines()[1:]
    table = {}
    for line in lines:
        name, female, male = line.split("\t")
        table[name] = (int(female), int(male))
    return table


_WORLD_WIDTH = 12  # name bytes per record in names_world.bin.gz, padded with spaces


class _WorldTable:
    """WGND 2.0 names, kept as one sorted block of fixed-width records and searched by halves.

    Each record is the name padded to 12 bytes and one byte of female share (x250).
    2.5 million names this way take 32 MB and load in a fraction of a second.
    """

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.size = _WORLD_WIDTH + 1
        self.count = len(data) // self.size

    def __getitem__(self, i: int) -> bytes:
        start = i * self.size
        return self.data[start : start + _WORLD_WIDTH]

    def __len__(self) -> int:
        return self.count

    def share(self, name: str) -> float | None:
        if not 2 <= len(name) <= _WORLD_WIDTH:
            return None
        key = name.ljust(_WORLD_WIDTH).encode("ascii")
        i = bisect_left(self, key)
        if i < self.count and self[i] == key:
            return self.data[i * self.size + _WORLD_WIDTH] / 250
        return None


@cache
def world_table() -> _WorldTable:
    return _WorldTable(
        gzip.decompress(files(__package__).joinpath("data", "names_world.bin.gz").read_bytes())
    )


@cache
def _suffixes() -> dict[str, tuple[float, int]]:
    """Ending -> (sum of names' female share, number of names), over endings of 1 to 4 letters."""
    sums: dict[str, list[float]] = {}
    for name, (female, male) in name_table().items():
        share = female / (female + male)
        for size in range(1, min(4, len(name) - 1) + 1):
            entry = sums.setdefault(name[-size:], [0.0, 0])
            entry[0] += share
            entry[1] += 1
    return {ending: (total, count) for ending, (total, count) in sums.items()}


def letters(text: str) -> str:
    """Plain lowercase a-z: styled letters (𝓡𝓲𝔂𝓪) become plain, accents drop, the rest is a space."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z]+", " ", plain)


def female_share(name: str) -> float | None:
    """The female share for a first name, or None if neither table has it.

    The electoral rolls give counts (smoothed here), WGND a share; with both, their mean.
    """
    counts = name_table().get(name)
    rolls = (counts[0] + 1) / (counts[0] + counts[1] + 2) if counts else None
    world = world_table().share(name) if name.isascii() else None
    if rolls is None or world is None:
        return world if rolls is None else rolls
    return (rolls + world) / 2


def pattern_share(name: str) -> float | None:
    """Female share of names with the same ending.

    Each longer ending refines the shorter one's estimate in proportion to how many
    names have it, so a rare but telling ending ("-rav", 13 names, all male) still counts.
    """
    if not _could_be_name(name):
        return None
    endings = _suffixes()
    share = 0.5
    for size in range(1, min(4, len(name) - 1) + 1):
        total, count = endings.get(name[-size:], (0.0, 0))
        share = (total + _PRIOR_WEIGHT * share) / (count + _PRIOR_WEIGHT)
    return share


def _could_be_name(word: str) -> bool:
    """Whether a word not in the table may still be a first name: not "bkdq", "travel", "studio"."""
    return 3 <= len(word) <= 15 and bool(re.search("[aeiouy]", word)) and word not in _NOT_NAMES


def _decide(share: float | None, source: str) -> Guess | None:
    """A guess from a female share, or None when the share is too close to even."""
    if share is None:
        return None
    share = 0.5 + (share - 0.5) * TRUST[source]
    gender, confidence = (FEMALE, share) if share >= 0.5 else (MALE, 1 - share)
    return Guess(gender, round(confidence, 3), source) if confidence >= THRESHOLD else None


def _name_words(full_name: str | None) -> list[str]:
    """The words of a display name, titles kept, initials and honorifics left out."""
    return [
        w for w in letters(full_name or "").split() if (len(w) >= 3 or w in _TITLES) and w not in _HONORIFICS
    ]


def _from_name(words: list[str]) -> Guess | None:
    """A guess from the display name's words, or None when they hold no known name."""
    if any(w in _NOT_NAMES for w in words):  # "Gamer Zone", "Riya Photography": a page
        return None
    if words and words[0] in _TITLES:
        return Guess(_TITLES[words[0]], 0.95, "name")
    # "Anil Kumar", "Jatinder Kaur": the word after a first name settles it.
    if len(words) >= 2 and words[1] in _MARKERS:
        return Guess(_MARKERS[words[1]], 0.95, "name")
    # "Sita Ram" is one name, written as two words; else the first word.
    for word in (["".join(words[:2])] if len(words) >= 2 else []) + words[:1]:
        share = female_share(word)
        if share is not None:
            # A known name settles it, even when it is too even to say.
            return _decide(share, "name") or UNKNOWN
    for word in words[1:3]:
        if word in _WEAK_MARKERS:
            return Guess(_WEAK_MARKERS[word], 0.8, "name")
    # An unknown first word with a telling ending ("Srijita Das") beats the surname after it.
    if words and (by_ending := _decide(pattern_share(words[0]), "pattern")):
        return by_ending
    # The second word, when the first is no name ("Mr X Riya"), but only from the electoral
    # rolls: the world table lists surnames such as Das and Paul as first names too.
    if len(words) >= 2 and words[1] in name_table():
        return _decide(female_share(words[1]), "name") or UNKNOWN
    return None


def _username_names(username: str) -> list[list[tuple[str, str]]]:
    """Per username part, the known names it starts with (4+ letters, longest first) and what follows.

    Only the electoral-roll table is used here: the world table also lists words such as
    "fake" and "batch" as names, which usernames are full of.

    "riyasharma_07" -> [[(riyas, harma), (riya, sharma)]]
    """
    found = []
    for part in re.split(r"[^a-z]+", username.lower()):
        for lead in _LEADS:
            if part.startswith(lead) and len(part) - len(lead) >= 4:
                part = part[len(lead) :]
                break
        splits = [(part[:end], part[end:]) for end in range(len(part), 3, -1) if part[:end] in name_table()]
        if splits:
            found.append(splits)
    return found


def _from_username(username: str, words: list[str]) -> Guess | None:
    for splits in _username_names(username):
        for name, rest in splits:
            if rest in _MARKERS:  # "jatinderkaur"
                return Guess(_MARKERS[rest], 0.9, "username")
        # A part that is a whole name is that name: "deepak", not "deepa" and a "k".
        if splits[0][1] == "":
            splits = splits[:1]
        # "padma" in padmashreek09 is only the start of the display name's "Padmashree".
        splits = [(n, r) for n, r in splits if not any(w != n and w.startswith(n) for w in words)]
        guesses = [g for name, _ in splits if (g := _decide(female_share(name), "username"))]
        # Where the ways to split disagree (riyas|harma, riya|sharma), the part says nothing.
        if guesses and len({g.gender for g in guesses}) == 1:
            return guesses[0]
    return None


def bio_pronouns(bio: str | None) -> str | None:
    """FEMALE or MALE when the bio states she/her or he/him, and only one of them."""
    if not bio:
        return None
    she, he = bool(_SHE.search(bio)), bool(_HE.search(bio))
    if she != he:
        return FEMALE if she else MALE
    return None


def guess(person: Person, fix: str | None = None) -> Guess:
    """The likely gender of one account. `fix` is a saved correction: FEMALE, MALE or "unknown"."""
    if fix in GENDERS:
        return Guess(fix, 1.0, "fix")
    if fix is not None:
        return Guess(None, 0.0, "fix")
    if pronoun := bio_pronouns(person.bio):
        return Guess(pronoun, 0.99, "bio")
    words = _name_words(person.full_name)
    if result := _from_name(words):
        return result
    words = [w for w in words if w not in _TITLES]
    if result := _from_username(person.username, words):
        return result
    if words:
        return _decide(pattern_share(words[0]), "pattern") or UNKNOWN
    return UNKNOWN


def guess_all(people: dict[str, Person], fixes: dict[str, str]) -> dict[str, Guess]:
    """Guesses for everyone, by id."""
    return {id: guess(person, fixes.get(id)) for id, person in people.items()}
