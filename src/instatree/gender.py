"""Likely gender from a bio, a name or a username, for counting and colouring.

Each guess is a probability with its source, never a fact about a person. Below
`THRESHOLD` the answer is unknown. Steps, first confident one wins:

1. a correction the user saved (`fixes`)
2. pronouns in the bio or display name ("she/her", "he/him")
3. a first name in the display name, from the name tables and lists; a page's name stops here
4. a name in the username, from the same tables, where it stands alone or before a family name
5. another spelling or the ending of the display name's first word (for names the tables lack)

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
from itertools import dropwhile, pairwise

from instatree.models import Person
from instatree.scripts import ARABIC_NAMES, ARABIC_WORD, arabic_key, arabic_letters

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
    "app", "authority", "centre", "center", "class", "classes", "clips", "coaching", "committee",
    "craft", "crafts", "cricket", "diaries", "dictionary", "dose", "dropship", "facts", "football",
    "government", "handicrafts", "hub", "insights", "institute", "labs", "league", "library", "lyrics",
    "mandir", "math", "mentorship", "pathshala", "productions", "quotes", "records", "reels", "retreat",
    "secrets", "services", "shorts", "showroom", "solutions", "songs", "sports", "stall", "talks",
    "freelance", "golpo", "itihas", "mission", "tycoon", "tales", "temples", "theories", "tips", "tools", "tribe", "trust", "updates", "vibes", "views",
    "vlogs",
}  # fmt: skip
# Said anywhere in a display name, these make it a page even when a person's name leads.
_FAN_PAGE = {"fan", "fans", "fanpage", "page", "fc"}
# Ordinary words and places that lead brand names and nicknames: "Red Bull", "Queen", "Angry Rohan".
_ORDINARY = {
    "alpha", "aura", "bad", "brain", "call", "chocolate", "cool", "crazy", "east", "easy",
    "fast", "girl", "king", "know", "kolkata", "lightning", "lion", "little", "lord", "madrid", "one",
    "pepper", "pro", "queen", "red", "silent", "small", "smart", "spirit", "star", "steel", "story",
    "this", "viral", "watcher", "west", "what", "your",
}  # fmt: skip
# What parts a name from its tagline: "Rohan | AI Tools", "Rohan - (XY Films)".
_SEPARATORS = re.compile("[|｜│┃︱❘•·◇–—।*\u2600-\u27bf\U0001f300-\U0001faff]|\\s[-/:~]\\s|//")
# Two names or things joined: "Riya & Rohan", "Salt and Pepper".
_JOINED = re.compile(r"[a-z]{2}\W*(?:&|\+|\band\b)\W*[a-z]{2}")
_HONORIFICS = {"dr", "er", "adv", "prof", "the"}
# Words put before a name for effect: "itz Riya", "Cute Rahul".
_FILLERS = {
    "itz", "itzz", "itx", "itxx", "its", "iam", "angry", "cute", "myself", "only", "just", "hey", "hello",
}  # fmt: skip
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
_LEADS = (
    "iamthe", "iam", "itsme", "itzz", "itz", "itxx", "itx", "its", "im", "the", "real", "official",
    "heyy", "hey", "not", "mr", "mrs", "miss", "ms", "dr",
)  # fmt: skip
# Family names: never read as a first name in a username, and a sign that the word before is one.
_SURNAMES = {
    "acharya", "agarwal", "ahamed", "ahammed", "ahmed", "bandyopadhyay", "banerjee", "banik", "barman",
    "basak", "basu", "bera", "bhat", "bhattacharjee", "bhattacharya", "biswas", "bose", "chakraborty",
    "chanda", "chatterjee", "chauhan", "chopra", "choudhury", "chowdhury", "das", "dasgupta", "datta",
    "dey", "dhillon", "dutt", "dutta", "ganguly", "ghosal", "ghosh", "gill", "goswami", "goyal", "guha",
    "gupta", "haldar", "halder", "hazra", "hembram", "hossain", "islam", "iyer", "jain", "jha", "joshi",
    "kapoor", "kar", "khan", "koley", "kundu", "mahato", "maity", "majhi", "maji", "majumdar", "malik",
    "mallick", "mandal", "manna", "mazumder", "mehta", "menon", "mishra", "mitra", "modak", "mondal",
    "mukherjee", "murmu", "nair", "nandi", "naskar", "nath", "pal", "pandey", "patel", "paul", "pillai",
    "pramanik", "rahaman", "rahman", "rai", "raj", "rana", "rao", "ray", "reddy", "roy", "saha", "sahu",
    "samanta", "sandhu", "santra", "sarkar", "sen", "sengupta", "shah", "sharma", "shaw", "sheikh",
    "singh", "sinha", "soren", "thakur", "tiwari", "tudu", "verma", "yadav",
}  # fmt: skip
# Words usernames are full of that one of the tables also lists as a first name.
_USERNAME_WORDS = {
    "alone", "ancient", "army", "baby", "back", "badass", "batch", "beast", "being", "best", "better",
    "bhai", "black", "bong", "boss", "boy", "boys", "brother", "candy", "charity", "chip", "cool",
    "crazy", "cute", "dank", "dark", "dating", "devil", "dirt", "done", "edit", "editz", "elite",
    "epic", "fact", "facts", "fake", "find", "free", "funny", "girl", "guru", "happy", "hello", "here",
    "hidden", "imperfect", "just", "kaka", "king", "lawyer", "legend", "life", "little", "lone", "love",
    "lover", "lucky", "luxury", "mafia", "mafiya", "mass", "meth", "mind", "mine", "miss", "more",
    "myself", "name", "only", "original", "over", "phantom", "prime", "princess", "pubg", "pvt",
    "queen", "rhino", "rider", "robot", "rock", "royal", "sad", "shady", "silent", "simple", "single", "sir",
    "stardust", "sweet", "teen", "tiger", "toxic", "tractor", "travel", "uncle", "unknown", "user",
    "velvet", "vibes", "voice", "wala", "wild", "wolf", "your",
}  # fmt: skip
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
def _suffixes(lists: bool = False) -> dict[str, tuple[float, int]]:
    """Ending -> (sum of names' female share, number of names).

    Over the roll table's names, endings of 1 to 4 letters. With `lists`, also the names only
    the name lists have, and 5-letter endings: they teach Bengali ones such as "-brata".
    """
    shares = {name: female / (female + male) for name, (female, male) in name_table().items()}
    if lists:
        for name, label in name_lists().items():
            if label in ("f", "m"):
                shares.setdefault(name, float(label == "f"))
    sums: dict[str, list[float]] = {}
    for name, share in shares.items():
        for size in range(1, min(5 if lists else 4, len(name) - 1) + 1):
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


def _indic(offsets) -> str:
    """The characters at these offsets in every Indic block, for a regex class."""
    offsets = tuple(offsets)
    return "".join(
        chr(block + o) for block in range(_INDIC_BLOCKS.start, _INDIC_BLOCKS.stop, 0x80) for o in offsets
    )


# One syllable of an Indian script: "আ", "দি", "র্ন", "ত্". Names spelt out go syllable by syllable.
_CONSONANT = f"[{_indic(_INDIC_CONSONANTS)}\u09dc\u09dd\u09df]"
_SIGN = (
    f"[{_indic([0x01, 0x02, 0x03, 0x3C, 0x4D, 0x57, *(o for o in _INDIC_VOWELS if o >= 0x3E)])}\u200c\u200d]"
)
_SYLLABLE = (
    f"(?:(?:{_CONSONANT}\u093c?\u09bc?{_indic([0x4D]).join('[]')})*{_CONSONANT}"
    f"|[{_indic(o for o in _INDIC_VOWELS if o < 0x3E)}]){_SIGN}*"
)
_INDIC_LETTER = f"[{_indic(range(0x01, 0x64))}\u200c\u200d]"
_INDIC_SPELT_OUT = re.compile(
    f"(?<!{_INDIC_LETTER}){_SYLLABLE}(?:(?:(?!{_INDIC_LETTER})[\\W_])+{_SYLLABLE}(?!{_INDIC_LETTER})){{2,}}"
)


def _join_syllables(match: re.Match[str]) -> str:
    """ "অ র্ন ব" -> "অর্নব". Three short Bengali words look the same, so syllables parted by
    spaces alone are only joined when that gives known names; dots or dashes show spelling out."""
    pieces = re.findall(_SYLLABLE, match[0])
    gaps = re.split(_SYLLABLE, match[0])[1:-1]
    narrow = min(map(len, gaps))
    words = pieces[0]
    for gap, piece in zip(gaps, pieces[1:]):
        words += piece if len(gap) == narrow else " " + piece
    if all(gap.strip() for gap in gaps) or all(_known(romanize(word)) for word in words.split()):
        return words
    return match[0]


def _known(word: str) -> bool:
    """Whether a Latin spelling is a first name in the electoral rolls or the Indian name lists."""
    return any(spelling in name_table() or spelling in name_lists() for spelling in _spellings(word))


def _read_arabic(match: re.Match[str]) -> str:
    """An Arabic or Urdu word: from the table of names, else letter by letter if that gives a
    known name. Without the short vowels most other words would be misread, so they are left out."""
    key = arabic_key(match[0])
    bare = key.removeprefix("ال") if len(key) > 4 else key  # the article "al"
    if latin := ARABIC_NAMES.get(key) or ARABIC_NAMES.get(bare):
        return f" {latin} "
    latin = arabic_letters(bare)
    if (
        len(latin) >= 4
        and re.search("[aiou]", latin)
        and not re.search("[^aiou]{3}", latin)
        and _known(latin)
    ):
        return f" {latin} "
    return " "


def romanize(text: str) -> str:
    """Names in Indian scripts in plain Latin letters: "প্রদীপ্ত সেন" -> "pradipta sen", "राहुल" -> "rahul".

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
# Letters of other alphabets that name fonts use for the Latin ones they look like, mostly
# the alphabets of the "fancy text" generators.
_LOOKALIKES = {
    ch: latin
    for latin, chars in {
        "a": "αΑаАΛλɑᎪᏗᗩᴧꪖəʌ₳คꍏꋬᎯⲀⲁⲖⲗᥲ卂丹ムﾑႩ", "b": "βΒвВßẞᏰᏴᗷɮცꌃꃳ๒乃ᑲႪⴊ", "c": "ϲсСᏟᑕᄃፈᥴꉓꉔς匚Ꮸ", "d": "ԁᎠᗪᕲᦔꀸ꒯๔მ",
        "e": "εΕеЕєЄΣɛᎬᏋᗴꫀɘҽΞꍟꏂᥱⲈⲉ乇", "f": "ϝғҒᎦᖴʄᠻꎇꊰ千", "g": "ɡᎶᏀᧁᘜꁅꍌᏩ", "h": "ΗнНһҺԋᎻᏂᕼꫝɧђꃅꁝ卄んჄհ",
        "i": "ɩιΙіІıᎥᏆꀤ꒐เⵊⲒⲓ", "j": "јЈᎫᒍꀭ꒻ןנフ", "k": "κΚкКᏦᛕꀘҜӄქⲔⲕ", "l": "ӏᏞᒪꪶʅƖɭꮭ꒒ㄥⳐⳑᄂ",
        "m": "ΜмМᎷᗰʍꪑꎭꂵ๓ม爪ო", "n": "ηΝпПиИπᏁᑎꪀหռꈤꋊŋภ几ᥒႶ刀នո", "o": "οΟоОσθΘᎾꪮʘօꂦꄲ๏ӨᎧⲞⲟㄖტ",
        "p": "ρΡрРᎮᏢᑭᴩ℘քꉣק卩Ꮅ", "q": "զꆰᑫɊɋ", "r": "яЯгГᏒᖇཞꋪ尺", "s": "ѕЅᏕᏚᔕՏ§ֆꌗꇙร᥉丂Ƨ⳼⳽", "t": "τΤтТᎢᏖՇ꓄ㄒ",
        "u": "υцЦᏬᑌʊᙈꪊꪇꀎ꒤ยㄩս", "v": "νѵѴᏉᐯꪜ℣ꃴ꒦ש", "w": "ωшШщЩᏇᎳᗯա᭙ꅏꅐฬ山", "x": "χΧхХ᙭᥊ጀꊼꉧא乂",
        "y": "γΥуУүҮᎩᎽɣꌩꌦꪗץㄚყⲨⲩ丫", "z": "ΖᏃፚꁴ乙չ", "ae": "æÆ", "oe": "œŒ",
    }.items()
    for ch in chars
}  # fmt: skip
# Chinese, Japanese and Hangul shapes in _LOOKALIKES. They are also decoration ("乂Riya乂"),
# so they only count right against another letter.
_EAST_ASIAN_LETTERS = re.compile("[卂丹乃匚乇千卄んフㄥ爪几刀ㄖ卩尺丂ㄒㄩ山乂ㄚ乙丫ムᄂ丨]")
# Alphabets that are somebody's own writing: a word wholly in one is a word, not a font.
_REAL_SCRIPTS = {"GREEK", "CYRILLIC", "THAI", "GEORGIAN", "ARMENIAN", "HEBREW", "KHMER", "HANGUL",
                 "CJK", "KATAKANA", "HIRAGANA", "KATAKANA-HIRAGANA", "BOPOMOFO"}  # fmt: skip
_EAST_ASIAN = {"HANGUL", "CJK", "KATAKANA", "HIRAGANA", "KATAKANA-HIRAGANA", "BOPOMOFO"}
# Money and maths signs written for letters: "d€€p", "Y∆SHIK∆". Only next to a letter.
_SIGN_LETTERS = dict(zip("€£¥∆∂¢₵₣₲₭₥₦₱₴₮₩฿", "eeyadccfgkmnpstwb"))
_SIGN_LETTER = re.compile(f"(?<=[a-z])[{''.join(_SIGN_LETTERS)}]|[{''.join(_SIGN_LETTERS)}](?=[a-z])")
_FLAG = re.compile("[\U0001f1e6-\U0001f1ff]{2}")  # two regional letters side by side draw a flag
_SIGNS = re.compile("[™℠©®]")  # decoration, though ™ would decompose to "TM"
_SPELT_OUT = re.compile(r"(?<![a-z0-9])[a-z](?:[^a-z0-9]+[a-z](?![a-z0-9])){3,}")
_DIGIT_LETTERS = str.maketrans("013457", "oieast")


@cache
def _latin(ch: str) -> str:
    """One decomposed character as Latin letters: "ʀ" -> "r", "🅰" -> "a". Marks vanish, the rest is a space."""
    if ch.isascii() or ch in _SIGN_LETTERS:  # signs wait until their neighbours are known
        return ch
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):  # accents, strike-throughs, zero-width joiners
        return ""
    for form in (ch, ch.upper()):  # Cherokee has small letters too, "Ꮪ" and "ꮪ"
        if form in _LOOKALIKES:
            return _LOOKALIKES[form]
    styled = _STYLED.fullmatch(unicodedata.name(ch, ""))
    return styled[1] if styled else " "


