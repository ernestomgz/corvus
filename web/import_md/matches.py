import re
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from unicodedata import normalize

from core.models import Card

MIN_SIMILARITY = 0.82
MAX_SUGGESTIONS = 3


def _front_keys(markdown: str) -> set[str]:
    # Compare visible wording and allow a heading breadcrumb before the question.
    lines = markdown.splitlines()
    variants = [markdown]
    if len(lines) > 1 and len(lines[0]) <= 120 and not lines[0].rstrip().endswith(('?', '.', '!')):
        variants.append('\n'.join(lines[1:]))
    keys = {' '.join(re.findall(r'\w+|[#=+<>*/−-]', normalize('NFKC', text[:600]).casefold())) for text in variants}
    return {key for key in keys if any(len(term) >= 2 for term in key.split())}


def _search_terms(keys: set[str]) -> set[str]:
    return {term for key in keys for term in key.split() if len(term) >= 3}


def _similarity(left: set[str], right: set[str]) -> float:
    if left & right:
        return 1.0
    score = 0.0
    for query in left:
        for candidate in right:
            if len(set(query.split()) & set(candidate.split())) < 2 or min(len(query), len(candidate)) < 12:
                continue
            matcher = SequenceMatcher(None, query, candidate, autojunk=False)
            if matcher.quick_ratio() >= MIN_SIMILARITY:
                score = max(score, matcher.ratio())
    return score


def suggest_card_matches(user, cards: list[dict]) -> None:
    incoming = {
        card['index']: keys
        for card in cards
        if not (card['errors'] or card['existing'] or card['had_explicit_import_id'] or card['source_anchor'])
        and (keys := _front_keys(card['front_md']))
    }
    if not incoming:
        return

    known_ids = {card['existing']['card_id'] for card in cards if card['existing']}
    search_keys = set().union(*incoming.values())
    search_terms = _search_terms(search_keys)
    exact = defaultdict(list)
    postings = defaultdict(list)
    existing = {}
    candidates = Card.objects.for_user(user).exclude(pk__in=known_ids).order_by('pk').values_list('pk', 'front_md')
    for card_id, front in candidates.iterator():
        keys = _front_keys(front)
        matching_keys = keys & search_keys
        matching_terms = _search_terms(keys) & search_terms
        if not (matching_keys or matching_terms):
            continue
        existing[card_id] = keys
        for key in matching_keys:
            if len(exact[key]) < MAX_SUGGESTIONS:
                exact[key].append(card_id)
        for term in matching_terms:
            postings[term].append(card_id)

    matches = {}
    for index, keys in incoming.items():
        exact_ids = set().union(*(exact.get(key, ()) for key in keys))
        if len(exact_ids) >= MAX_SUGGESTIONS:
            matches[index] = sorted(exact_ids)[:MAX_SUGGESTIONS]
            continue
        # Rank a small shortlist before comparing wording character by character.
        overlap = Counter(card_id for term in sorted(_search_terms(keys)) for card_id in postings.get(term, ()))
        shortlist = exact_ids | {card_id for card_id, shared in overlap.most_common(40) if shared >= 2}
        rated = [(_similarity(keys, existing[card_id]), card_id) for card_id in shortlist]
        matches[index] = [card_id for score, card_id in sorted(rated, reverse=True)[:MAX_SUGGESTIONS] if score >= MIN_SIMILARITY]

    shown_ids = {card_id for card_ids in matches.values() for card_id in card_ids}
    shown = Card.objects.for_user(user).filter(pk__in=shown_ids).select_related('deck')
    snapshots = {
        card.pk: {
            'card_id': str(card.pk), 'import_id': card.import_id, 'front_md': card.front_md, 'back_md': card.back_md,
            'deck_full_path': card.deck.full_path(), 'updated_at': card.updated_at.isoformat(),
        }
        for card in shown
    }
    for card in cards:
        choices = [snapshots[card_id] for card_id in matches.get(card['index'], ()) if card_id in snapshots]
        if choices:
            card['match_candidates'] = choices
