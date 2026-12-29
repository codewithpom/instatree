"""Gender guesses from names, usernames and bios, and the corrections that override them."""

import json

import pytest
from typer.testing import CliRunner

from instatree.cli import app, graph_data
from instatree.gender import FEMALE, MALE, guess, name_table, pattern_share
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
    assert g(full_name="Aarav Mehta").gender == MALE
    assert g(full_name="Aarav Mehta").source == "pattern"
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
