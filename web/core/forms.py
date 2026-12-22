from __future__ import annotations

import json
from typing import Iterable

from django import forms

from .models import Card, CardReviewNote, Deck, StudySet, UserSettings
from .widgets import SearchableDeckSelect


def _normalise_tags(raw: Iterable[str]) -> list[str]:
    cleaned = []
    for item in raw:
        trimmed = item.strip()
        if trimmed and trimmed not in cleaned:
            cleaned.append(trimmed)
    return cleaned


class DeckForm(forms.ModelForm):
    class Meta:
        model = Deck
        fields = ['name', 'parent', 'description', 'daily_study_limit']
        labels = {'daily_study_limit': 'Daily study limit'}
        widgets = {
            'name': forms.TextInput(attrs={'class': 'w-full border rounded p-2'}),
            'parent': SearchableDeckSelect(attrs={'class': 'w-full border rounded p-2'}),
            'description': forms.Textarea(attrs={'class': 'w-full border rounded p-2', 'rows': 3}),
            'daily_study_limit': forms.NumberInput(attrs={'class': 'w-full border rounded p-2', 'min': 0}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        parent_field = self.fields['parent']
        if user is not None:
            queryset = Deck.objects.for_user(user).order_by('name')
            if self.instance.pk:
                queryset = queryset.exclude(pk=self.instance.pk)
            parent_field.queryset = queryset
        else:
            parent_field.queryset = Deck.objects.none()
        parent_field.empty_label = 'No parent (top level)'
        self.fields['daily_study_limit'].help_text = (
            'Maximum distinct cards per day across this deck and its subdecks. '
            'Leave blank for no additional limit. Enter 0 to stop starting cards in this deck.'
        )

    def clean_daily_study_limit(self):
        if self.add_prefix('daily_study_limit') not in self.data:
            return self.instance.daily_study_limit
        return self.cleaned_data['daily_study_limit']

    def save(self, commit: bool = True):
        deck = super().save(commit=False)
        if self.user is not None:
            deck.user = self.user
        if commit:
            deck.save()
        return deck


class StudySetForm(forms.ModelForm):
    class Meta:
        model = StudySet
        fields = ['name', 'kind', 'deck', 'tag', 'decks', 'tags', 'source_paths']
        labels = {
            'source_paths': 'Source notes',
        }
        widgets = {
            'name': forms.TextInput(attrs={'class': 'w-full border rounded p-2'}),
            'kind': forms.RadioSelect(attrs={'class': 'flex gap-4 text-sm'}),
            'deck': SearchableDeckSelect(attrs={'class': 'w-full border rounded p-2'}),
            'tag': forms.TextInput(attrs={'class': 'w-full border rounded p-2', 'placeholder': 'e.g. physics'}),
            'decks': forms.CheckboxSelectMultiple(attrs={'class': 'space-y-1'}),
            'tags': forms.CheckboxSelectMultiple(attrs={'class': 'space-y-1'}),
            'source_paths': forms.CheckboxSelectMultiple(attrs={'class': 'space-y-1'}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if user is not None:
            self.fields['deck'].queryset = Deck.objects.for_user(user).order_by('name')
            self.fields['decks'].queryset = Deck.objects.for_user(user).order_by('name')
            # Populate tags from user's cards
            user_tags = Card.objects.for_user(user).values_list('tags', flat=True)
            all_tags = set()
            for tag_list in user_tags:
                all_tags.update(tag_list)
            self.fields['tags'].choices = [(tag, tag) for tag in sorted(all_tags)]
            source_paths = (
                Card.objects.for_user(user)
                .exclude(source_path__isnull=True)
                .exclude(source_path='')
                .values_list('source_path', flat=True)
                .distinct()
            )
            self.fields['source_paths'].choices = [(path, path) for path in sorted(source_paths)]
        else:
            self.fields['deck'].queryset = Deck.objects.none()
            self.fields['decks'].queryset = Deck.objects.none()
            self.fields['tags'].choices = []
            self.fields['source_paths'].choices = []
        self.fields['deck'].required = False
        self.fields['tag'].required = False
        self.fields['decks'].required = False
        self.fields['tags'].required = False
        self.fields['source_paths'].required = False

    def clean(self):
        cleaned = super().clean()
        kind = cleaned.get('kind')
        deck = cleaned.get('deck')
        tag = (cleaned.get('tag') or '').strip()
        decks = cleaned.get('decks') or []
        tags = cleaned.get('tags') or []
        source_paths = cleaned.get('source_paths') or []
        name = (cleaned.get('name') or '').strip()
        if kind == StudySet.KIND_DECK:
            if not deck:
                self.add_error('deck', 'Select a deck to study.')
            elif not name:
                cleaned['name'] = deck.full_path()
        elif kind == StudySet.KIND_TAG:
            if not tag:
                self.add_error('tag', 'Enter a tag to study.')
            else:
                cleaned['tag'] = tag
                if not name:
                    cleaned['name'] = f"Tag: {tag}"
        elif kind == StudySet.KIND_CUSTOM:
            if not decks and not tags and not source_paths:
                self.add_error(None, 'Select at least one deck, tag, or source note.')
            if not name:
                parts = []
                if decks:
                    parts.append(f"{len(decks)} deck{'s' if len(decks) > 1 else ''}")
                if tags:
                    parts.append(f"{len(tags)} tag{'s' if len(tags) > 1 else ''}")
                if source_paths:
                    parts.append(f"{len(source_paths)} source note{'s' if len(source_paths) > 1 else ''}")
                cleaned['name'] = f"Custom: {', '.join(parts)}"
        else:
            self.add_error('kind', 'Choose how you want to study.')
        return cleaned

    def save(self, commit: bool = True):
        study_set = super().save(commit=False)
        if self.user is not None:
            study_set.user = self.user
        if study_set.kind != StudySet.KIND_CUSTOM or not self.cleaned_data.get('source_paths'):
            study_set.source_root_deck = None
        if commit:
            study_set.save()
            if study_set.kind == StudySet.KIND_CUSTOM:
                study_set.decks.set(self.cleaned_data['decks'])
        return study_set


class CardForm(forms.ModelForm):
    tags = forms.CharField(
        required=False,
        help_text='Comma-separated tags',
        widget=forms.TextInput(attrs={'class': 'w-full border rounded p-2'}),
    )
    class Meta:
        model = Card
        fields = ['deck', 'front_md', 'back_md', 'tags']
        widgets = {
            'deck': SearchableDeckSelect(attrs={'class': 'w-full border rounded p-2'}),
            'front_md': forms.Textarea(attrs={'class': 'w-full border rounded p-2 font-mono', 'rows': 5}),
            'back_md': forms.Textarea(attrs={'class': 'w-full border rounded p-2 font-mono', 'rows': 5}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if user is not None:
            self.fields['deck'].queryset = Deck.objects.for_user(user).order_by('name')
        else:
            self.fields['deck'].queryset = Deck.objects.none()
        if self.instance.pk:
            self.initial['tags'] = ', '.join(self.instance.tags)

    def clean_tags(self):
        raw = self.cleaned_data.get('tags', '')
        if isinstance(raw, list):
            return _normalise_tags(raw)
        parts = raw.split(',') if raw else []
        return _normalise_tags(parts)

    def save(self, commit: bool = True):
        card = super().save(commit=False)
        if self.user is not None:
            card.user = self.user
        card.tags = self.cleaned_data.get('tags', [])
        if commit:
            card.save()
        return card


class CardReviewNoteForm(forms.ModelForm):
    class Meta:
        model = CardReviewNote
        fields = ['note']


class CardFilterForm(forms.Form):
    needs_review = forms.BooleanField(required=False)
    deck = forms.ModelChoiceField(queryset=Deck.objects.none(), required=False, widget=SearchableDeckSelect)
    tag = forms.CharField(required=False)
    q = forms.CharField(required=False, label='Search')

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields['deck'].queryset = Deck.objects.filter(user=user).order_by('name')
        self.fields['deck'].widget.attrs.update({'class': 'border rounded p-2'})
        self.fields['tag'].widget.attrs.update({'class': 'border rounded p-2', 'placeholder': 'Tag'})
        self.fields['q'].widget.attrs.update({'class': 'border rounded p-2', 'placeholder': 'Search text'})


class KnowledgeMapImportForm(forms.Form):
    json_file = forms.FileField(
        required=False,
        label='JSON file',
        help_text='Upload a JSON file that defines your knowledge map.',
    )
    json_text = forms.CharField(
        required=False,
        label='Or paste JSON',
        widget=forms.Textarea(attrs={'rows': 12}),
        help_text='Paste JSON if you generated the map elsewhere.',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['json_file'].widget.attrs.update({'class': 'w-full text-sm'})
        self.fields['json_text'].widget.attrs.update(
            {'class': 'w-full border rounded p-2 font-mono text-xs'}
        )

    def clean(self):
        cleaned = super().clean()
        uploaded = cleaned.get('json_file')
        pasted = (cleaned.get('json_text') or '').strip()
        raw_text = ''
        if uploaded:
            try:
                content = uploaded.read()
            except Exception as exc:  # pragma: no cover - defensive branch
                raise forms.ValidationError(f'Unable to read uploaded file: {exc}') from exc
            try:
                raw_text = content.decode('utf-8')
            except UnicodeDecodeError as exc:
                raise forms.ValidationError('Uploaded file must be UTF-8 encoded JSON.') from exc
        elif pasted:
            raw_text = pasted
        else:
            raise forms.ValidationError('Upload a JSON file or paste JSON into the form.')
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise forms.ValidationError(f'Invalid JSON: {exc}') from exc
        cleaned['payload'] = payload
        return cleaned


class UserSettingsForm(forms.ModelForm):
    daily_study_goal = forms.IntegerField(
        required=False, min_value=1, max_value=2_147_483_647,
        label='Cards per study day',
        widget=forms.NumberInput(attrs={
            'class': 'w-full rounded-lg border border-slate-400 px-3 py-2 sm:max-w-44',
            'aria-describedby': 'daily-goal-help',
        }),
    )
    new_card_daily_limit = forms.IntegerField(
        min_value=0, widget=forms.NumberInput(attrs={'class': 'w-full border rounded p-2', 'min': 0}),
    )

    class Meta:
        model = UserSettings
        fields = [
            'default_deck',
            'default_study_set',
            'new_card_daily_limit',
            'notifications_enabled',
            'theme',
        ]
        widgets = {
            'default_deck': SearchableDeckSelect(attrs={'class': 'w-full border rounded p-2'}),
            'default_study_set': forms.Select(attrs={'class': 'w-full border rounded p-2'}),
            'notifications_enabled': forms.CheckboxInput(attrs={'class': 'h-4 w-4 text-indigo-600'}),
            'theme': forms.Select(attrs={'class': 'w-full border rounded p-2'}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields['default_deck'].queryset = Deck.objects.for_user(user).order_by('name')
            self.fields['default_study_set'].queryset = StudySet.objects.for_user(user).order_by('name')
        else:
            self.fields['default_deck'].queryset = Deck.objects.none()
            self.fields['default_study_set'].queryset = StudySet.objects.none()
        self.fields['theme'].widget.choices = [
            ('system', 'System'),
            ('light', 'Light'),
            ('dark', 'Dark'),
        ]
