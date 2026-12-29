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
from itertools import dropwhile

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
    "bangali", "bengali", "fan", "fans", "fashion", "film", "films", "food", "foodie", "gamer", "gamers", "games", "gaming",
    "india", "life", "zone",
    "media", "meme", "memes", "music", "news", "official", "page", "photo", "photography", "photos",
    "school", "shop", "store", "studio", "studios", "style", "team", "tech", "travel", "travels",
    "university", "world",
}  # fmt: skip
_HONORIFICS = {"dr", "er", "adv", "prof", "the"}
# Words put before a name for effect: "itz Riya", "Cute Rahul".
_FILLERS = {"itz", "itzz", "itx", "itxx", "its", "iam", "cute", "myself", "only", "just", "hey", "hello"}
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
def name_lists() -> dict[str, str]:
    """Word -> "f", "m" or "-" (an ordinary word or a place, not a name), from two labelled lists."""
    data = files(__package__).joinpath("data", "names_lists.tsv.gz").read_bytes()
    return dict(line.split("\t") for line in gzip.decompress(data).decode("ascii").splitlines()[1:])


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


# Indian scripts share one layout (from ISCII): the same letter sits at the same offset
# in each block, so one table reads Devanagari, Bengali, Gurmukhi, Gujarati, Odia, Tamil,
# Telugu, Kannada and Malayalam. Offsets from the start of the block.
_INDIC_BLOCKS = range(0x0900, 0x0D80)
_INDIC_CONSONANTS = {
    0x15: "k", 0x16: "kh", 0x17: "g", 0x18: "gh", 0x19: "n", 0x1A: "ch", 0x1B: "chh", 0x1C: "j",
    0x1D: "jh", 0x1E: "n", 0x1F: "t", 0x20: "th", 0x21: "d", 0x22: "dh", 0x23: "n", 0x24: "t",
    0x25: "th", 0x26: "d", 0x27: "dh", 0x28: "n", 0x29: "n", 0x2A: "p", 0x2B: "ph", 0x2C: "b",
    0x2D: "bh", 0x2E: "m", 0x2F: "y", 0x30: "r", 0x31: "r", 0x32: "l", 0x33: "l", 0x34: "l",
    0x35: "v", 0x36: "sh", 0x37: "sh", 0x38: "s", 0x39: "h", 0x4E: "t",
}  # fmt: skip
_INDIC_VOWELS = {  # independent vowel, and its sign after a consonant
    0x05: "a", 0x06: "a", 0x07: "i", 0x08: "i", 0x09: "u", 0x0A: "u", 0x0B: "ri", 0x0E: "e", 0x0F: "e",
    0x10: "ai", 0x12: "o", 0x13: "o", 0x14: "au",
    0x3E: "a", 0x3F: "i", 0x40: "i", 0x41: "u", 0x42: "u", 0x43: "ri", 0x46: "e", 0x47: "e", 0x48: "ai",
    0x4A: "o", 0x4B: "o", 0x4C: "au",
}  # fmt: skip
_INDIC_MARKS = {0x01: "", 0x02: "n", 0x03: "h", 0x3C: "", 0x4D: "", 0x57: ""}
# A dot below (nukta) changes the letter before it: ড় -> r, य़ -> y, ज़ -> z, फ़ -> f.
_NUKTA = {0x21: "r", 0x22: "rh", 0x2F: "y", 0x1C: "z", 0x2B: "f", 0x15: "q"}


def _offset(ch: str) -> int | None:
    code = ord(ch)
    return code % 0x80 if code in _INDIC_BLOCKS else None


