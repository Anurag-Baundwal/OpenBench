# EngineConfig.scaled and Test.scaled: variant engines whose tests are scaled by NPS, as 4PC Teams
# tests are. Existing engines and tests get False, which keeps variant tests at their nominal time
# control.

from django.db import migrations, models

class Migration(migrations.Migration):

    dependencies = [
        ('OpenBench', '0026_duck_dfrc_book'),
    ]

    operations = [
        migrations.AddField(
            model_name='engineconfig',
            name='scaled',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='test',
            name='scaled',
            field=models.BooleanField(default=False),
        ),
    ]