def _fold_word(word: str) -> str:
    """A word in Latin letters, unless it is wholly in a real alphabet: "Иван" is a real word, not a font."""
    # Boxed and flag letters are symbols, not alphabetic, but they are letters here too.
    scripts = {unicodedata.name(ch, "").split(" ")[0] for ch in word if ch.isalpha() or _latin(ch).isalpha()}
    if scripts and scripts <= _REAL_SCRIPTS and (len(scripts) == 1 or scripts <= _EAST_ASIAN):
        return " "

    def loose(match: re.Match[str]) -> str:  # a shape with no other letter against it
        i = match.start()
        near = word[max(i - 1, 0) : i] + word[i + 1 : i + 2]
        if match[0] == "丨":  # also a divider, a letter only among other shapes
            return "i" if len(_EAST_ASIAN_LETTERS.findall(word)) > 1 else " "
        return match[0] if any(ch.isalpha() and ch != match[0] for ch in near) else " "

    return "".join(map(_latin, _EAST_ASIAN_LETTERS.sub(loose, word)))


def _join_spelt_out(match: re.Match[str]) -> str:
    """ "s o u r a d e e p   d a s" -> "souradeep das": gaps wider than the narrowest part words."""
    gaps = re.findall(r"[^a-z]+", match[0])
    narrow = min(map(len, gaps))
    return re.sub(r"[^a-z]+", lambda gap: " " if len(gap[0]) > narrow else "", match[0])


