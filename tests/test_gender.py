"""Gender guesses from names, usernames and bios, and the corrections that override them."""

import json

import pytest
from typer.testing import CliRunner

from instatree.cli import app, graph_data
from instatree.gender import FEMALE, MALE, female_share, guess, letters, name_lists, name_table, pattern_share
from instatree.models import Network, Person
from instatree.store import Store


def g(username="someone", full_name=None, bio=None, fix=None):
    return guess(Person("1", username, full_name=full_name, bio=bio), fix)


def test_name_table_is_bundled():
    table = name_table()
    assert len(table) > 40_000
    female, male = table["priya"]
    assert female > male


@pytest.mark.parametrize(
    ("full_name", "expected"),
    [
        ("Priya Sharma", FEMALE),
        ("Rahul Verma", MALE),
        ("𝓟𝓻𝓲𝔂𝓪 𝓢𝓲𝓷𝓰𝓱", FEMALE),  # styled letters
        ("Anil Kumar", MALE),  # the word after the first name
        ("Jatinder Kaur", FEMALE),
        ("Smt Seema", FEMALE),  # a title
        ("Sita Ram", MALE),  # one name in two words
    ],
)
def test_display_names(full_name, expected):
    result = g(full_name=full_name)
    assert result.gender == expected
    assert result.source == "name"


@pytest.mark.parametrize(
    ("username", "expected"),
    [
        ("riya.sharma_07", FEMALE),
        ("its_rahul.k", MALE),
        ("iamsandeep", MALE),
        ("priyankasingh", FEMALE),
        ("jatinderkaur", FEMALE),
        ("fake_deepak59", MALE),  # a whole name, though "deepa" starts it
        ("neha.k", FEMALE),
        ("xx_gamer_99", None),
        ("riyasharma", None),  # riya|sharma or riyas|harma: too unsure to say
    ],
)
def test_usernames(username, expected):
    assert g(username=username).gender == expected


def test_bio_pronouns_beat_the_name():
    assert g(full_name="Rahul", bio="she/her ✨ · DU").gender == FEMALE
    assert g(full_name="Priya", bio="he / him").gender == MALE
    assert g(full_name="Priya", bio="she/her and he/him").source == "name"  # both: no signal


def test_names_missing_from_the_table_use_their_ending():
    assert g(full_name="Raghvansh Mehta").gender == MALE  # in neither table
    assert g(full_name="Raghvansh Mehta").source == "pattern"
    assert pattern_share("bkdq") is None  # no vowel: not a name
    assert g(full_name="Travel Diaries").gender is None  # a page, not a person
    assert g(username="bkdq_dugout", full_name="BKDQ Dugout").gender is None


def test_a_username_prefix_never_overrides_a_longer_display_name():
    # "padma" is female, but this display name's word is "Padmashree".
    assert g(username="padmashreek09", full_name="Padmashree K").source != "username"


def test_unsure_names_are_unknown():
    result = g(full_name="Sri")  # about 60/40 in the rolls
    assert result.gender is None
    assert result.confidence == 0


def test_corrections_win():
    assert g(full_name="Priya", fix=MALE).gender == MALE
    assert g(full_name="Priya", fix=MALE).source == "fix"
    assert g(full_name="Priya", fix="unknown").gender is None


def test_store_saves_and_clears_corrections(tmp_path):
    store = Store(tmp_path / "t.db")
    store.fix_gender("1", "male")
    store.fix_gender("2", "unknown")
    assert store.gender_fixes() == {"1": "male", "2": "unknown"}
    store.fix_gender("1", None)
    assert store.gender_fixes() == {"2": "unknown"}
    with pytest.raises(ValueError):
        store.fix_gender("1", "other")
    store.close()