def romanize(text: str) -> str:
    """Names in Indian scripts in plain Latin letters: "প্রদীপ্ত রায়" -> "pradipta ray", "राहुल" -> "rahul".

    Each consonant carries an "a" unless a vowel sign or a virama follows; a word's last
    "a" is dropped ("rahul", not "rahula") unless the word ends in a cluster ("pradipta").
    """
    # NFC keeps two-part vowel signs (ৌ, ো) whole and splits letters with a nukta (ড়) in two.
    text = unicodedata.normalize("NFC", text)
    out: list[str] = []
    i = 0
    while i < len(text):
        o = _offset(text[i])
        if o is None or (o not in _INDIC_CONSONANTS and o not in _INDIC_VOWELS and o not in _INDIC_MARKS):
            out.append(text[i] if o is None else " ")
            i += 1
            continue
        if o in _INDIC_CONSONANTS:
            nxt = _offset(text[i + 1]) if i + 1 < len(text) else None
            if nxt == 0x3C:
                out.append(_NUKTA.get(o, _INDIC_CONSONANTS[o]))
                i += 1
                nxt = _offset(text[i + 1]) if i + 1 < len(text) else None
            else:
                out.append(_INDIC_CONSONANTS[o])
            if nxt == 0x4D or (nxt is not None and 0x3E <= nxt <= 0x4C):
                pass  # a virama or vowel sign follows
            else:
                cluster = len(out) >= 2 and out[-2] == "\x00"  # the consonant ends a cluster
                at_end = nxt is None or not (nxt in _INDIC_CONSONANTS or nxt in _INDIC_VOWELS)
                out.append("a" if not at_end or cluster else "")
            i += 1
            continue
        if o == 0x4D:
            out.append("\x00")  # virama: joins the next consonant into a cluster
        else:
            out.append(_INDIC_VOWELS.get(o) or _INDIC_MARKS.get(o, ""))
        i += 1
    return "".join(out).replace("\x00", "")


# Unicode names of letters drawn in a box, a circle, small capitals or with a hook or stroke.
_STYLED = re.compile(
    r"(?:LATIN (?:LETTER SMALL CAPITAL|SMALL LETTER|CAPITAL LETTER)"
    r"|(?:CROSSED )?(?:NEGATIVE )?(?:SQUARED|CIRCLED) LATIN CAPITAL LETTER"
    r"|REGIONAL INDICATOR SYMBOL LETTER) ([A-Z])(?: WITH .+)?"
)
# Letters of other alphabets that name fonts use for the Latin ones they look like.
_LOOKALIKES = {
    ch: latin
    for latin, chars in {
        "a": "αΑаАΛλɑᎪᏗᗩᴧꪖəʌ₳ค", "b": "βΒвВßᏰᏴᗷ", "c": "ϲсСᏟᑕᄃ", "d": "ԁᎠᗪᕲ", "e": "εΕеЕєЄΣɛᎬᏋᗴꫀɘ", "f": "ϝғҒᎦᖴ",
        "g": "ɡᎶᏀ", "h": "ΗнНһҺԋᎻᏂᕼꫝ", "i": "ιΙіІıᎥᏆ", "j": "јЈᎫᒍ", "k": "κΚкКᏦᛕ", "l": "ӏᏞᒪꪶ",
        "m": "ΜмМᎷᗰ", "n": "ηΝпПиИπᏁᑎꪀห", "o": "οΟоОσθΘᎾꪮʘ", "p": "ρΡрРᎮᏢᑭᴩ℘", "r": "яЯгГᏒᖇཞ",
        "s": "ѕЅᏕᏚᔕՏ§", "t": "τΤтТᎢᏖ", "u": "υцЦᏬᑌʊᙈ", "v": "νѵѴᏉᐯꪜ℣", "w": "ωшШщЩᏇᎳᗯ", "x": "χΧхХ᙭",
        "y": "γΥуУүҮᎩᎽ", "z": "ΖᏃ", "ae": "æÆ", "oe": "œŒ",
    }.items()
    for ch in chars
}  # fmt: skip
_FLAG = re.compile("[\U0001f1e6-\U0001f1ff]{2}")  # two regional letters side by side draw a flag
_SIGNS = re.compile("[™℠©®]")  # decoration, though ™ would decompose to "TM"
_SPELT_OUT = re.compile(r"(?<![a-z0-9])[a-z](?:[^a-z0-9]+[a-z](?![a-z0-9])){3,}")
_DIGIT_LETTERS = str.maketrans("013457", "oieast")


@cache
def _latin(ch: str) -> str:
    """One decomposed character as Latin letters: "ʀ" -> "r", "🅰" -> "a". Marks vanish, the rest is a space."""
    if ch.isascii():
        return ch
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):  # accents, strike-throughs, zero-width joiners
        return ""
    for form in (ch, ch.upper()):  # Cherokee has small letters too, "Ꮪ" and "ꮪ"
        if form in _LOOKALIKES:
            return _LOOKALIKES[form]
    styled = _STYLED.fullmatch(unicodedata.name(ch, ""))
    return styled[1] if styled else " "


