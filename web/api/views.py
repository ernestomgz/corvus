from __future__ import annotations

import json
from typing import Any, Dict

from collections import defaultdict

from datetime import datetime, timedelta

from django.contrib.auth import authenticate, login, logout
from django.db import transaction
from django.db.models import Q, Count
from django.http import HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.models import User
from core.models import (
    Card,
    Deck,
    Import,
    ImportSession,
    KnowledgeMap,
    KnowledgeNode,
    NoteSource,
    Review,
    SchedulingState,
    StudySet,
)
from core.scheduling import ensure_state
from core.services.review import get_next_card, get_today_summary, grade_card_for_user
from core.services.study_goals import daily_review_counts, goal_history, goal_target
from core.services.study_limits import StudyDay, StudyLimitReached, study_day_start, with_study_date
from core.services.decks import get_deck_by_full_path
from core.services.knowledge_maps import KnowledgeMapImportError, import_knowledge_map_from_payload
from core.services.note_sources import normalise_note_type, resolve_note_type, save_note_type, source_metadata
from import_anki.services import AnkiImportError, process_apkg_archive
from import_md.services import (
    MarkdownImportError,
    apply_markdown_session,
    audit_markdown_note,
    cancel_markdown_session,
    prepare_markdown_note_session,
    process_markdown_archive,
)


def _json_error(message: str, status: int = 400) -> JsonResponse:
    return JsonResponse({'error': message}, status=status)


def _parse_json(request: HttpRequest) -> Dict[str, Any]:
    try:
        if not request.body:
            return {}
        return json.loads(request.body.decode('utf-8'))
    except json.JSONDecodeError as exc:  # pragma: no cover - error path exercised in tests
        raise ValueError(f'Invalid JSON payload: {exc}')


def _require_user(request: HttpRequest) -> User:
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        raise PermissionError('authentication required')
    return user  # type: ignore[return-value]


def _parse_deck_id(raw_deck_id: Any) -> int:
    try:
        return int(raw_deck_id)
    except (TypeError, ValueError) as exc:
        raise ValueError('deck_id must be an integer') from exc


def _get_deck_for_user(raw_deck_id: Any, user: User) -> Deck:
    deck_id = _parse_deck_id(raw_deck_id)
    try:
        return Deck.objects.get(id=deck_id, user=user)
    except Deck.DoesNotExist as exc:
        raise LookupError('deck not found') from exc


def _deck_to_dict(deck: Deck) -> dict:
    return {
        'id': deck.id,
        'name': deck.name,
        'description': deck.description,
        'created_at': deck.created_at.isoformat(),
    }


def _card_to_dict(card: Card) -> dict:
    state = getattr(card, 'scheduling_state', None) or ensure_state(card)
    return {
        'id': str(card.id),
        'import_id': card.import_id,
        'deck_id': card.deck_id,
        'deck_full_path': card.deck.full_path() if card.deck_id else '',
        'front_md': card.front_md,
        'back_md': card.back_md,
        'tags': card.tags,
        'media': card.media,
        'source_path': card.source_path,
        'source_anchor': card.source_anchor,
        'created_at': card.created_at.isoformat(),
        'updated_at': card.updated_at.isoformat(),
        'scheduling': {
            'queue_status': state.queue_status,
            'due_at': state.due_at.isoformat() if state.due_at else None,
            'ease': state.ease,
            'interval_days': state.interval_days,
            'reps': state.reps,
            'lapses': state.lapses,
            'last_rating': state.last_rating,
        },
    }


def _parse_attachment_manifest(raw_manifest: str | None) -> list[dict[str, str]]:
    if not raw_manifest:
        return []
    try:
        payload = json.loads(raw_manifest)
    except json.JSONDecodeError as exc:
        raise ValueError(f'Invalid attachment_manifest: {exc}') from exc
    if not isinstance(payload, list):
        raise ValueError('attachment_manifest must be a JSON list')
    manifest: list[dict[str, str]] = []
    for item in payload:
        if not isinstance(item, dict):
            raise ValueError('attachment_manifest items must be objects')
        field = item.get('field')
        path = item.get('path')
        if not isinstance(field, str) or not field.strip():
            raise ValueError('attachment_manifest items require a non-empty field')
        if not isinstance(path, str) or not path.strip():
            raise ValueError('attachment_manifest items require a non-empty path')
        manifest.append({'field': field.strip(), 'path': path.strip()})
    return manifest


def _extract_obsidian_attachments(request: HttpRequest) -> dict[str, bytes]:
    manifest = _parse_attachment_manifest(request.POST.get('attachment_manifest'))
    attachments: dict[str, bytes] = {}
    for item in manifest:
        upload = request.FILES.get(item['field'])
        if upload is None:
            raise ValueError(f"attachment file missing for field '{item['field']}'")
        attachments[item['path']] = upload.read()
    return attachments