def test_viewer_data_carries_the_guess():
    people = {"1": Person("1", "seed"), "2": Person("2", "riya.s", full_name="Riya")}
    net = Network("1", "hub", people, {"2": {"1"}}, {"2"}, set())
    nodes = {n["id"]: n for n in graph_data(net, gender_fixes={"1": "male"})["nodes"]}
    assert (nodes["2"]["gender"], nodes["2"]["gender_from"]) == (FEMALE, "name")
    assert 0.75 <= nodes["2"]["gender_p"] <= 1
    assert (nodes["1"]["gender"], nodes["1"]["gender_from"]) == (MALE, "fix")


def test_gender_command(tmp_path):
    db = tmp_path / "t.db"
    store = Store(db)
    store.put_person(Person("9", "padmashreek09", full_name="Padmashree K"))
    store.close()
    runner = CliRunner()
    result = runner.invoke(app, ["gender", "@padmashreek09", "male", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert Store(db).gender_fixes() == {"9": "male"}
    assert runner.invoke(app, ["gender", "padmashreek09", "clear", "--db", str(db)]).exit_code == 0
    assert Store(db).gender_fixes() == {}
    assert runner.invoke(app, ["gender", "nobody", "male", "--db", str(db)]).exit_code == 1


def test_demo_graph_has_guesses(tmp_path):
    assert CliRunner().invoke(app, ["demo", "--out", str(tmp_path)]).exit_code == 0
    nodes = json.loads((tmp_path / "graph.json").read_text(encoding="utf-8"))["nodes"]
    genders = {n["gender"] for n in nodes}
    assert {FEMALE, MALE, None} <= genders


def test_the_world_table_knows_names_the_electoral_rolls_lack():
    # Bengali names were missing from the electoral-roll table.
    for name in ("Sagnik Ghosh", "Dr. Arnab Sen", "Aritra Bose", "Snigdha Roy"):
        assert g(full_name=name).source == "name", name
    assert g(full_name="Sagnik Ghosh").gender == MALE
    assert g(full_name="Snigdha Roy").gender == FEMALE
    # Where the rolls are noisy (Sumit: 27% female records), the world table pulls it right.
    assert g(full_name="Sumit").gender == MALE


def test_surnames_and_page_words_do_not_decide():
    assert g(full_name="Soumi Paul").gender == FEMALE  # her name's ending, not "Paul"
    assert g(full_name="Priya Singh").gender == FEMALE  # Singh only helps unknown names
    assert g(full_name="Qwrtz Singh").gender == MALE
    assert g(full_name="Qwrtz Bai").gender == FEMALE
    assert g(full_name="Gamer Zone").gender is None
    assert g(username="fake_priya1").gender == FEMALE  # "fake" is in the world table, not a name


@pytest.mark.parametrize(
    ("written", "plain"),
    [
        ("প্রদীপ্ত রায়", "pradipta ray"),  # Bengali; a word ending in a cluster keeps its "a"
        ("সৌমিলী দাস", "saumili das"),  # a two-part vowel sign stays whole
        ("রিয়া", "riya"),  # a letter with a nukta
        ("राहुल शर्मा", "rahul sharma"),  # Devanagari
        ("ਹਰਪ੍ਰੀਤ ਕੌਰ", "haraprit kaur"),  # Gurmukhi
    ],
)
def test_names_in_indian_scripts_are_read(written, plain):
    assert letters(written).strip() == plain


def test_names_in_indian_scripts_get_guesses():
    assert g(full_name="প্রদীপ্ত রায়").gender == MALE
    assert g(full_name="স্নেহা").gender == FEMALE
    assert g(full_name="राहुल शर्मा").gender == MALE


def test_stretched_spellings_and_clear_roll_counts():
    assert g(full_name="Niirmalya Maanddal").gender == MALE  # read as Nirmalya
    assert g(full_name="Riyaaa").gender == FEMALE
    # Joy is mostly a woman's name elsewhere, but the rolls are clear it is a man's name in India.
    assert g(full_name="Joy Sahu").gender == MALE


def test_a_username_name_the_rolls_lack_is_read_whole():
    # The rolls know "arya" but not "aryan"; the world table knows "aryan".
    assert g(username="_im.aryan7_", full_name="_aruu_").gender == MALE


def test_page_names_never_get_a_gender():
    assert g(full_name="doreamon world").gender is None
    assert g(full_name="The Overrated Bangali").gender is None


@pytest.mark.parametrize(
    ("written", "plain"),
    [
        ("ᴘʀɪʏᴀɴꜱʜᴜ ᴍɪꜱʜʀᴀ", "priyanshu mishra"),  # small capitals
        ("🅼🅰🅽🅾🅹", "manoj"),  # boxed letters
        ("ⒶⓇⓃⒶⒷ", "arnab"),
        ("🇸 🇦 🇾 🇦 🇳", "sayan"),  # flag letters, spaced out
        ("Riya 🇮🇳", "riya"),  # a real flag is not "in"
        ("ᏗᎷᎥᏖ ᏦᏬᎷᏗᏒ", "amit kumar"),  # Cherokee lookalikes
        ("Sσυʋιƙ Mαɳɳα", "souvik manna"),  # Greek lookalikes and hooks
        ("A̶r̶i̶t̶r̶a̶", "aritra"),  # struck through
        ("~$hìvâm®~", "shivam"),
        ("r@hul", "rahul"),
        ("Priya★Sharma", "priya sharma"),  # a symbol parts words
        ("꧁☆Riya☆꧂", "riya"),
        ("Onsidian™", "onsidian"),
        ("S O U R A D E E P   D A S", "souradeep das"),  # spelt out, wider gap between words
        ("l.a.k.i  s.a.h.u", "laki sahu"),
        ("A P J Kalam", "a p j kalam"),  # initials stay apart
        ("Иван", ""),  # a real Cyrillic word is not a font
    ],
)
def test_fonts_and_symbols_are_read(written, plain):
    assert letters(written).strip() == plain


def test_fonts_and_symbols_get_guesses():
    assert g(full_name="ᴘʀɪʏᴀ").gender == FEMALE
    assert g(full_name="🅼🅰🅽🅾🅹").gender == MALE
    assert g(username="p.r.i.y.a").gender == FEMALE


def test_pronouns_in_the_display_name_count():
    assert g(full_name="~ §h@¥. she/her").gender == FEMALE


def test_name_lists_fill_gaps_only():
    assert len(name_lists()) > 40_000
    assert g(full_name="Ankan Banik").gender == MALE  # in no other table
    assert g(full_name="Piyali Manna").gender == FEMALE
    # A label the name's ending speaks against is not used.
    assert name_lists()["tiyasa"] == "f"
    assert g(full_name="Tiyasa").gender is None
    # Nor is a known mistake in the lists.
    assert name_lists()["agnibha"] == "f"
    assert g(full_name="Agnibha Biswas").gender != FEMALE
    assert g(full_name="Priya").gender == FEMALE


def test_an_even_world_share_without_roll_records_is_a_gap():
    assert "srijita" not in name_table()
    assert female_share("srijita") is None
    assert g(full_name="Srijita Das").source == "pattern"
    assert g(full_name="Srijita Das").gender == FEMALE


def test_ordinary_words_are_not_guessed_by_their_ending():
    assert g(full_name="Football Challenge").gender is None
    assert g(full_name="Physics Planet").gender is None


def test_leading_fillers_are_skipped():
    assert g(full_name="Itz_Archit").gender == MALE
    assert g(full_name="itz Riya").gender == FEMALE
    assert g(full_name="Not Funny").gender is None


def test_digits_stand_for_letters_only_in_known_names():
    assert g(username="mr_v1shal_01").gender == MALE
    assert g(username="ur_.s1ya_").gender == FEMALE
    assert g(full_name="V1shal").gender == MALE
    assert g(username="bjp4india").gender is None
    assert g(username="priya1sharma").gender == g(username="priya_sharma").gender == FEMALE
