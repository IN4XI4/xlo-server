from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0014_alter_activitypoints_action_key"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="customuser",
            index=models.Index(fields=["points"], name="users_customuser_points_idx"),
        ),
        migrations.AddIndex(
            model_name="customuser",
            index=models.Index(fields=["average_score"], name="users_customuser_avg_idx"),
        ),
    ]