def _fold(text: str) -> str:
    """Lowercase ASCII, digits and punctuation kept, with styled, lookalike and spelt-out letters made plain."""
    text = ARABIC_WORD.sub(_read_arabic, unicodedata.normalize("NFC", text))
    text = _INDIC_SPELT_OUT.sub(_join_syllables, text)
    text = _SIGNS.sub(" ", _FLAG.sub(" ", romanize(text)))
    text = unicodedata.normalize("NFKD", text.replace("\ufeee", "g"))  # "ﻮ" is a font's "g"
    plain = "".join(w if w.isspace() else _fold_word(w) for w in re.split(r"(\s+)", text)).lower()
    plain = plain.replace("€e", "ce")  # "₱ɌƗ₦€Ɇ" is "prince": before an "e" the euro is a C
    plain = _SIGN_LETTER.sub(lambda sign: _SIGN_LETTERS[sign[0]], plain)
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
    spelt out one by one are joined, Indian, Arabic and Urdu names are spelt in Latin, accents drop, the rest is a space."""
    return re.sub(r"[^a-z]+", " ", _fold(text))


_ROLLS_SURE = 0.1  # the rolls settle a name when at most this share is the other gender
_ROLLS_ENOUGH = 200  # ... out of at least this many records
_WORLD_EVEN = 0.1  # a world share this close to even, with no roll records, says nothing
# Bengali men's names that the tables lack, call even or have wrong, and endings only men's names have.
_BENGALI_MEN = {"abhra", "abir", "agnibha", "arghya", "ayan", "kuntal", "ritam", "satyaki", "soura"}
_BENGALI_MEN_ENDINGS = ("brata", "endu")  # Debabrata, Subrata, Krishnendu
_LIST_MISTAKES = {"agnibha"}  # labelled a woman's name, but it is a man's
_LIST_SHARE = {"f": 0.88, "m": 0.12}  # about nine in ten of the lists' labels match the other tables
# Ways one name is spelt differently in Latin letters.
_VARIANTS = (
    ("ee", "i"), ("oo", "u"), ("ou", "au"), ("au", "ou"), ("sh", "s"), ("s", "sh"), ("w", "v"),
)  # fmt: skip
_VARIANT_LETTERS = 5  # the shortest name looked up under other spellings
_SHARED_ENDING = 3  # names that must share a 4-letter ending before the lists' endings count


def female_share(name: str) -> float | None:
    """The female share for a first name, or None if neither table has it.

    The electoral rolls give counts (smoothed here), WGND a share. Where the rolls are clear
    about a name with enough records, they win: Joy and Anik are men's names in India
    whatever they are elsewhere. Otherwise, with both, their mean. A stretched spelling
    ("Niirmalya", "Riyaaa") is read as the plain one when only that is known.

    The name lists give one label with no counts, so they only speak where the tables can't
    say (see _listed_share).
    A world share about even with no roll records ("Srijita") is a gap, not a mixed name.
    """
    # "anamikaa" is Anamika, whom the rolls know well, whatever the world table has for it.
    plain = re.sub(r"([aeiou])\1+$", r"\1", name)  # vowels only: "Bill" is not "Bil"
    if name not in name_table() and sum(name_table().get(plain, (0, 0))) >= _ROLLS_ENOUGH:
        name = plain
    for spelling in _spellings(name):
        if _bengali_man(spelling):
            return _LIST_SHARE["m"]
        share = _table_share(spelling)
        if share is None or 1 - THRESHOLD < share < THRESHOLD:
            if (listed := _listed_share(spelling)) is not None:
                return listed
            if share is not None and spelling not in name_table() and abs(share - 0.5) <= _WORLD_EVEN:
                continue
        if share is not None:
            return share
    return None


def _bengali_man(name: str) -> bool:
    """Whether a name is one of the Bengali men's names above, unless the rolls know it well."""
    known = name in _BENGALI_MEN or (len(name) > 6 and name.endswith(_BENGALI_MEN_ENDINGS))
    return known and sum(name_table().get(name, (0, 0))) < _ROLLS_ENOUGH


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
    ending = _ending_share(spelling) if _could_be_name(spelling) else None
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
    """Female share for a name the tables lack, from other spellings of it or else its ending.

    The roll names' endings are used where they are sure. Else they are averaged with the
    endings that include the name lists, if a few names share the last four letters: that
    reads "-deep" or "Debjeet" but not a brand such as "Arpic". A name the lists have wrong
    gets the rolls only, as the lists' endings learnt from that label too.
    """
    if not _could_be_name(name):
        return None
    rolls = _ending_share(name)
    if name in _LIST_MISTAKES:
        return rolls
    both = (rolls + _ending_share(name, lists=True)) / 2
    if (share := _variant_share(name, both)) is not None:
        return share
    shared = _suffixes(True).get(name[-4:], (0.0, 0))[1] if len(name) > 4 else 0
    return both if shared >= _SHARED_ENDING and not _decide(rolls, "pattern") else rolls