def _normalise_obsidian_note_path(raw_path: Any) -> str:
    if not isinstance(raw_path, str):
        raise ValueError('obsidian_path must be a string')
    path = raw_path.strip().replace('\\', '/')
    if not path:
        raise ValueError('obsidian_path is required')
    if '#' in path or '^' in path:
        raise ValueError('linked note paths must not include headings or blocks')
    parts = [part.strip() for part in path.split('/') if part.strip()]
    if not parts:
        raise ValueError('obsidian_path is required')
    if any(part in {'.', '..'} for part in parts):
        raise ValueError('obsidian_path cannot contain relative path segments')
    normalised = '/'.join(parts)
    if not normalised.lower().endswith('.md'):
        raise ValueError('linked note paths must end in .md')
    return normalised


def _parse_obsidian_study_set_links(raw_links: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_links, list):
        raise ValueError('links must be a list')
    if not raw_links:
        raise ValueError('at least one linked markdown note is required')

    links: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for item in raw_links:
        if not isinstance(item, dict):
            raise ValueError('link items must be objects')
        obsidian_path = _normalise_obsidian_note_path(item.get('obsidian_path') or item.get('obsidianPath'))
        if obsidian_path in seen_paths:
            continue
        seen_paths.add(obsidian_path)
        link_text = str(item.get('link_text') or item.get('linkText') or obsidian_path).strip()
        note_type = item.get('note_type')
        if note_type is None:
            note_type, priority = NoteSource.QUESTIONS, NoteSource.DEFAULT
        else:
            note_type = normalise_note_type(note_type)
            priority = NoteSource.EXPLICIT if item.get('note_type_explicit') is True else NoteSource.INFERRED
        links.append(
            {
                'link_text': link_text or obsidian_path,
                'obsidian_path': obsidian_path,
                'note_type': note_type,
                'type_priority': priority,
            }
        )
    return links


def _study_set_source_to_dict(
    *,
    obsidian_path: str,
    link_text: str,
    cards: list[Card],
    note_type: str,
) -> dict:
    return {
        'obsidian_path': obsidian_path,
        'source_path': obsidian_path,
        'link_text': link_text,
        'card_count': len(cards),
        'note_type': note_type,
        'deck_paths': sorted({card.deck.full_path() for card in cards}),
    }


def _study_set_to_dict(study_set: StudySet, decks: list[Deck] | None = None) -> dict:
    selected_decks = decks if decks is not None else list(study_set.decks.all())
    return {
        'id': study_set.id,
        'name': study_set.name,
        'kind': study_set.kind,
        'deck_ids': [deck.id for deck in selected_decks],
        'decks': [{'id': deck.id, 'name': deck.name, 'full_path': deck.full_path()} for deck in selected_decks],
        'source_paths': list(study_set.source_paths),
        'source_root_deck_id': study_set.source_root_deck_id,
        'source_root_deck_path': study_set.source_root_deck.full_path() if study_set.source_root_deck_id else '',
    }


def _build_obsidian_study_set_preview(user: User, payload: dict[str, Any]) -> tuple[dict, StudySet | None, Deck, list[dict]]:
    name = str(payload.get('name') or '').strip()
    root_deck_path = str(payload.get('root_deck_path') or '').strip()
    source_path = str(payload.get('source_path') or '').strip()
    source_hash = str(payload.get('source_hash') or '').strip()

    if not name:
        raise ValueError('name required')
    if not root_deck_path:
        raise ValueError('root_deck_path required')

    root_deck = get_deck_by_full_path(user, root_deck_path)
    if root_deck is None:
        raise LookupError('root deck not found')

    links = _parse_obsidian_study_set_links(payload.get('links'))
    existing = StudySet.objects.filter(user=user, name=name, kind=StudySet.KIND_CUSTOM).order_by('id').first()
    if existing is None:
        existing = StudySet.objects.filter(user=user, name=name).order_by('id').first()

    source_payloads: list[dict] = []
    missing: list[dict] = []
    source_paths = [link['obsidian_path'] for link in links]
    metadata_by_path = source_metadata(user, root_deck, source_paths)
    resolved_root_path = root_deck.full_path()
    allowed_deck_ids = set(root_deck.descendant_ids(include_self=True))
    cards_by_source_path: dict[str, list[Card]] = {path: [] for path in source_paths}
    matching_cards = (
        Card.objects.filter(user=user, source_path__in=source_paths, deck_id__in=allowed_deck_ids)
        .select_related('deck')
        .order_by('deck__name', 'created_at')
    )
    for card in matching_cards:
        if card.source_path in cards_by_source_path:
            cards_by_source_path[card.source_path].append(card)

    for link in links:
        path = link['obsidian_path']
        note_type, _ = resolve_note_type(metadata_by_path.get(path), link['note_type'], link['type_priority'])
        cards = cards_by_source_path.get(path, [])
        if not cards:
            missing.append(
                {
                    'link_text': link['link_text'],
                    'obsidian_path': link['obsidian_path'],
                    'source_path': link['obsidian_path'],
                    'note_type': note_type,
                }
            )
            continue
        source_payloads.append(
            _study_set_source_to_dict(
                obsidian_path=link['obsidian_path'],
                link_text=link['link_text'],
                cards=cards,
                note_type=note_type,
            )
        )

    errors = []
    warnings = []
    if not source_payloads:
        errors.append('No imported cards were found for the referenced notes.')
    if missing:
        warnings.append('Some referenced notes have not been imported into Corvus.')

    preview = {
        'name': name,
        'source_path': source_path,
        'source_hash': source_hash,
        'root_deck_path': resolved_root_path,
        'action': 'update' if existing else 'create',
        'will_update': existing is not None,
        'existing_study_set_id': existing.id if existing else None,
        'has_errors': bool(errors),
        'errors': errors,
        'warnings': warnings,
        'summary': {
            'source_path_count': len(source_payloads),
            'card_count': sum(item['card_count'] for item in source_payloads),
            'missing_count': len(missing),
        },
        'source_paths': source_payloads,
        'missing': missing,
    }
    return preview, existing, root_deck, links


