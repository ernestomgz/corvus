import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('core', '0004_card_review_note')]

    operations = [
        migrations.AddField(
            model_name='deck', name='daily_study_limit', field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='review', name='deck_at_review',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name='+', to='core.deck'),
        ),
        migrations.AddField(
            model_name='review', name='introduced_new_card', field=models.BooleanField(blank=True, null=True),
        ),
    ]