def _ending_share(name: str, lists: bool = False) -> float:
    """Female share of names with the same ending.

    Each longer ending refines the shorter one's estimate in proportion to how many
    names have it, so a rare but telling ending ("-rav", 13 names, all male) still counts.
    """
    endings = _suffixes(lists)
    share = 0.5
    for size in range(1, min(5 if lists else 4, len(name) - 1) + 1):
        total, count = endings.get(name[-size:], (0.0, 0))
        share = (total + _PRIOR_WEIGHT * share) / (count + _PRIOR_WEIGHT)
    return share


def _variant_share(name: str, ending: float) -> float | None:
    """The female share of the same name spelt another way: "koustav" -> "kaustav".

    One change at a time. Only spellings clearly of one gender count, they must all agree,
    and the name's own ending must not lean the other way. Short names are left alone, as
    one letter makes them a different name.
    """
    if len(name) < _VARIANT_LETTERS:
        return None
    variants = {
        name[: found.start()] + new + name[found.end() :]
        for old, new in _VARIANTS
        for found in re.finditer(old, name)
    }
    shares = [
        share
        for variant in sorted(variants)
        if (share := female_share(variant)) is not None and _decide(share, "pattern")
    ]
    if not shares or len({share > 0.5 for share in shares}) != 1:
        return None
    share = sum(shares) / len(shares)
    return share if (share - 0.5) * (ending - 0.5) >= 0 else None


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