def _serialise_obsidian_session(session: ImportSession) -> dict[str, Any]:
    payload = dict(session.payload or {})
    obsidian = payload.get('obsidian') or {}
    root_deck_path = str(obsidian.get('root_deck_path') or '')
    cards_payload = []
    for card in payload.get('cards', []):
        existing = card.get('existing') or {}
        metadata_changes = card.get('metadata_changes') or {}
        if not isinstance(metadata_changes, dict):
            metadata_changes = {}
        cards_payload.append(
            {
                'index': card.get('index'),
                'marker_line': card.get('marker_line'),
                'marker_column': card.get('marker_column'),
                'marker_kind': card.get('marker_kind'),
                'import_id': card.get('import_id'),
                'front_md': card.get('front_md'),
                'back_md': card.get('back_md'),
                'source_path': card.get('source_path'),
                'existing': bool(existing),
                'existing_card_id': existing.get('card_id') if isinstance(existing, dict) else None,
                'existing_deck_path': existing.get('deck_full_path') if isinstance(existing, dict) else '',
                'metadata_changes': metadata_changes,
                'has_changes': bool(card.get('has_changes')),
                'unchanged': bool(card.get('unchanged')),
                'warnings': list(card.get('warnings') or []),
                'errors': list(card.get('errors') or []),
                'target_deck_path': card['target_deck_path'],
                'deck_path': list(card.get('deck_path') or []),
                'will_write_back_id': bool(card.get('import_id')) and not (
                    card.get('had_explicit_import_id') or card.get('errors') or card.get('unchanged')
                ),
            }
        )
    return {
        'session_id': str(session.id),
        'status': session.status,
        'source_name': session.source_name,
        'source_hash': obsidian.get('source_hash', ''),
        'source_path': obsidian.get('source_path', ''),
        'root_deck_path': root_deck_path,
        'summary': payload.get('summary', {}),
        'planned_decks': list(obsidian.get('planned_decks') or []),
        'note_type_change': obsidian.get('note_type_change'),
        'has_errors': bool(payload.get('summary', {}).get('has_errors')),
        'cards': cards_payload,
    }


def _knowledge_map_to_dict(knowledge_map: KnowledgeMap, include_nodes: bool = False) -> dict:
    payload = {
        'slug': knowledge_map.slug,
        'name': knowledge_map.name,
        'description': knowledge_map.description,
        'metadata': knowledge_map.metadata,
        'tag_prefix': f'km:{knowledge_map.slug}:',
        'node_count': knowledge_map.nodes.count(),
        'created_at': knowledge_map.created_at.isoformat(),
        'updated_at': knowledge_map.updated_at.isoformat(),
    }
    if include_nodes:
        payload['nodes'] = _knowledge_nodes_as_tree(knowledge_map)
    return payload


def _knowledge_nodes_as_tree(knowledge_map: KnowledgeMap) -> list[dict]:
    nodes = list(
        knowledge_map.nodes.select_related('parent').order_by('parent_id', 'display_order', 'id')
    )
    children: dict[int | None, list[KnowledgeNode]] = defaultdict(list)
    for node in nodes:
        children[node.parent_id].append(node)
    return [_knowledge_node_to_dict(node, children) for node in children.get(None, [])]


