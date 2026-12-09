from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from ..forms import CardFilterForm, CardForm, CardReviewNoteForm
from ..models import Card, CardReviewNote
from ..scheduling import ensure_state


@login_required
def card_list(request: HttpRequest) -> HttpResponse:
    form = CardFilterForm(request.GET or None, user=request.user)
    cards = Card.objects.for_user(request.user).select_related('deck', 'scheduling_state', 'review_note')
    if form.is_valid():
        deck = form.cleaned_data.get('deck')
        tag = form.cleaned_data.get('tag')
        query = form.cleaned_data.get('q')
        if deck:
            cards = cards.filter(deck_id__in=deck.descendant_ids())
        if tag:
            cards = cards.filter(tags__contains=[tag.strip()])
        if query:
            cards = cards.filter(Q(front_md__icontains=query) | Q(back_md__icontains=query))
        if form.cleaned_data.get('needs_review'):
            cards = cards.filter(review_note__isnull=False, review_note__resolved_at__isnull=True)
    cards = cards.order_by('-updated_at')
    return render(request, 'core/cards/list.html', {'cards': cards, 'filter_form': form})


@login_required
def card_detail(request: HttpRequest, pk) -> HttpResponse:
    card = get_object_or_404(
        Card.objects.select_related('deck', 'scheduling_state', 'review_note').prefetch_related('external_ids'),
        pk=pk,
        user=request.user,
    )
    ensure_state(card)
    return render(request, 'core/cards/detail.html', {'card': card})


@login_required
@require_POST
def card_review_note(request: HttpRequest, pk) -> HttpResponse:
    card = get_object_or_404(Card, pk=pk, user=request.user)
    action = request.POST.get('action')
    if action == 'resolve':
        now = timezone.now()
        CardReviewNote.objects.filter(card=card, resolved_at__isnull=True).update(resolved_at=now, updated_at=now)
        message = 'Review note resolved.'
    elif action == 'save':
        form = CardReviewNoteForm(request.POST)
        if not form.is_valid():
            template = 'core/cards/partials/review_note.html' if request.htmx else 'core/cards/detail.html'
            return render(request, template, {'card': card, 'note_form': form, 'review_note_open': True})
        CardReviewNote.objects.update_or_create(card=card, defaults={'note': form.cleaned_data['note'], 'resolved_at': None})
        message = 'Review note saved.'
    else:
        return HttpResponseBadRequest('Invalid review note action.')

    if request.htmx:
        return render(request, 'core/cards/partials/review_note.html', {
            'card': card, 'review_note_open': True, 'review_note_message': message,
        })
    messages.success(request, message)
    return redirect('cards:detail', pk=card.pk)


@login_required
def card_create(request: HttpRequest) -> HttpResponse:
    form = CardForm(request.POST or None, user=request.user)
    if request.method == 'POST':
        if form.is_valid():
            card = form.save()
            messages.success(request, 'Card created.')
            return redirect('cards:detail', pk=card.pk)
    return render(request, 'core/cards/form.html', {'form': form, 'card': None})


@login_required
def card_edit(request: HttpRequest, pk) -> HttpResponse:
    card = get_object_or_404(Card, pk=pk, user=request.user)
    form = CardForm(request.POST or None, instance=card, user=request.user)
    if request.method == 'POST':
        if form.is_valid():
            form.save()
            messages.success(request, 'Card updated.')
            return redirect('cards:detail', pk=pk)
    return render(request, 'core/cards/form.html', {'form': form, 'card': card})


@login_required
def card_delete(request: HttpRequest, pk) -> HttpResponse:
    card = get_object_or_404(Card, pk=pk, user=request.user)
    if request.method == 'POST':
        card.delete()
        messages.success(request, 'Card deleted.')
        return redirect('cards:list')
    return render(request, 'core/cards/confirm_delete.html', {'card': card})
