import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("leave", "0001_initial"),
        ("reservation", "0002_reservation_cancellation_note"),
    ]

    operations = [
        migrations.AddField(
            model_name="leaverequest",
            name="cancelled_reservation_count",
            field=models.PositiveIntegerField(editable=False, null=True),
        ),
        migrations.CreateModel(
            name="LeaveReservationCancellation",
            fields=[
                ("reservation", models.OneToOneField(
                    on_delete=django.db.models.deletion.PROTECT, primary_key=True, serialize=False,
                    to="reservation.reservation",
                )),
                ("leave", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="reservation_cancellations", to="leave.leaverequest",
                )),
            ],
        ),
    ]
