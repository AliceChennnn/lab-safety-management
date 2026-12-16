import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('fault', '0002_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='FaultBookingRecovery',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('reopened_at', models.DateTimeField()),
                ('with_repair', models.BooleanField()),
                ('fault', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='booking_recovery', to='fault.faultreport')),
                ('reopened_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='fault_booking_recoveries', to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