def _well_known(word: str) -> bool:
    """A name for certain, not just a word the world table lists: "ankita", not "knight" or "has"."""
    label = name_lists().get(word)
    if label in ("f", "m"):
        return True
    return label is None and sum(name_table().get(word, (0, 0))) >= _ROLLS_ENOUGH


def _in_tables(word: str) -> bool:
    return word in name_lists() or word in name_table()


def _who(full_name: str | None) -> tuple[list[str] | None, bool]:
    """The words of a display name that say who it is, or None for a page. The flag is set when
    they are only the part before a tagline with page words: "Vivek Sharma | Travel" -> ["vivek", "sharma"].
    """
    text = full_name or ""
    words = _name_words(text)
    if _FAN_PAGE.intersection(letters(text).split()):  # "Rahul Verma | Fanpage"
        return None, False
    first = next((part for part in _SEPARATORS.split(text) if _name_words(part)), "")
    if len(_name_words(first)) <= 4 and _JOINED.search(_fold(first)):
        return None, False
    if not any(w in _NOT_NAMES for w in words):
        return words, False
    head = _name_words(first)
    # "Rohan official" and "Rohan Sen Official" are people, "Prayer Path Official" is a page:
    # only a name, alone or before a word the name tables have (a surname), loses "official".
    named = [w for w in head if w != "official"]
    if 1 <= len(named) <= 2 and female_share(named[0]) is not None and all(map(_in_tables, named[1:])):
        head = named
    if head == words or any(w in _NOT_NAMES for w in head):  # "Gamer Zone", "Riya Photography"
        return None, False
    return head, True


