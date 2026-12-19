from django.urls import path

from . import views

app_name = 'imports'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('upload/', views.upload, name='upload'),
    path('markdown/', views.upload, {'legacy_field': 'archive'}, name='markdown'),
    path('markdown/preview/<uuid:session_id>/', views.preview_markdown, name='markdown-preview'),
    path('markdown/preview/<uuid:session_id>/cancel/', views.cancel_markdown, name='markdown-cancel'),
    path('anki/', views.upload, {'legacy_field': 'package'}, name='anki'),
]
