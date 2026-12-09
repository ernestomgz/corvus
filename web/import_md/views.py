from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from core.models import Import, ImportSession
from import_anki.forms import AnkiImportForm

from .forms import MarkdownImportForm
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


@login_required
def dashboard(request: HttpRequest) -> HttpResponse:
    markdown_form = MarkdownImportForm(user=request.user)
    anki_form = AnkiImportForm(user=request.user)
    recent_imports = Import.objects.filter(user=request.user).order_by('-created_at')[:10]
    pending_sessions = ImportSession.objects.filter(
        user=request.user, kind='markdown', status='ready'
    ).order_by('-created_at')
    return render(
        request,
        'imports/dashboard.html',
        {
            'markdown_form': markdown_form,
            'anki_form': anki_form,
            'imports': recent_imports,
            'sessions': pending_sessions,
        },
    )


@login_required
def upload_markdown(request: HttpRequest) -> HttpResponse:
    if request.method != 'POST':
        return redirect('imports:dashboard')
    form = MarkdownImportForm(request.POST, request.FILES, user=request.user)
    if form.is_valid():
        archive = form.cleaned_data['archive']
        deck = form.cleaned_data['deck']
        try:
            session = prepare_markdown_session(user=request.user, deck=deck, uploaded_file=archive)
        except MarkdownImportError as exc:
            messages.error(request, f"Import failed: {exc}")
            return redirect('imports:dashboard')
        payload = session.payload or {}
        summary = payload.get('summary') or {}
        has_errors = summary.get('has_errors')
        if has_errors or request.POST.get('mode') != 'immediate':
            return redirect('imports:markdown-preview', session_id=session.id)
        try:
            import_record = apply_markdown_session(session)
        except MarkdownImportError as exc:
            messages.error(request, f'Unable to apply import: {exc}')
            return redirect('imports:markdown-preview', session_id=session.id)
        _show_import_result(request, import_record.summary)
        return redirect('imports:dashboard')
    anki_form = AnkiImportForm(user=request.user)
    recent_imports = Import.objects.filter(user=request.user).order_by('-created_at')[:10]
    pending_sessions = ImportSession.objects.filter(
        user=request.user, kind='markdown', status='ready'
    ).order_by('-created_at')
    return render(
        request,
        'imports/dashboard.html',
        {
            'markdown_form': form,
            'anki_form': anki_form,
            'imports': recent_imports,
            'sessions': pending_sessions,
        },
    )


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
    if request.method == 'POST':
        action = request.POST.get('action', 'apply')
        if action == 'cancel':
            cancel_markdown_session(session)
            messages.info(request, 'Import session cancelled.')
            return redirect('imports:dashboard')
        try:
            selected_indices = {int(index) for value in request.POST.getlist('selected') for index in value.split(',')}
        except ValueError:
            messages.error(request, 'Invalid card selection.')
            return redirect('imports:markdown-preview', session_id=session.id)
        try:
            import_record = apply_markdown_session(session, selected_indices=selected_indices)
        except MarkdownImportError as exc:
            messages.error(request, f'Unable to apply import: {exc}')
            return redirect('imports:markdown-preview', session_id=session.id)
        _show_import_result(request, import_record.summary)
        return redirect('imports:dashboard')

    statuses = {'all': 'All', 'new': 'New', 'updated': 'Updated', 'invalid': 'Invalid', 'unchanged': 'Unchanged'}
    counts = dict.fromkeys(statuses, 0)
    counts['all'] = len(cards)
    rows = []
    for card in cards:
        status = markdown_card_status(card)
        counts[status] += 1
        rows.append((card, status, statuses[status]))
    return render(
        request,
        'imports/preview.html',
        {
            'session': session,
            'rows': rows,
            'filters': [(status, label, counts[status]) for status, label in statuses.items()],
            'selected_count': counts['new'] + counts['updated'],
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
