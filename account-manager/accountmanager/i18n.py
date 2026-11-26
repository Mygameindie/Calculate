"""Thai (default) and English translations for every user-visible string."""

from __future__ import annotations

from .i18n_catalog import EN, TH

LANGUAGES = {"th": TH, "en": EN}
_current = "th"


def set_language(lang: str | None) -> None:
    global _current
    if lang in LANGUAGES:
        _current = lang


def language() -> str:
    return _current


def tr(key: str, lang: str | None = None, **params) -> str:
    cat = LANGUAGES.get(lang or _current, TH)
    text = cat.get(key)
    if text is None:
        text = EN.get(key, key)
    if params:
        try:
            return text.format(**params)
        except (KeyError, IndexError, ValueError):
            return text
    return text