def _fold_word(word: str) -> str:
    """A word in Latin letters, unless it is wholly Greek, Cyrillic or Thai: "Иван" is a real word, not a font."""
    scripts = {unicodedata.name(ch, "").split(" ")[0] for ch in word if ch.isalpha()}
    if scripts in ({"GREEK"}, {"CYRILLIC"}, {"THAI"}):
        return " "
    return "".join(map(_latin, word))


def _join_spelt_out(match: re.Match[str]) -> str:
    """ "s o u r a d e e p   d a s" -> "souradeep das": gaps wider than the narrowest part words."""
    gaps = re.findall(r"[^a-z]+", match[0])
    narrow = min(map(len, gaps))
    return re.sub(r"[^a-z]+", lambda gap: " " if len(gap[0]) > narrow else "", match[0])


def _fold(text: str) -> str:
    """Lowercase ASCII, digits and punctuation kept, with styled, lookalike and spelt-out letters made plain."""
    text = _SIGNS.sub(" ", _FLAG.sub(" ", romanize(text)))
    text = unicodedata.normalize("NFKD", text)
    plain = "".join(w if w.isspace() else _fold_word(w) for w in re.split(r"(\s+)", text)).lower()
    plain = re.sub(r"\$(?=[a-z])|(?<=[a-z])\$", "s", plain)  # "$hivam"
    plain = re.sub(r"(?<=[a-z])@(?=[a-z])", "a", plain)  # "r@hul"
    plain = re.sub(r"(?<=[a-z])!(?=[a-z])", "i", plain)  # "pr!ya"
    return _SPELT_OUT.sub(_join_spelt_out, plain)


def _read_digits(text: str) -> str:
    """Digits standing for letters, only where that gives a known name: "v1shal" -> "vishal", not "bjp4india"."""

    def read(match: re.Match[str]) -> str:
        word = match[0].strip("0123456789")
        plain = word.translate(_DIGIT_LETTERS)
        known = plain != word and len(plain) >= 4 and any(s in name_table() for s in _spellings(plain))
        return plain if known else match[0]

    return re.sub(r"[a-z0-9]+", read, text)


def letters(text: str) -> str:
    """Plain lowercase a-z: styled letters (𝓡𝓲𝔂𝓪, ʀɪʏᴀ, 🆁🅸🆈🅰) and lookalikes (яιуα) become plain, letters
    spelt out one by one are joined, Indian scripts are spelt in Latin, accents drop, the rest is a space."""
    return re.sub(r"[^a-z]+", " ", _fold(text))


_ROLLS_SURE = 0.1  # the rolls settle a name when at most this share is the other gender
_ROLLS_ENOUGH = 200  # ... out of at least this many records
_WORLD_EVEN = 0.1  # a world share this close to even, with no roll records, says nothing
_LIST_MISTAKES = {"agnibha"}  # labelled a woman's name, but it is a man's
_LIST_SHARE = {"f": 0.88, "m": 0.12}  # about nine in ten of the lists' labels match the other tables


def female_share(name: str) -> float | None:
    """The female share for a first name, or None if neither table has it.

    The electoral rolls give counts (smoothed here), WGND a share. Where the rolls are clear
    about a name with enough records, they win: Joy and Anik are men's names in India
    whatever they are elsewhere. Otherwise, with both, their mean. A stretched spelling
    ("Niirmalya", "Riyaaa") is read as the plain one when only that is known.

    The name lists give one label with no counts, so they only speak where the tables can't
    say (see _listed_share).
    A world share about even with no roll records ("Arghya") is a gap, not a mixed name.
    """
    for spelling in _spellings(name):
        share = _table_share(spelling)
        if share is None or 1 - THRESHOLD < share < THRESHOLD:
            if (listed := _listed_share(spelling)) is not None:
                return listed
            if share is not None and spelling not in name_table() and abs(share - 0.5) <= _WORLD_EVEN:
                continue
        if share is not None:
            return share
    return None