def _from_name(words: list[str]) -> Guess | None:
    """A guess from the display name's words, or None when they hold no known name."""
    if words and words[0] in _ORDINARY:
        # Skipped only for a sure name: "Your Ankita" is Ankita, "Red Bull" is nobody.
        words = list(dropwhile(_ORDINARY.__contains__, words))
        if not words or not _well_known(words[0]):
            return UNKNOWN
    if words and words[0] in _TITLES:
        return Guess(_TITLES[words[0]], 0.95, "name")
    # "Anil Kumar", "Jatinder Kaur": the word after a first name settles it.
    if len(words) >= 2 and words[1] in _MARKERS:
        return Guess(_MARKERS[words[1]], 0.95, "name")
    # "Sita Ram" is one name, written as two words; else the first word. Only the rolls can
    # say so: the world table has "priyadas" as a man, but Priya Das is Priya.
    joined = "".join(words[:2])
    for word in ([joined] if len(words) >= 2 and joined in name_table() else []) + words[:1]:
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


def _username_parts(username: str) -> list[str]:
    """The words of a username, lead words left out: "itz_miss.riya_07" -> ["riya"]."""
    plain = _SPELT_OUT.sub(_join_spelt_out, username.lower())  # "p.r.i.y.a"
    parts = []
    for part in re.split(r"[^a-z]+", _read_digits(plain)):
        if part not in name_table():  # "imtiaz" is a name, not "im" and "tiaz"
            for lead in _LEADS:
                if part.startswith(lead) and len(part) - len(lead) >= 4:
                    part = part[len(lead) :]
                    break
        if part and part not in _LEADS:
            parts.append(part)
    return parts


