from django.forms import Select


class SearchableDeckSelect(Select):
    template_name = 'core/widgets/deck_select.html'
