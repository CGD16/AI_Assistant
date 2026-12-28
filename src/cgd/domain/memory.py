"""Recognises whether the user wants the memory to change, without relying on the model."""

import re

REQUEST = re.compile(
    r"""
    \bmerk(e|t|en|st)?\b | \bgemerkt\b | \bbehalt(e|en)?\b | \bgedächtnis\b
    | \bpräge?\ dir\b | \b(notiere?|speichere?)\ (es\ |das\ )?dir\b
    | \bvergiss\ (das\ |es\ |bitte\ )*(nicht|nie)
    | \bremember\b | \bkeep\ in\ mind\b | \b(don't|do\ not|never)\ forget\b
    | \b(to|in|from)\ (your\ |the\ )?memory\b(?!-) | \bmemori[sz]e\b
    """,
    re.VERBOSE | re.IGNORECASE,
)
CLAIM = re.compile(r"\bmerke\ (ich\ )?mir\b|\bmir\b[^.!?\n]{0,30}\bgemerkt\b", re.IGNORECASE)
FORGET = re.compile(r"\bvergiss\b|\bvergessen\ sollst\b|\bforget\b", re.IGNORECASE)


def asks_to_remember(question: str) -> bool:
    return REQUEST.search(question) is not None


def asks_to_forget(question: str) -> bool:
    return FORGET.search(question) is not None and not asks_to_remember(question)


def claims_to_remember(answer: str) -> bool:
    return CLAIM.search(answer) is not None