def _is_word(word: str) -> bool:
    """Whether a part of a username is an ordinary word or a page's word, whatever the tables say."""
    return word in _NOT_NAMES or word in _USERNAME_WORDS or name_lists().get(word) == "-"


def _whole_name(part: str) -> str | None:
    """The first name a whole username part is, stretched letters cut back, or None.

    "riyaa" -> "riya", "diipaa" -> "diipa". The world table is only asked about the part as
    written or with its last letter held: cut anywhere else, "diipaa" would become "dipa".
    """
    if part in _SURNAMES or _is_word(part):
        return None
    world = [part, re.sub(r"(.)\1+$", r"\1", part)]
    one_cut = [part[: m.start()] + part[m.start() + 1 :] for m in re.finditer(r"(?<=(.))\1", part)]
    for name in dict.fromkeys(world + one_cut + _spellings(part)):
        if len(name) < 3 or _is_word(name):
            continue
        if name in name_table() or name_lists().get(name) in ("f", "m"):
            return name
        if len(name) >= 4 and name in world and world_table().share(name) is not None:
            return name
    return None


def _username_names(username: str) -> list[list[tuple[str, str]]]:
    """Per username part, the known names it starts with (4+ letters, longest first) and what follows.

    Only the electoral-roll table is used to cut a part: the world table also lists words such
    as "fake" and "batch" as names, which usernames are full of.

    "riyasharma_07" -> [[(riyas, harma), (riya, sharma)]]
    """
    found = []
    for part in _username_parts(username):
        # "xx_gamer_99": "gamer" starts with "game", and "devil" with "devi"
        if part in _NOT_NAMES or part in _SURNAMES or part in _USERNAME_WORDS:
            continue
        splits = [(part[:end], part[end:]) for end in range(len(part), 3, -1) if part[:end] in name_table()]
        # A whole part the rolls lack but another table knows is that name: "aryan", not "arya"+"n".
        if splits and splits[0][1] and world_table().share(part) is not None:
            splits = [(part, "")]
        if splits:
            found.append(splits)
    return found


