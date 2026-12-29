"""Gender guesses for hard cases: names only in usernames, people against pages, scripts, fonts, rare names.

The accounts are made up. A wrong guess is worse than none, so each group also has cases that stay unknown.
"""

import pytest

from instatree.gender import FEMALE, MALE, guess, letters
from instatree.models import Person


def g(username="0", full_name=None, bio=None):
    return guess(Person("1", username, full_name=full_name, bio=bio)).gender


# Names in usernames


@pytest.mark.parametrize("full_name", [None, "", "🌙", "~A🌷"])
@pytest.mark.parametrize(
    ("username", "expected"),
    [
        ("asmita_mishra08", FEMALE),
        ("m.anvisha", FEMALE),
        ("__.anamikaa.__", FEMALE),  # a stretched spelling
        ("trishitaa_", FEMALE),
        ("_rahull_07", MALE),
        ("itz_tanmoy_99", MALE),
        ("ankan.banik", MALE),  # only the name lists know Ankan
    ],
)
def test_names_in_usernames_when_the_display_name_says_nothing(username, expected, full_name):
    assert g(username, full_name) == expected


@pytest.mark.parametrize(
    "username",
    [
        "hillcity",
        "foodforshots",
        "nimbuslabs.in",
        "ai_tools_daily",
        "batch_2027",
        "the_quote_store",
        "cricket_updates",
        "dark_shadow_43",
        "not.a.robot",
        "moonlight.x",
        "bjp4india",
    ],
)
def test_words_in_usernames_are_not_names(username):
    assert g(username) is None


def test_a_clear_display_name_beats_the_username():
    assert g("priya_fanclub", "Rahul Verma") == MALE


# People against pages


@pytest.mark.parametrize(
    ("full_name", "expected"),
    [
        ("Vivek Sharma   | Travel Creator ✈️", MALE),
        ("Priya Das | Food & Travel", FEMALE),
        ("Rahul Sen || Kolkata Vlogger || Travel", MALE),
        ("Sneha Roy • Photography", FEMALE),
        ("𝙍𝙖𝙝𝙪𝙡 𝙎𝙚𝙣 | 𝙏𝙧𝙖𝙫𝙚𝙡 🗺️", MALE),
        ("CUTE GIRL RIYA 🥰", FEMALE),
    ],
)
def test_a_person_with_a_job_after_a_separator_is_a_person(full_name, expected):
    assert g(full_name=full_name) == expected


@pytest.mark.parametrize(
    "full_name",
    [
        "QVX Studio",
        "Paper Craft Blend",
        "Lumen Studio • AI Characters",
        "Rahul Verma Fans",
        "Rahul Verma / FAN PAGE",
        "Rahul Verma | Fan Page",
        "Riya Photography",
        "Salt and Pepper | Stage Comedy",
        "Not Funny | Stickers",
        "9-Minute Crafts",
        "The Madrid Views",
        "Spoken English App",
        "City Updates",
    ],
)
def test_pages_have_no_gender(full_name):
    assert g(full_name=full_name) is None


# Scripts and fonts


@pytest.mark.parametrize(
    ("full_name", "expected"),
    [
        ("محمد علی", MALE),
        ("أحمد", MALE),
        ("فاطمة", FEMALE),
        ("فاطمہ", FEMALE),  # Urdu spelling
        ("عائشة", FEMALE),
    ],
)
def test_common_names_in_arabic_script(full_name, expected):
    assert g(full_name=full_name) == expected


def test_unknown_words_in_arabic_script_give_no_guess():
    assert g(full_name="كتاب") is None  # "book"; its vowels are not written


@pytest.mark.parametrize(
    ("written", "plain"),
    [
        ("ᑭᖇɨᎩᗩ", "priya"),
        ("ᠻꪶꪮ᭙ꫀ𝘳", "flower"),
        ("RႩქiႪ", "rakib"),  # Georgian letters inside a Latin word
        ("卂几Ҝ卂几", "ankan"),
        ("ꋬꋊꀘꋬꋊ", "ankan"),
    ],
)
def test_more_generator_fonts_are_read(written, plain):
    assert letters(written).strip() == plain


@pytest.mark.parametrize("word", ["გიორგი", "Արմեն", "Иван", "Νίκος", "สวัสดี", "보이시", "茉莉花"])
def test_words_in_a_real_script_are_not_fonts(word):
    assert letters(word).strip() == ""


def test_spelt_out_names_in_indian_scripts_are_joined():
    assert letters("রি.য়া").strip() in ("riya", "ri ya")  # two pieces are too few to be sure
    assert letters("আ.দি.ত্.য").strip().replace(" ", "") == letters("আদিত্য").strip()
    assert len(letters("আ.দি.ত্.য").split()) == 1
    assert len(letters("আমরা দুই বন্ধু").split()) == 3  # a phrase stays words


# Names the tables lack


@pytest.mark.parametrize(
    ("full_name", "expected"),
    [
        ("Koustav Sen", MALE),
        ("Rhishav Sen", MALE),
        ("Archisman Sen", MALE),
        ("Arkadeep Sen", MALE),
        ("Debabrata Sen", MALE),
        ("Raktendu Sen", MALE),
        ("Subrata Sen", MALE),
        ("Satyaki Sen", MALE),
        ("Arghya Sen", MALE),
        ("Abir Sen", MALE),
        ("Sreeparna Sen", FEMALE),
        ("Srijita Sen", FEMALE),
    ],
)
def test_bengali_names_the_tables_lack(full_name, expected):
    assert g(full_name=full_name) == expected


@pytest.mark.parametrize("word", ["Quolnix", "Darkness", "Oakwood", "Marketing", "Monkey", "Football"])
def test_brands_and_words_are_not_names(word):
    assert g(full_name=word) is None


@pytest.mark.parametrize("name", ["Lucky", "Baby", "Krishna"])
def test_names_used_by_both_stay_unknown(name):
    assert g(full_name=name) is None


@pytest.mark.parametrize(
    ("full_name", "expected"), [("Priya Das", FEMALE), ("Priya Ram", FEMALE), ("Sita Ram", MALE)]
)
def test_two_words_are_one_name_only_when_the_rolls_say_so(full_name, expected):
    assert g(full_name=full_name) == expected


def test_a_word_is_not_cut_into_a_name():
    assert g("devil_9") is None  # not Devi


def test_only_stretched_vowels_are_cut_from_a_name():
    assert g(full_name="Anamikaa") == FEMALE
    assert g(full_name="Bill") == MALE