def _knowledge_node_to_dict(
    node: KnowledgeNode, children: dict[int | None, list[KnowledgeNode]]
) -> dict:
    payload = {
        'key': node.identifier,
        'title': node.title,
        'definition': node.definition,
        'guidance': node.guidance,
        'sources': node.sources,
        'metadata': node.metadata,
        'tag': node.tag_value,
    }
    child_nodes = children.get(node.id, [])
    if child_nodes:
        payload['children'] = [
            _knowledge_node_to_dict(child, children)
            for child in sorted(child_nodes, key=lambda c: (c.display_order, c.id))
        ]
    else:
        payload['children'] = []
    return payload


@csrf_exempt
@require_http_methods(['POST'])
def auth_register(request: HttpRequest) -> JsonResponse:
    try:
        payload = _parse_json(request)
    except ValueError as exc:
        return _json_error(str(exc))
    email = payload.get('email')
    password = payload.get('password')
    if not email or not password:
        return _json_error('email and password required')
    if User.objects.filter(email=email).exists():
        return _json_error('email already registered')
    user = User.objects.create_user(email=email, password=password)
    login(request, user)
    return JsonResponse({'id': user.id, 'email': user.email}, status=201)


@csrf_exempt
@require_http_methods(['POST'])
def auth_login(request: HttpRequest) -> JsonResponse:
    try:
        payload = _parse_json(request)
    except ValueError as exc:
        return _json_error(str(exc))
    email = payload.get('email')
    password = payload.get('password')
    if not email or not password:
        return _json_error('email and password required')
    user = authenticate(request, email=email, password=password)
    if user is None:
        return _json_error('invalid credentials', status=401)
    login(request, user)
    return JsonResponse({'id': user.id, 'email': user.email})


@csrf_exempt
@require_http_methods(['POST'])
def auth_logout(request: HttpRequest) -> JsonResponse:
    logout(request)
    return JsonResponse({'success': True})


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def decks_collection(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)

    if request.method == 'GET':
        decks = Deck.objects.for_user(user).order_by('name')
        return JsonResponse([_deck_to_dict(deck) for deck in decks], safe=False)

    try:
        payload = _parse_json(request)
    except ValueError as exc:
        return _json_error(str(exc))
    name = payload.get('name')
    if not name:
        return _json_error('name required')
    description = payload.get('description', '')
    deck = Deck.objects.create(user=user, name=name, description=description)
    return JsonResponse(_deck_to_dict(deck), status=201)


@csrf_exempt
@require_http_methods(['GET', 'PATCH', 'DELETE'])
def deck_detail(request: HttpRequest, deck_id: int) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        deck = Deck.objects.get(id=deck_id, user=user)
    except Deck.DoesNotExist:
        return _json_error('deck not found', status=404)

    if request.method == 'GET':
        return JsonResponse(_deck_to_dict(deck))

    if request.method == 'PATCH':
        try:
            payload = _parse_json(request)
        except ValueError as exc:
            return _json_error(str(exc))
        if 'name' in payload:
            deck.name = payload['name']
        if 'description' in payload:
            deck.description = payload['description']
        deck.save(update_fields=['name', 'description'])
        return JsonResponse(_deck_to_dict(deck))

    deck.delete()
    return JsonResponse({'success': True})


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def cards_collection(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)

    if request.method == 'GET':
        deck_id_raw = request.GET.get('deck_id')
        search = request.GET.get('q')
        tag = request.GET.get('tag')
        cards = Card.objects.for_user(user).select_related('deck', 'scheduling_state')
        if deck_id_raw:
            try:
                deck_id = _parse_deck_id(deck_id_raw)
            except ValueError as exc:
                return _json_error(str(exc))
            cards = cards.filter(deck_id=deck_id)
        if tag:
            cards = cards.filter(tags__contains=[tag.strip()])
        if search:
            cards = cards.filter(Q(front_md__icontains=search) | Q(back_md__icontains=search))
        cards = cards.order_by('-updated_at')
        return JsonResponse([_card_to_dict(card) for card in cards], safe=False)

    try:
        payload = _parse_json(request)
    except ValueError as exc:
        return _json_error(str(exc))
    deck_id_raw = payload.get('deck_id')
    if not deck_id_raw:
        return _json_error('deck_id required')
    try:
        deck = _get_deck_for_user(deck_id_raw, user)
    except ValueError as exc:
        return _json_error(str(exc))
    except LookupError:
        return _json_error('deck not found', status=404)
    tags = payload.get('tags', [])
    if not isinstance(tags, list):
        return _json_error('tags must be a list')
    card = Card.objects.create(
        user=user,
        deck=deck,
        front_md=payload.get('front_md', ''),
        back_md=payload.get('back_md', ''),
        tags=[str(tag) for tag in tags],
    )
    ensure_state(card)
    return JsonResponse(_card_to_dict(card), status=201)


