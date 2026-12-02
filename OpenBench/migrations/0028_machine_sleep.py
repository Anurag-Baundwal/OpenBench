# Machine.device, Machine.sleep and Machine.sleep_at: remote Sleep and Wake for
# Machines. Existing Machines get no device and are awake.

from django.db import migrations, models

class Migration(migrations.Migration):

    dependencies = [
        ('OpenBench', '0027_scaled'),
    ]

    operations = [
        migrations.AddField(
            model_name='machine',
            name='device',
            field=models.CharField(blank=True, db_index=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='machine',
            name='sleep',
            field=models.CharField(blank=True, default='', max_length=8),
        ),
        migrations.AddField(
            model_name='machine',
            name='sleep_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
