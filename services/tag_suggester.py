"""Suggest accessibility tags for a product from its name and description (#510).

A classical, dictionary-based tagger: no generative AI, no model, no API key.
Each entry in ``TAG_LEXICON`` is a tag as it is named on a11yhood and the words
or phrases that point to it. A product's name and description are lowercased
and split into words; a phrase matches when its words appear next to each other.
The last word of a phrase may also match its plural ("wheelchairs"), unless the
entry is ``exact`` (so "blinds", as in window blinds, does not suggest "blind").

People review every suggestion on the product page; nothing is tagged
automatically. Each suggestion keeps the words that triggered it so a reviewer
can judge it.

To add a tag, append an entry. Prefer phrases that rarely mean anything else;
a reviewer will see every false match.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

METHOD = "lexicon"
MAX_SUGGESTIONS = 8


@dataclass(frozen=True)
class LexiconEntry:
    tag: str
    phrases: tuple[str, ...]
    exact: bool = False


TAG_LEXICON: tuple[LexiconEntry, ...] = (
    LexiconEntry("wheelchair", ("wheelchair", "wheel chair", "power chair")),
    LexiconEntry(
        "mobility aid", ("mobility aid", "mobility device", "rollator", "limited mobility")
    ),
    LexiconEntry("walker", ("walking frame", "zimmer frame", "medical walker", "wheeled walker")),
    LexiconEntry("cane", ("walking stick", "walking cane", "quad cane", "cane tip", "cane holder")),
    LexiconEntry("white cane", ("white cane", "long cane", "guide cane", "symbol cane")),
    LexiconEntry("prosthetic", ("prosthetic", "prosthesis", "prostheses")),
    LexiconEntry("amputee", ("amputee", "amputation", "limb difference")),
    LexiconEntry("braille", ("braille",)),
    LexiconEntry("blind", ("blind", "blindness", "blind users", "blind people"), exact=True),
    LexiconEntry(
        "low vision",
        (
            "low vision",
            "visually impaired",
            "visual impairment",
            "partially sighted",
            "vision loss",
        ),
    ),
    LexiconEntry("magnifier", ("magnifier", "magnifying glass", "magnification")),
    LexiconEntry(
        "Screen Reader", ("screen reader", "screenreader", "nvda", "voiceover", "talkback")
    ),
    LexiconEntry("deaf", ("deaf", "deafness", "hard of hearing"), exact=True),
    LexiconEntry("hearing aid", ("hearing aid", "cochlear implant")),
    LexiconEntry("hearing loss", ("hearing loss", "hearing impaired", "hearing impairment")),
    LexiconEntry("sign language", ("sign language", "asl", "bsl")),
    LexiconEntry("captions", ("captions", "captioning", "subtitles", "closed caption")),
    LexiconEntry(
        "aac", ("aac", "augmentative and alternative communication", "augmentative communication")
    ),
    LexiconEntry(
        "communication aid",
        ("communication aid", "communication board", "speech generating device"),
    ),
    LexiconEntry(
        "adaptive switch",
        (
            "adaptive switch",
            "access switch",
            "accessibility switch",
            "assistive switch",
            "switch access",
            "switch adapted",
            "switch adapter",
        ),
    ),
    LexiconEntry("keyguard", ("keyguard", "key guard")),
    LexiconEntry(
        "adaptive controller",
        ("adaptive controller", "xbox adaptive controller", "accessible controller"),
    ),
    LexiconEntry("one handed", ("one handed", "one-handed", "single handed", "one hand use")),
    LexiconEntry(
        "grip aid",
        (
            "grip aid",
            "built up handle",
            "built-up handle",
            "easy grip",
            "weak grip",
            "grip weakness",
        ),
    ),
    LexiconEntry("tremor", ("tremor", "parkinson", "parkinsons", "essential tremor")),
    LexiconEntry("arthritis", ("arthritis", "arthritic", "rheumatoid")),
    LexiconEntry(
        "eating aid",
        (
            "eating aid",
            "adaptive utensil",
            "adaptive spoon",
            "adaptive fork",
            "plate guard",
            "self feeding",
        ),
    ),
    LexiconEntry(
        "dressing aid", ("dressing aid", "button hook", "buttonhook", "zipper pull", "sock aid")
    ),
    LexiconEntry(
        "adaptive clothing", ("adaptive clothing", "adaptive clothes", "adaptive garment")
    ),
    LexiconEntry("dyslexia", ("dyslexia", "dyslexic")),
    LexiconEntry("autism", ("autism", "autistic", "asd")),
    LexiconEntry("sensory", ("sensory processing", "sensory toy", "sensory friendly", "fidget")),
    LexiconEntry("dementia", ("dementia", "alzheimer", "alzheimers")),
    LexiconEntry(
        "cognitive aid",
        ("cognitive aid", "cognitive disability", "cognitive impairment", "memory aid"),
    ),
    LexiconEntry(
        "assistive technology", ("assistive technology", "assistive device", "assistive tech")
    ),
)

_WORD = re.compile(r"[a-z0-9]+")
_MARKUP = re.compile(r"<[^>]+>|https?://\S+|[*_`#>\[\]()]")


def tag_key(name: str) -> str:
    """Compare tag names loosely: case, hyphens, underscores and spacing don't matter."""
    return " ".join(_WORD.findall((name or "").lower()))