@csrf_exempt
@require_http_methods(['GET', 'PATCH', 'DELETE'])
def card_detail(request: HttpRequest, card_id: str) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        card = Card.objects.select_related('deck', 'scheduling_state').get(id=card_id, user=user)
    except Card.DoesNotExist:
        return _json_error('card not found', status=404)

    if request.method == 'GET':
        return JsonResponse(_card_to_dict(card))

    if request.method == 'PATCH':
        try:
            payload = _parse_json(request)
        except ValueError as exc:
            return _json_error(str(exc))
        if 'deck_id' in payload:
            try:
                deck = Deck.objects.get(id=payload['deck_id'], user=user)
            except Deck.DoesNotExist:
                return _json_error('deck not found', status=404)
            card.deck = deck
        if 'front_md' in payload:
            card.front_md = payload['front_md']
        if 'back_md' in payload:
            card.back_md = payload['back_md']
        if 'tags' in payload:
            tags = payload['tags']
            if not isinstance(tags, list):
                return _json_error('tags must be a list')
            card.tags = [str(tag) for tag in tags]
        card.save()
        return JsonResponse(_card_to_dict(card))

    card.delete()
    return JsonResponse({'success': True})


@csrf_exempt
@require_http_methods(['GET'])
def knowledge_maps_collection(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    maps = (
        KnowledgeMap.objects.for_user(user)
        .annotate(total_nodes=Count('nodes'))
        .order_by('name')
    )
    payload = [
        {
            'slug': km.slug,
            'name': km.name,
            'description': km.description,
            'metadata': km.metadata,
            'tag_prefix': f'km:{km.slug}:',
            'node_count': km.total_nodes,
            'created_at': km.created_at.isoformat(),
            'updated_at': km.updated_at.isoformat(),
        }
        for km in maps
    ]
    return JsonResponse(payload, safe=False)


@csrf_exempt
@require_http_methods(['GET'])
def knowledge_map_detail(request: HttpRequest, map_slug: str) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        knowledge_map = KnowledgeMap.objects.get(user=user, slug=map_slug)
    except KnowledgeMap.DoesNotExist:
        return _json_error('knowledge map not found', status=404)
    return JsonResponse(_knowledge_map_to_dict(knowledge_map, include_nodes=True))


@csrf_exempt
@require_http_methods(['POST'])
def knowledge_map_import(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        payload = _parse_json(request)
    except ValueError as exc:
        return _json_error(str(exc))
    try:
        result = import_knowledge_map_from_payload(user=user, payload=payload)
    except KnowledgeMapImportError as exc:
        return _json_error(str(exc))
    response = {
        'slug': result.knowledge_map.slug,
        'name': result.knowledge_map.name,
        'node_count': result.knowledge_map.nodes.count(),
        'created_nodes': result.created_nodes,
        'replaced_nodes': result.replaced_nodes,
        'created_map': result.created_map,
    }
    status_code = 201 if result.created_map else 200
    return JsonResponse(response, status=status_code)


@csrf_exempt
@require_http_methods(['GET'])
def review_today(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    deck = None
    deck_id_raw = request.GET.get('deck_id')
    if deck_id_raw:
        try:
            deck = _get_deck_for_user(deck_id_raw, user)
        except ValueError as exc:
            return _json_error(str(exc), status=400)
        except LookupError:
            return _json_error('deck not found', status=404)
    summary = get_today_summary(user, deck)
    return JsonResponse({
        'new_count': summary.new_count,
        'review_count': summary.review_count,
        'due_count': summary.due_count,
    })


@csrf_exempt
@require_http_methods(['POST'])
def review_next(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        payload = _parse_json(request)
    except ValueError as exc:
        return _json_error(str(exc))
    deck = None
    deck_id_raw = payload.get('deck_id')
    if deck_id_raw:
        try:
            deck = _get_deck_for_user(deck_id_raw, user)
        except ValueError as exc:
            return _json_error(str(exc), status=400)
        except LookupError:
            return _json_error('deck not found', status=404)
    card = get_next_card(user, deck)
    if not card:
        return JsonResponse({'card_id': None})
    ensure_state(card)
    return JsonResponse({'card_id': str(card.id), 'front_md': card.front_md})


@csrf_exempt
@require_http_methods(['POST'])
def review_reveal(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        payload = _parse_json(request)
    except ValueError as exc:
        return _json_error(str(exc))
    card_id = payload.get('card_id')
    if not card_id:
        return _json_error('card_id required')
    try:
        card = Card.objects.get(id=card_id, user=user)
    except Card.DoesNotExist:
        return _json_error('card not found', status=404)
    ensure_state(card)
    return JsonResponse({'card_id': str(card.id), 'back_md': card.back_md})


@csrf_exempt
@require_http_methods(['POST'])
def review_grade(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        payload = _parse_json(request)
    except ValueError as exc:
        return _json_error(str(exc))
    card_id = payload.get('card_id')
    rating = payload.get('rating')
    deck_id = payload.get('deck_id')
    if card_id is None or rating is None:
        return _json_error('card_id and rating required')
    try:
        rating_int = int(rating)
    except (TypeError, ValueError):
        return _json_error('rating must be an integer between 0 and 3')
    if rating_int not in {0, 1, 2, 3}:
        return _json_error('rating must be between 0 and 3')
    deck = None
    if deck_id:
        try:
            deck = _get_deck_for_user(deck_id, user)
        except ValueError as exc:
            return _json_error(str(exc), status=400)
        except LookupError:
            return _json_error('deck not found', status=404)
    if not Card.objects.filter(id=card_id, user=user).exists():
        return _json_error('card not found', status=404)
    try:
        grade_card_for_user(user=user, card_id=card_id, rating=rating_int)
    except StudyLimitReached as exc:
        return _json_error(str(exc), status=409)
    next_card = get_next_card(user, deck)
    return JsonResponse({'next_available': next_card is not None})


@require_http_methods(['GET'])
def analytics_heatmap_summary(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)

    study_day = StudyDay(user)
    today = study_day.date
    year_param = request.GET.get('year')
    if year_param:
        try:
            selected_year = int(year_param)
            start_date = datetime(selected_year, 1, 1).date()
            end_date = datetime(selected_year, 12, 31).date()
            if selected_year == 9999:
                raise ValueError
        except ValueError:
            return _json_error('invalid calendar year', status=400)
    else:
        try:
            past_days = int(request.GET.get('past_days', 365))
            future_days = int(request.GET.get('future_days', 90))
        except ValueError:
            return _json_error('past_days and future_days must be integers', status=400)
        start_date = today - timedelta(days=max(past_days, 0))
        end_date = today + timedelta(days=max(future_days, 0))

    start_dt = study_day_start(start_date, study_day.config)
    end_dt = study_day_start(end_date + timedelta(days=1), study_day.config)
    review_rows = daily_review_counts(
        Review.objects.filter(user=user, reviewed_at__gte=start_dt, reviewed_at__lt=end_dt,
                              reviewed_at__lte=study_day.now),
        study_day.config,
    )
    due_rows = with_study_date(
        SchedulingState.objects.filter(card__user=user, due_at__gte=start_dt, due_at__lt=end_dt),
        'due_at', study_day.config,
    ).order_by().values('study_date').annotate(count=Count('card_id'))
    reviewed_by_date = {row['study_date']: row for row in review_rows}
    due_by_date = {row['study_date']: row['count'] for row in due_rows}
    history = goal_history(user, min(today, end_date))

    days: list[dict[str, object]] = []
    current = start_date
    current_streak = 0
    longest_streak = 0
    running_streak = 0
    while current <= end_date:
        counts = reviewed_by_date.get(current, {})
        reviewed = counts.get('reviewed', 0)
        distinct_cards = counts.get('distinct_cards', 0)
        target = goal_target(history, current) if current <= today else None
        days.append({
            'date': current.isoformat(),
            'reviewed': reviewed,
            'due': due_by_date.get(current, 0),
            'cards_reviewed': distinct_cards,
            'goal_target': target,
            'goal_met': target is not None and distinct_cards >= target,
        })
        if current <= today:
            if reviewed > 0:
                running_streak += 1
                if current == today:
                    current_streak = running_streak
            else:
                running_streak = 0
            if running_streak > longest_streak:
                longest_streak = running_streak
        current += timedelta(days=1)

    payload = {
        'start': start_date.isoformat(),
        'end': end_date.isoformat(),
        'today': today.isoformat(),
        'current_streak': current_streak,
        'longest_streak': longest_streak,
        'days': days,
    }
    return JsonResponse(payload)


@require_http_methods(['GET'])
def analytics_heatmap_day(request: HttpRequest, date_str: str) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        return _json_error('invalid date format, expected YYYY-MM-DD', status=400)

    study_day = StudyDay(user)
    start = study_day_start(target_date, study_day.config)
    try:
        end = study_day_start(target_date + timedelta(days=1), study_day.config)
    except OverflowError:
        return _json_error('invalid calendar date', status=400)
    reviews = list(
        Review.objects.filter(user=user, reviewed_at__gte=start, reviewed_at__lt=end,
                              reviewed_at__lte=study_day.now)
        .select_related('card__deck')
        .order_by('reviewed_at')
    )
    review_payload = [
        {
            'card_id': str(review.card_id),
            'deck': review.card.deck.full_path(),
            'rating': review.rating,
            'reviewed_at': timezone.localtime(review.reviewed_at).isoformat(),
            'front_md': review.card.front_md,
        }
        for review in reviews
    ]

    due_states = (
        SchedulingState.objects.filter(card__user=user, due_at__gte=start, due_at__lt=end)
        .select_related('card__deck')
        .order_by('due_at')
    )
    due_payload = [
        {
            'card_id': str(state.card_id),
            'deck': state.card.deck.full_path(),
            'queue_status': state.queue_status,
            'due_at': timezone.localtime(state.due_at).isoformat() if state.due_at else None,
        }
        for state in due_states
    ]

    target = goal_target(goal_history(user, target_date), target_date) if target_date <= study_day.date else None
    distinct_cards = len({review.card_id for review in reviews})
    return JsonResponse({
        'date': target_date.isoformat(),
        'reviews': review_payload,
        'due': due_payload,
        'cards_reviewed': distinct_cards,
        'goal_target': target,
        'goal_met': target is not None and distinct_cards >= target,
    })


def _get_obsidian_session(user: User, session_id: str) -> ImportSession:
    try:
        session = ImportSession.objects.get(id=session_id, user=user, kind='markdown')
    except ImportSession.DoesNotExist as exc:
        raise LookupError('preview session not found') from exc
    obsidian = (session.payload or {}).get('obsidian') or {}
    if obsidian.get('source_system') != 'obsidian':
        raise LookupError('preview session not found')
    return session


@csrf_exempt
@require_http_methods(['POST'])
def obsidian_preview_create(request: HttpRequest, *, audit: bool = False) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)

    source_path = (request.POST.get('source_path') or '').strip()
    content = request.POST.get('content')
    root_deck_path = (request.POST.get('root_deck_path') or '').strip()
    source_hash = (request.POST.get('source_hash') or '').strip()

    if not source_path or content is None or not root_deck_path or not source_hash:
        return _json_error('source_path, content, root_deck_path, and source_hash required')

    root_deck = get_deck_by_full_path(user, root_deck_path)
    if root_deck is None:
        return _json_error('root deck not found', status=404)

    try:
        attachments = _extract_obsidian_attachments(request)
        if audit:
            return JsonResponse(audit_markdown_note(
                user=user, root_deck=root_deck, source_path=source_path, content=content, attachments=attachments,
            ))
        session = prepare_markdown_note_session(
            user=user,
            root_deck=root_deck,
            source_path=source_path,
            content=content,
            attachments=attachments,
            source_hash=source_hash,
        )
    except (ValueError, MarkdownImportError) as exc:
        return _json_error(str(exc), status=400)

    return JsonResponse(_serialise_obsidian_session(session), status=201)


@require_http_methods(['GET'])
def obsidian_preview_detail(request: HttpRequest, session_id: str) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        session = _get_obsidian_session(user, session_id)
    except LookupError as exc:
        return _json_error(str(exc), status=404)
    return JsonResponse(_serialise_obsidian_session(session))


@csrf_exempt
@require_http_methods(['POST'])
def obsidian_preview_apply(request: HttpRequest, session_id: str) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        session = _get_obsidian_session(user, session_id)
    except LookupError as exc:
        return _json_error(str(exc), status=404)
    if session.status != 'ready':
        return _json_error('preview session is not ready to apply', status=409)
    try:
        payload = _parse_json(request)
    except ValueError as exc:
        return _json_error(str(exc))

    source_hash = str(payload.get('source_hash') or '').strip()
    expected_hash = str(((session.payload or {}).get('obsidian') or {}).get('source_hash') or '').strip()
    if not source_hash:
        return _json_error('source_hash required')
    if source_hash != expected_hash:
        return _json_error('source_hash does not match preview session', status=409)

    selected_only = payload.get('selected_only', False)
    if not isinstance(selected_only, bool):
        return _json_error('selected_only must be a boolean')
    raw_decisions = payload.get('decisions', [])
    if raw_decisions is None:
        raw_decisions = []
    if not isinstance(raw_decisions, list):
        return _json_error('decisions must be a list')

    decisions: dict[int, str] = {}
    for item in raw_decisions:
        if not isinstance(item, dict):
            return _json_error('decisions items must be objects')
        raw_index = item.get('index')
        try:
            if type(raw_index) not in (int, str):
                raise ValueError
            index = int(raw_index)
        except (TypeError, ValueError):
            return _json_error('decision index must be an integer')
        if index in decisions:
            return _json_error('decisions must contain each card index at most once')
        action = str(item.get('action') or '').strip().lower()
        if action not in {'apply', 'skip'}:
            return _json_error("decision action must be 'apply' or 'skip'")
        decisions[index] = 'imported' if action == 'apply' else 'skip'

    if not decisions.keys() <= {card['index'] for card in (session.payload or {}).get('cards', [])}:
        return _json_error('The selection contains a card outside this preview.')
    selected_indices = {index for index, action in decisions.items() if action == 'imported'} if selected_only else None

    try:
        import_record = apply_markdown_session(
            session, decisions=None if selected_only else decisions, selected_indices=selected_indices,
        )
    except MarkdownImportError as exc:
        return _json_error(str(exc), status=400)

    session.refresh_from_db()
    applied_cards = list((session.payload or {}).get('apply_results') or [])
    return JsonResponse(
        {
            'session_id': str(session.id),
            'status': session.status,
            'summary': {
                **import_record.summary,
                'failed': 0,
            },
            'cards': applied_cards,
        }
    )


@csrf_exempt
@require_http_methods(['POST'])
def obsidian_preview_cancel(request: HttpRequest, session_id: str) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        session = _get_obsidian_session(user, session_id)
    except LookupError as exc:
        return _json_error(str(exc), status=404)
    cancel_markdown_session(session)
    return JsonResponse({'session_id': str(session.id), 'status': session.status})


@csrf_exempt
@require_http_methods(['POST'])
def obsidian_study_set_preview(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        payload = _parse_json(request)
        if not isinstance(payload, dict):
            return _json_error('payload must be an object')
        preview, _, _, _ = _build_obsidian_study_set_preview(user, payload)
    except ValueError as exc:
        return _json_error(str(exc))
    except LookupError as exc:
        return _json_error(str(exc), status=404)
    return JsonResponse(preview)


@csrf_exempt
@require_http_methods(['POST'])
def obsidian_study_set_apply(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        payload = _parse_json(request)
        if not isinstance(payload, dict):
            return _json_error('payload must be an object')
        preview, study_set, root_deck, links = _build_obsidian_study_set_preview(user, payload)
    except ValueError as exc:
        return _json_error(str(exc))
    except LookupError as exc:
        return _json_error(str(exc), status=404)

    if preview['has_errors']:
        return JsonResponse(
            {
                **preview,
                'error': 'At least one source note must have cards in Corvus before saving the preset.',
            },
            status=400,
        )

    with transaction.atomic():
        action = 'updated'
        source_paths = [item['source_path'] for item in preview['source_paths']]
        if study_set is None:
            study_set = StudySet.objects.create(
                user=user,
                name=preview['name'],
                kind=StudySet.KIND_CUSTOM,
                deck=None,
                tag='',
                tags=[],
                source_paths=source_paths,
                source_root_deck=root_deck,
            )
            action = 'created'
        else:
            study_set.name = preview['name']
            study_set.kind = StudySet.KIND_CUSTOM
            study_set.deck = None
            study_set.source_root_deck = root_deck
            study_set.tag = ''
            study_set.tags = []
            study_set.source_paths = source_paths
            study_set.save(
                update_fields=[
                    'name',
                    'kind',
                    'deck',
                    'source_root_deck',
                    'tag',
                    'tags',
                    'source_paths',
                    'updated_at',
                ]
            )

        study_set.decks.clear()
        for link in sorted(links, key=lambda item: item['obsidian_path']):
            save_note_type(user, root_deck, link['obsidian_path'], link['note_type'], link['type_priority'])
    return JsonResponse(
        {
            'status': 'applied',
            'action': action,
            'study_set': _study_set_to_dict(study_set, []),
        },
        status=201 if action == 'created' else 200,
    )


@csrf_exempt
@require_http_methods(['POST'])
def import_markdown(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    deck_id_raw = request.POST.get('deck_id')
    archive = request.FILES.get('archive')
    if not deck_id_raw or archive is None:
        return _json_error('deck_id and archive required')
    try:
        deck = _get_deck_for_user(deck_id_raw, user)
    except ValueError as exc:
        return _json_error(str(exc))
    except LookupError:
        return _json_error('deck not found', status=404)
    try:
        import_record = process_markdown_archive(user=user, deck=deck, uploaded_file=archive)
    except MarkdownImportError as exc:
        return _json_error(str(exc), status=400)
    return JsonResponse({'import_id': import_record.id, 'summary': import_record.summary})


@csrf_exempt
@require_http_methods(['POST'])
def import_anki(request: HttpRequest) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    deck_id_raw = request.POST.get('deck_id')
    package = request.FILES.get('package')
    if not deck_id_raw or package is None:
        return _json_error('deck_id and package required')
    try:
        deck = _get_deck_for_user(deck_id_raw, user)
    except ValueError as exc:
        return _json_error(str(exc))
    except LookupError:
        return _json_error('deck not found', status=404)
    try:
        import_record = process_apkg_archive(user=user, deck=deck, uploaded_file=package)
    except AnkiImportError as exc:
        return _json_error(str(exc), status=400)
    return JsonResponse({'import_id': import_record.id, 'summary': import_record.summary})


@csrf_exempt
@require_http_methods(['GET'])
def import_status(request: HttpRequest, import_id: int) -> JsonResponse:
    try:
        user = _require_user(request)
    except PermissionError as exc:
        return _json_error(str(exc), status=401)
    try:
        import_record = Import.objects.get(id=import_id, user=user)
    except Import.DoesNotExist:
        return _json_error('import not found', status=404)
    return JsonResponse(
        {
            'id': import_record.id,
            'kind': import_record.kind,
            'status': import_record.status,
            'summary': import_record.summary,
        }
    )
