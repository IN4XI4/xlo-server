import django.core.validators
from django.db import migrations, models

import apps.base.validators
import apps.blog.models


class Migration(migrations.Migration):

    dependencies = [
        ("blog", "0044_like_blog_like_content_idx"),
    ]

    operations = [
        migrations.AddField(
            model_name="block",
            name="audio",
            field=models.FileField(
                blank=True,
                null=True,
                upload_to=apps.blog.models.block_image_upload_path,
                validators=[
                    apps.base.validators.audio_file_size,
                    django.core.validators.FileExtensionValidator(
                        allowed_extensions=["mp3", "m4a", "wav", "ogg", "webm", "aac"]
                    ),
                ],
            ),
        ),
        migrations.AlterField(
            model_name="block",
            name="block_class",
            field=models.PositiveSmallIntegerField(
                choices=[
                    (1, "STANDARD"),
                    (2, "MONSTER"),
                    (3, "MENTOR"),
                    (4, "HERO"),
                    (5, "HIGHLIGHT"),
                    (6, "QUOTE"),
                    (7, "FLASHCARD"),
                    (8, "FACT"),
                    (9, "WONDER"),
                    (10, "QUESTION"),
                    (11, "TESTIMONIAL"),
                    (12, "REFLECTION"),
                    (13, "ILLUSTRATION"),
                    (14, "MULTICHOICE"),
                    (15, "AUDIO"),
                ],
                default=1,
            ),
        ),
    ]
