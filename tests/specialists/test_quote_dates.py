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