def _listed_share(spelling: str) -> float | None:
    """The female share a name list's label stands for, or None when it can't be trusted.

    Never against enough roll records (a name the rolls show as mixed is mixed), nor against
    the name's ending: where the two point different ways ("Tiyasa"), the name stays unknown.
    """
    listed = _LIST_SHARE.get(name_lists().get(spelling, ""))
    if (
        listed is None
        or spelling in _LIST_MISTAKES
        or sum(name_table().get(spelling, (0, 0))) >= _ROLLS_ENOUGH
    ):
        return None
    ending = pattern_share(spelling)
    return listed if ending is None or (ending - 0.5) * (listed - 0.5) >= 0 else None


def _table_share(spelling: str) -> float | None:
    """The female share for one spelling from the rolls and the world table."""
    counts = name_table().get(spelling)
    world = world_table().share(spelling) if spelling.isascii() else None
    if counts is None:
        return world
    rolls = (counts[0] + 1) / (counts[0] + counts[1] + 2)
    sure = min(rolls, 1 - rolls) <= _ROLLS_SURE and sum(counts) >= _ROLLS_ENOUGH
    return rolls if world is None or sure else (rolls + world) / 2


def _spellings(name: str) -> list[str]:
    """The name, then with letters held for effect cut back: "riyaaa" -> "riya", "niirmalya" -> "nirmalya"."""
    squeezed = re.sub(r"(.)\1{2,}", r"\1", name)
    single = re.sub(r"(.)\1+", r"\1", name)
    return list(dict.fromkeys((name, squeezed, single)))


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
    """Whether a word not in the table may still be a first name: not "bkdq", "travel", "yoga"."""
    if word in _NOT_NAMES or name_lists().get(word) == "-":
        return False
    return 3 <= len(word) <= 15 and bool(re.search("[aeiouy]", word))


def _decide(share: float | None, source: str) -> Guess | None:
    """A guess from a female share, or None when the share is too close to even."""
    if share is None:
        return None
    share = 0.5 + (share - 0.5) * TRUST[source]
    gender, confidence = (FEMALE, share) if share >= 0.5 else (MALE, 1 - share)
    return Guess(gender, round(confidence, 3), source) if confidence >= THRESHOLD else None


def _name_words(full_name: str | None) -> list[str]:
    """The words of a display name, titles kept, initials, honorifics and leading fillers left out."""
    words = [
        w
        for w in letters(_read_digits(_fold(full_name or ""))).split()
        if (len(w) >= 3 or w in _TITLES) and w not in _HONORIFICS
    ]
    return list(dropwhile(_FILLERS.__contains__, words))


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
    plain = _SPELT_OUT.sub(_join_spelt_out, username.lower())  # "p.r.i.y.a"
    for part in re.split(r"[^a-z]+", _read_digits(plain)):
        for lead in _LEADS:
            if part.startswith(lead) and len(part) - len(lead) >= 4:
                part = part[len(lead) :]
                break
        if part in _NOT_NAMES:  # "xx_gamer_99": "gamer" starts with "game", but is no name
            continue
        splits = [(part[:end], part[end:]) for end in range(len(part), 3, -1) if part[:end] in name_table()]
        # A whole part the rolls lack but the world table knows is that name: "aryan", not "arya"+"n".
        if splits and splits[0][1] and world_table().share(part) is not None:
            splits = [(part, "")]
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
    if pronoun := bio_pronouns(person.bio) or bio_pronouns(person.full_name):
        return Guess(pronoun, 0.99, "bio")
    words = _name_words(person.full_name)
    if any(w in _NOT_NAMES for w in words):  # "Doraemon World", "Riya Photography": a page
        return UNKNOWN
    by_name = _from_name(words)
    if by_name and by_name.gender:
        return by_name
    words = [w for w in words if w not in _TITLES]
    if result := _from_username(person.username, words):
        return result
    if by_name:  # a known name too even to say, and a username that says nothing either
        return by_name
    if words:
        return _decide(pattern_share(words[0]), "pattern") or UNKNOWN
    return UNKNOWN


def guess_all(people: dict[str, Person], fixes: dict[str, str]) -> dict[str, Guess]:
    """Guesses for everyone, by id."""
    return {id: guess(person, fixes.get(id)) for id, person in people.items()}
