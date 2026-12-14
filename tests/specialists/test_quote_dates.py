"""Dates in de/fr/it/pt/es/ja/hi and numeric forms. An ambiguous numeric date is never guessed."""

import datetime as dt

import pytest

from keystone_agent.specialists.extract import quote_contains_date, quote_dates

D = dt.date(2027, 7, 9)


@pytest.mark.parametrize("text", [
    "9. Juli 2027", "09.07.2027", "9.7.2027", "le 9 juillet 2027", "9 luglio 2027", "9 de julho de 2027",
    "9 de julio de 2027", "9 July 2027", "July 9, 2027", "2027年7月9日", "7月9日", "2027/07/09", "2027-07-09",
    "9 de julio", "9 Juli", "9 जुलाई 2027",
])
def test_unambiguous_forms_state_the_date(text):
    assert quote_contains_date(text, D)


@pytest.mark.parametrize(("text", "d"), [
    ("1er juillet 2027", dt.date(2027, 7, 1)), ("31 décembre 2027", dt.date(2027, 12, 31)),
    ("15. März 2027", dt.date(2027, 3, 15)), ("1 दिसंबर 2027", dt.date(2027, 12, 1)),
    ("25/07/2027", dt.date(2027, 7, 25)), ("07/25/2027", dt.date(2027, 7, 25)), ("5/5/2027", dt.date(2027, 5, 5)),
    ("20 agosto 2027", dt.date(2027, 8, 20)), ("2 août 2027", dt.date(2027, 8, 2)),
])
def test_more_forms(text, d):
    assert quote_contains_date(text, d)


@pytest.mark.parametrize("text", [
    "07/09/2027",  # 7 September or 9 July
    "09.07.2028", "9 de julio de 2028", "2028年7月9日", "9. Juli 2028", "10.07.2027", "9 août 2027",
])
def test_ambiguous_or_different_dates_are_not_the_date(text):
    assert not quote_contains_date(text, D)


def test_ambiguous_slash_date_counts_as_two_dates_so_one_date_checks_refuse_it():
    assert len(quote_dates("07/09/2027")) == 2
    assert quote_dates("25/07/2027") == {(7, 25)}


@pytest.mark.parametrize("text", ["9. Juli 2027", "le 9 juillet 2027", "9 जुलाई 2027", "09.07.2027", "2027年7月9日"])
def test_forms_are_found_as_dates(text):
    assert quote_dates(text) == {(7, 9)}


def test_two_dates_in_other_languages_are_two():
    assert len(quote_dates("Versand am 9. Juli 2027, Rest am 16.07.2027")) == 2


@pytest.mark.parametrize("text", [
    "出荷は2027-07-09です", "出荷は2027/07/09に", "发货日期是2027-07-09。", "納品は09.07.2027に", "発送は9 July 2027に",
    "は9 Julyに",
])
def test_cjk_text_next_to_a_date_does_not_hide_it(text):
    assert quote_contains_date(text, D)
    assert quote_dates(text)


def test_digits_still_bound_a_numeric_date():
    assert not quote_dates("PO-12027-07-09")  # a longer digit run is not an ISO date
    assert not quote_dates("12027-07-099")


@pytest.mark.parametrize("text", [
    "We will ship on Jan. 15, 2027.", "We will ship on Jan. 15.", "Ship 15 Jan. 2027.", "JAN. 15th, 2027",
])
def test_abbreviated_month_with_a_dot_is_a_date(text):
    assert quote_contains_date(text, dt.date(2027, 1, 15)) and quote_dates(text) == {(1, 15)}


def test_dotted_month_keeps_its_year_and_a_sentence_end_is_not_a_date():
    assert not quote_contains_date("Ship 15 Jan. 2026.", dt.date(2027, 1, 15))
    assert not quote_contains_date("Ship Jan. 15, 2026.", dt.date(2027, 1, 15))
    assert quote_contains_date("Ships Jan 15. 2000 units.", dt.date(2027, 1, 15))
    assert quote_dates("Sept. 15, not Jan. 22") == {(9, 15), (1, 22)}  # two dates: never one promise
    assert quote_dates("We ship Jan. 15 subject to approval") == quote_dates("Jan. 15 2027") == {(1, 15)}
    for s in ("Ready in March. 15 units remain.", "Ready in May. 15 units remain.", "Ready in Mar. 15 units remain.",
              "We ship Aug. 8 pallets.", "In stock Jun. 12  VFDs left."):  # a quantity, not a day
        assert quote_dates(s) == set()


def test_dotted_month_does_not_cut_the_sentence_or_hide_a_hedge():
    from keystone_agent.specialists.extract import commitment_hedges, sentence_of

    body = "We ship 15 Jan. 2027 subject to approval. Thanks."
    assert sentence_of(body, "15 Jan.") == "We ship 15 Jan. 2027 subject to approval."
    assert sentence_of("We missed 15 Jan. New date is 22 Jan.", "22 Jan.") == "New date is 22 Jan."
    assert commitment_hedges("It ships about Jan. 15")[0] == "tentative"
