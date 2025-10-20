from django.db import migrations, models

class Migration(migrations.Migration):

    dependencies = [
        ('app', '0009_transcriptrequest_amount_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='feeclearance',
            name='rejection_reason',
            field=models.TextField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name='feeclearance',
            name='rejection_file',
            field=models.FileField(upload_to='clearance_rejections/', null=True, blank=True),
        ),
    ]
