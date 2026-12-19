from __future__ import annotations

import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from core.models import Import, ImportSession
from import_anki.services import AnkiImportError, process_apkg_archive

from .forms import ImportUploadForm
from .services import (
    MarkdownImportError,
    apply_markdown_session,
    cancel_markdown_session,
    markdown_card_status,
    prepare_markdown_session,
)


def _show_import_result(request: HttpRequest, summary: dict) -> None:
    invalid = summary.get('invalid', 0)
    skipped = f"skipped {summary['skipped']}"
    if invalid:
        skipped += f' ({invalid} invalid)'
    messages.success(request, f"Markdown import applied. Created {summary['created']}, updated {summary['updated']}, {skipped}.")


def _render_dashboard(request: HttpRequest, form: ImportUploadForm) -> HttpResponse:
    recent_imports = Import.objects.filter(user=request.user).order_by('-created_at')[:10]
    pending_sessions = ImportSession.objects.filter(
        user=request.user, kind='markdown', status='ready'
    ).order_by('-created_at')
    return render(
        request,
        'imports/dashboard.html',
        {
            'form': form,
            'imports': recent_imports,
            'sessions': pending_sessions,
        },
    )


@login_required
def dashboard(request: HttpRequest) -> HttpResponse:
    return _render_dashboard(request, ImportUploadForm(user=request.user))


@login_required
def upload(request: HttpRequest, legacy_field: str = '') -> HttpResponse:
    if request.method != 'POST':
        return redirect('imports:dashboard')
    files = request.FILES.copy()
    if legacy_field and legacy_field in files and 'upload' not in files:
        files['upload'] = files[legacy_field]
    form = ImportUploadForm(request.POST, files, user=request.user)
    if not form.is_valid():
        return _render_dashboard(request, form)

    uploaded_file = form.cleaned_data['upload']
    deck = form.cleaned_data['deck']
    if form.cleaned_data['kind'] == 'anki':
        try:
            summary = process_apkg_archive(user=request.user, deck=deck, uploaded_file=uploaded_file).summary
        except AnkiImportError as exc:
            messages.error(request, f'Import failed: {exc}')
        else:
            messages.success(request, f"Anki import complete. Created {summary['created']} and updated {summary['updated']} cards.")
        return redirect('imports:dashboard')

    try:
        session = prepare_markdown_session(user=request.user, deck=deck, uploaded_file=uploaded_file, suggest_matches=True)
    except MarkdownImportError as exc:
        messages.error(request, f'Import failed: {exc}')
        return redirect('imports:dashboard')
    if session.payload['summary']['has_errors'] or request.POST.get('mode') != 'immediate':
        return redirect('imports:markdown-preview', session_id=session.id)
    try:
        import_record = apply_markdown_session(session)
    except MarkdownImportError as exc:
        messages.error(request, f'Unable to apply import: {exc}')
        return redirect('imports:markdown-preview', session_id=session.id)
    _show_import_result(request, import_record.summary)
    return redirect('imports:dashboard')


@login_required
def preview_markdown(request: HttpRequest, session_id: str) -> HttpResponse:
    session = get_object_or_404(
        ImportSession,
        id=session_id,
        user=request.user,
        kind='markdown',
    )
    if session.status != 'ready':
        messages.error(request, 'This import session has already been processed.')
        return redirect('imports:dashboard')

    payload = session.payload or {}
    cards = payload.get('cards', [])
    summary = payload.get('summary', {})
    selected_indices = None
    match_updates = {}
    if request.method == 'POST':
        action = request.POST.get('action', 'apply')
        if action == 'cancel':
            cancel_markdown_session(session)
            messages.info(request, 'Import session cancelled.')
            return redirect('imports:dashboard')
        try:
            selected_indices = {int(index) for value in request.POST.getlist('selected') for index in value.split(',')}
            if 'match_updates' in request.POST:
                submitted = json.loads(request.POST['match_updates'])
                if not isinstance(submitted, dict) or any(not isinstance(value, str) for value in submitted.values()):
                    raise ValueError
                match_updates = {int(index): target for index, target in submitted.items() if target}
            else:
                match_updates = {
                    index: target for index in selected_indices if (target := request.POST.get(f'match-{index}'))
                }
        except ValueError:
            messages.error(request, 'Invalid card selection.')
            return redirect('imports:markdown-preview', session_id=session.id)
        try:
            import_record = apply_markdown_session(session, selected_indices=selected_indices, match_updates=match_updates)
        except MarkdownImportError as exc:
            messages.error(request, f'Unable to apply import: {exc}')
        else:
            _show_import_result(request, import_record.summary)
            return redirect('imports:dashboard')

    statuses = {'all': 'All', 'new': 'New', 'updated': 'Updated', 'invalid': 'Invalid', 'unchanged': 'Unchanged'}
    counts = dict.fromkeys(statuses, 0)
    counts['all'] = len(cards)
    selected_count = 0
    rows = []
    for card in cards:
        status = markdown_card_status(card)
        counts[status] += 1
        index = card['index']
        included = status in {'new', 'updated'} and (selected_indices is None or index in selected_indices)
        selected_count += int(included)
        rows.append(({**card, 'included': included, 'match_choice': match_updates.get(index)}, status, statuses[status]))
    return render(
        request,
        'imports/preview.html',
        {
            'session': session,
            'rows': rows,
            'filters': [(status, label, counts[status]) for status, label in statuses.items()],
            'selected_count': selected_count,
            'invalid_count': counts['invalid'],
            'summary': summary,
        },
    )


@login_required
def cancel_markdown(request: HttpRequest, session_id: str) -> HttpResponse:
    if request.method != 'POST':
        raise Http404
    session = get_object_or_404(
        ImportSession,
        id=session_id,
        user=request.user,
        kind='markdown',
    )
    cancel_markdown_session(session)
    messages.info(request, 'Import session cancelled.')
    return redirect('imports:dashboard')
