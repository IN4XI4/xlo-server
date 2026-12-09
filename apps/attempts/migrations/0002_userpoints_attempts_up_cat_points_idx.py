from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("attempts", "0001_initial"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="userpoints",
            index=models.Index(fields=["category", "-total_points"], name="attempts_up_cat_points_idx"),
        ),
    ]