def _before_surname(username: str) -> str | None:
    """The first name just before a family name: "asmita_mishra08" -> "asmita".

    Also a family name glued on: "imranahammed9" -> "imran".
    """
    parts = _username_parts(username)
    for first, second in pairwise(parts):
        if second in _SURNAMES and (name := _whole_name(first)):
            return name
    for part in parts:
        for surname in sorted(_SURNAMES, key=lambda s: (-len(s), s)):
            head = part.removesuffix(surname)
            # A short surname is the end of too many words and names: "chandan", "amitabh".
            if len(surname) < 4 or head == part or len(head) < 4:
                continue
            # "riyasharma" may as well be riyas|harma, as the rolls know "riyas" too.
            longer = any(part[:end] in name_table() for end in range(len(head) + 1, len(part)))
            if not longer and (name := _whole_name(head)):
                return name
    return None


def _lone_name(username: str) -> str | None:
    """A part of a username that is wholly a name: "_imran_itz" -> "imran", "rohan.4am" -> "rohan".

    The world table lists many ordinary words, so a name only it knows must stand alone:
    not beside another word ("tractor_for_sale") or a page's word ("better_media").
    """
    parts = _username_parts(username)
    if any(p in _NOT_NAMES for p in parts):
        return None
    for part in parts:
        if len(part) >= 4 and (name := _whole_name(part)):
            alone = all(len(p) < 3 or p == part or p in _SURNAMES for p in parts)
            if alone or name in name_table() or name in name_lists():
                return name
    return None


def _from_username(username: str, words: list[str]) -> Guess | None:
    """A guess from the username: a name before a family name, then a name at the start of
    a part, then a part that is wholly a name."""

    def decide(name: str | None, source: str = "username") -> Guess | None:
        # "padma" in padmashreeq9 is only the start of the display name's "Padmashree".
        if name is None or any(w != name and w.startswith(name) for w in words):
            return None
        guess = _decide(female_share(name), source)
        # "miss.gloomy": whatever the word after "miss" is, it is not a man's name.
        if guess is None or (
            guess.gender == MALE and re.search(r"(?<![a-z])(?:miss|mrs)(?![a-z])", username.lower())
        ):
            return None
        return Guess(guess.gender, guess.confidence, "username")

    for first, second in pairwise(_username_parts(username)):
        if second in _MARKERS and _whole_name(first):  # "rohan_kumar"
            return Guess(_MARKERS[second], 0.9, "username")
    # A family name beside it shows the word is a name, so it is trusted like a display name.
    if guess := decide(_before_surname(username), "name"):
        return guess
    found = _username_names(username)
    for splits in found:
        for name, rest in splits:
            if rest in _MARKERS:  # "jatinderkaur"
                return Guess(_MARKERS[rest], 0.9, "username")
        # A part that is a whole name is that name: "deepak", not "deepa" and a "k".
        if splits[0][1] == "":
            splits = splits[:1]
        guesses = [g for name, _ in splits if (g := decide(name))]
        # Where the ways to split disagree (riyas|harma, riya|sharma), the part says nothing.
        if guesses and len({g.gender for g in guesses}) == 1:
            return guesses[0]
    # A name the rolls cut from a part has had its say.
    return None if found else decide(_lone_name(username))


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
    words, tagline = _who(person.full_name)
    if words is None:  # a page
        return UNKNOWN
    by_name = _from_name(words)
    if tagline:  # only a known name counts beside page words, not an ending or the username
        return by_name if by_name and by_name.source == "name" else UNKNOWN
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
