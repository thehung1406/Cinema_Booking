"""Resolve explicit titles without mistaking common words for film selections."""
from difflib import SequenceMatcher
import re
import unicodedata


def folded(value):
    value = unicodedata.normalize('NFD', value.lower().replace('đ', 'd'))
    return ''.join(c for c in value if unicodedata.category(c) != 'Mn')


def title_mentioned(message, title):
    content, name = folded(message).strip(), folded(title).strip()
    if not name:
        return False
    pattern = re.escape(name)
    if not re.search(r'(?<!\w)'+pattern+r'(?!\w)', content):
        return False
    if len(name.split()) == 1 and len(name) <= 3:
        # E.g. the real title "Mai" must not bind "tối mai" to that film.
        return content == name or bool(re.search(r'(?:phim|movie|film)\s+(?:ten\s+)?["“\']?'+pattern+r'(?!\w)', content)
            or re.search(r'["“\']'+pattern+r'["”\']', content))
    return True


def _fuzzy_score(query, target):
    words = re.findall(r'\w+', target)
    size = len(query.split())
    candidates = [target]
    if 1 <= size <= len(words):
        candidates.extend(' '.join(words[i:i + size]) for i in range(len(words) - size + 1))
    return max(SequenceMatcher(None, query, candidate).ratio() for candidate in candidates)


def match_films(rows, message, name=""):
    exact = [dict(id=i, name=title, fuzzy=False) for i, title in rows if title_mentioned(message, title)]
    if exact:
        return exact
    query = folded(name).strip()
    if len(query) < 3 or query in {"phim", "movie", "film"}:
        return []
    pattern = r'(?<!\w)' + re.escape(query) + r'(?!\w)'
    partial = [dict(id=i, name=title, fuzzy=False) for i, title in rows if re.search(pattern, folded(title))]
    if partial:
        return partial
    scored = [(i, title, _fuzzy_score(query, folded(title))) for i, title in rows]
    return [dict(id=i, name=title, fuzzy=True) for i, title, score in sorted(scored, key=lambda x: -x[2]) if score >= 0.75][:5]