def _words(text: str) -> list[str]:
    return _WORD.findall(_MARKUP.sub(" ", (text or "").lower()))


def _plural_forms(word: str) -> set[str]:
    forms = {word, word + "s", word + "es"}
    if word.endswith("y") and len(word) > 2:
        forms.add(word[:-1] + "ies")
    return forms


def _find(phrase_words: list[str], words: list[str], exact: bool) -> int | None:
    """Index where the phrase starts in ``words``, or None."""
    n = len(phrase_words)
    if n == 0 or n > len(words):
        return None
    head, last = phrase_words[:-1], phrase_words[-1]
    last_forms = {last} if exact else _plural_forms(last)
    for i in range(len(words) - n + 1):
        if words[i : i + n - 1] == head and words[i + n - 1] in last_forms:
            return i
    return None


@dataclass(frozen=True)
class Suggestion:
    tag: str
    field: str  # "name" or "description"
    matched_text: str  # the words as they appear, lowercased

    def as_dict(self) -> dict:
        return {
            "tag": self.tag,
            "field": self.field,
            "matched_text": self.matched_text,
            "method": METHOD,
        }


def suggest_tags(
    name: str,
    description: str,
    existing_tags: list[str] | None = None,
    reviewed_tags: list[str] | None = None,
    lexicon: tuple[LexiconEntry, ...] = TAG_LEXICON,
    limit: int = MAX_SUGGESTIONS,
) -> list[Suggestion]:
    """Return tags the name or description points to, best evidence first.

    Tags the product already has, and tags someone already accepted or rejected
    for it, are left out. A match in the name ranks before one only in the
    description; ties keep lexicon order.
    """
    skip = {tag_key(t) for t in (existing_tags or [])} | {tag_key(t) for t in (reviewed_tags or [])}
    fields = (("name", _words(name)), ("description", _words(description)))

    found: list[tuple[int, int, Suggestion]] = []
    for order, entry in enumerate(lexicon):
        if tag_key(entry.tag) in skip:
            continue
        for rank, (field, words) in enumerate(fields):
            match = None
            for phrase in entry.phrases:
                phrase_words = _words(phrase)
                start = _find(phrase_words, words, entry.exact)
                if start is not None:
                    match = " ".join(words[start : start + len(phrase_words)])
                    break
            if match:
                found.append((rank, order, Suggestion(entry.tag, field, match)))
                break

    found.sort(key=lambda item: (item[0], item[1]))
    return [suggestion for _, _, suggestion in found[:limit]]
