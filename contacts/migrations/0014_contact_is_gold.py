from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('contacts', '0013_normalize_dirty_account_types'),
    ]

    operations = [
        migrations.AddField(
            model_name='contact',
            name='is_gold',
            field=models.BooleanField(db_index=True, default=False, verbose_name='عميل ذهبي (Gold)'),
        ),
    ]
