from __future__ import annotations

from pathlib import PurePath
from zipfile import BadZipFile, ZipFile

from django import forms

from core.models import Deck
from core.widgets import SearchableDeckSelect


class ImportUploadForm(forms.Form):
    upload = forms.FileField(label='File', widget=forms.ClearableFileInput(attrs={
        'class': 'w-full rounded border p-2', 'accept': '.md,.zip,.apkg',
    }))
    deck = forms.ModelChoiceField(queryset=Deck.objects.none(), required=False, widget=SearchableDeckSelect(attrs={
        'class': 'w-full rounded border p-2',
    }))

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            self.fields['deck'].queryset = Deck.objects.for_user(user).order_by('name')
        self.fields['deck'].empty_label = 'No parent deck'

    def clean(self):
        data = super().clean()
        upload = data.get('upload')
        if not upload:
            return data
        extension = PurePath(upload.name).suffix.lower()
        if extension == '.apkg':
            if not data.get('deck') and 'deck' not in self.errors:
                self.add_error('deck', 'Select a destination deck for the Anki package.')
            data['kind'] = 'anki'
        elif extension in {'.md', '.zip'}:
            if extension == '.zip':
                try:
                    with ZipFile(upload) as archive:
                        if not any(not member.is_dir() and member.filename.lower().endswith('.md') for member in archive.infolist()):
                            self.add_error('upload', 'The ZIP archive must contain at least one Markdown file.')
                except BadZipFile:
                    self.add_error('upload', 'This file is not a valid ZIP archive.')
                finally:
                    upload.seek(0)
            data['kind'] = 'markdown'
        else:
            self.add_error('upload', 'Choose a Markdown (.md), ZIP (.zip), or Anki (.apkg) file.')
        return data


class MarkdownImportResult:
    def __init__(self, *, created: int, updated: int, skipped: int, media_copied: int):
        self.created = created
        self.updated = updated
        self.skipped = skipped
        self.media_copied = media_copied

    def to_dict(self) -> dict:
        return {
            'created': self.created,
            'updated': self.updated,
            'skipped': self.skipped,
            'media_copied': self.media_copied,
        }
