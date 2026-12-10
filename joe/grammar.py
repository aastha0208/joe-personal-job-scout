"""Conservative proofreading rules for résumé wording."""

import re
from functools import lru_cache

from spellchecker import SpellChecker


PAST_TENSE = {
    "build": "built", "create": "created", "define": "defined", "deliver": "delivered",
    "design": "designed", "develop": "developed", "drive": "drove", "establish": "established",
    "grow": "grew", "improve": "improved", "increase": "increased", "launch": "launched",
    "lead": "led", "manage": "managed", "own": "owned", "partner": "partnered",
    "prioritize": "prioritized", "reduce": "reduced", "run": "ran", "ship": "shipped",
}
PAST_VERBS = set(PAST_TENSE.values())
PRESENT_TO_PAST = {
    **PAST_TENSE,
    **{verb + ("es" if verb.endswith(("ch", "sh", "s", "x", "z")) else "s"): past
       for verb, past in PAST_TENSE.items()},
}
SENTENCE_START = re.compile(r"(?:^|[.!?]\s+|\n)[\s•*–-]*([a-z]+)", re.IGNORECASE)
COORDINATED_VERB = re.compile(r"\b(and|then)\s+([a-z]+)\s+(?:a|an|the|our|its|their)\b", re.IGNORECASE)
DOUBLED_WORD = re.compile(r"\b([a-z]+)\s+\1\b", re.IGNORECASE)
DOUBLED_PUNCTUATION = re.compile(r"([,;:])\1+")
MISSING_SPACE = re.compile(r"\b[a-z]+[,;](?=[a-z])", re.IGNORECASE)
LONG_WORD = re.compile(r"\b[a-z]{4,}\b", re.IGNORECASE)
SPELLING_WORD = re.compile(r"(?<!\w)[^\W\d_]+(?:['’][^\W\d_]+)*(?!\w)")
LINK_OR_EMAIL = re.compile(r"(?:https?://|www\.)\S+|\S+@\S+", re.IGNORECASE)
CANADIAN_VARIANTS = (
    (re.compile(r"is(e[ds]?|ing|ation(?:s)?)\b"), r"iz\1"),
    (re.compile(r"\b(col|behavi|fav|hon|lab|neighb)our"), r"\1or"),
    (re.compile(r"\b(cent|metr|theat|lit)re\b"), r"\1er"),
    (re.compile(r"([a-z])ll(ed|ing|er|ers)\b"), r"\1l\2"),
)


@lru_cache(maxsize=1)
def english_dictionary() -> SpellChecker:
    return SpellChecker(language="en", distance=1)


def spelling_findings(text: str, original: str, posting: str) -> list[str]:
    posting_words = {word.lower() for word in SPELLING_WORD.findall(posting)}
    original_names = {word.lower() for word in SPELLING_WORD.findall(original) if not word.islower()}
    candidates = {}
    for token in SPELLING_WORD.findall(LINK_OR_EMAIL.sub(" ", text)):
        word = token.lower().replace("’", "'")
        if 4 <= len(word) <= 32 and not token.isupper() and (token.islower() or token.istitle()):
            if word not in posting_words and word not in original_names:
                candidates.setdefault(word, token)
    dictionary = english_dictionary()
    unknown = dictionary.unknown(candidates)
    findings = []
    for word, token in candidates.items():
        if word in unknown:
            correction = dictionary.correction(word)
            if correction and correction != word:
                if any(pattern.sub(replacement, word) == correction for pattern, replacement in CANADIAN_VARIANTS):
                    continue
                if word == correction + "s" and len(correction) >= 4:
                    continue
                suggested = correction.capitalize() if token.istitle() else correction
                findings.append(f"Possible spelling: “{token}” → “{suggested}”.")
    return findings


def grammar_findings(text: str, original: str, posting: str, *, check_tense: bool) -> list[str]:
    """Return review suggestions without changing the text."""
    text = text.replace("**", "")
    original = original.replace("**", "")
    findings = [
        f"Repeated word: “{match.group()}”. Check whether one “{match[1]}” is enough."
        for match in DOUBLED_WORD.finditer(text)
    ]
    findings.extend(
        f"Repeated punctuation: “{match.group()}”. Check whether one “{match[1]}” is enough."
        for match in DOUBLED_PUNCTUATION.finditer(text)
    )
    findings.extend(
        f"Spacing: add a space after “{match.group()}”."
        for match in MISSING_SPACE.finditer(text)
    )

    if check_tense:
        starts = list(SENTENCE_START.finditer(text))
        original_start = SENTENCE_START.search(original)
        if starts and original_start and original_start[1].lower() in PAST_VERBS:
            lead = starts[0][1]
            if lead.lower() in PRESENT_TO_PAST:
                findings.append(
                    f"Possible tense change: the original starts in past tense. Consider “{PRESENT_TO_PAST[lead.lower()].capitalize()}” if this describes completed work."
                )
        for i, start in enumerate(starts):
            if start[1].lower() not in PAST_VERBS:
                continue
            end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
            for match in COORDINATED_VERB.finditer(text, start.end(), end):
                verb = match[2].lower()
                if verb in PRESENT_TO_PAST:
                    findings.append(
                        f"Possible mixed tense: consider “{match[1]} {PRESENT_TO_PAST[verb]}” if both actions are completed."
                    )

    normalized_posting = " ".join(posting.lower().split())
    words = list(LONG_WORD.finditer(text))
    for first, second, third in zip(words, words[1:], words[2:]):
        if not (first[0][0].lower() == second[0][0].lower() == third[0][0].lower()):
            continue
        if not (text[first.end():second.start()].isspace() and text[second.end():third.start()].isspace()):
            continue
        phrase = " ".join(text[first.start():third.end()].split())
        if phrase.lower() not in normalized_posting:
            findings.append(f"Style: “{phrase}” repeats the same opening letter. Check whether it reads naturally.")

    return list(dict.fromkeys(findings + spelling_findings(text, original, posting)))
