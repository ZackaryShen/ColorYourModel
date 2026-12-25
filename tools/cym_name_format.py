"""Suggest readable formatting for existing names without changing the preview."""

from collections import Counter
import re

from cym_preview import name_key


_ASCII_NAME = re.compile(r'[A-Za-z0-9]+(?:[ _]+[A-Za-z0-9]+)*')
_WORD_BOUNDARY = re.compile(
    r'(?<=[a-z]{2})(?=[A-Z])|(?<=[A-Z0-9]{2})(?=[A-Z][a-z]{2})|(?<=[0-9])(?=[A-Z][a-z]{2})'
)
_LEADING_SIDE = re.compile(r'^[LR](?=[A-Z][a-z]{2})')
_SIDE = {'L': 'left', 'R': 'right'}


def _format_name(name):
    name = name.strip()
    if not _ASCII_NAME.fullmatch(name):
        return name

    # Keep compact identifiers and acronyms together unless the next word has
    # a clear casing boundary. One lowercase prefix can belong to the word.
    separated = _LEADING_SIDE.sub(r'\g<0> ', name)
    words = _WORD_BOUNDARY.sub(' ', separated).replace('_', ' ').split()
    indices = [index for index, word in enumerate(words) if word in _SIDE]
    if len(words) > 1 and indices:
        if (len(indices) != 1 or indices[0] not in (0, len(words) - 1)
                or any(word.lower() in ('left', 'right') for word in words)):
            return name
        word = words.pop(indices[0])
        words.insert(0, _SIDE[word])

    return ' '.join(word.lower() if word.isalpha() and word.istitle() else word for word in words)


def format_hints(names: dict[int, str]) -> dict[str, int]:
    """Suggest unique rename_regions arguments. A caller reviews before applying."""
    occupied = {name_key(name) for name in names.values()}
    candidates = []
    for label, name in names.items():
        candidate = _format_name(name)
        key = name_key(candidate)
        if key and key not in occupied and len(candidate) <= 96:
            candidates.append((candidate, key, label))

    counts = Counter(key for _, key, _ in candidates)
    return {candidate: label for candidate, key, label in candidates if counts[key] == 1}
