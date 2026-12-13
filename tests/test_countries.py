"""Флаги и русские названия стран."""

from app.countries import flag, ru_name


def test_flag_for_two_letter_code():
    assert flag("fr") == "🇫🇷"
    assert flag("DE") == "🇩🇪"


def test_flag_empty_for_unknown():
    assert flag("") == ""
    assert flag("us-east") == ""
    assert flag("x") == ""


def test_ru_name_known_and_fallback():
    assert ru_name("fr") == "Франция"
    assert ru_name("zz", "Zedland") == "Zedland"
