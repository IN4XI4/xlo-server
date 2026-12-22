from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator

AUDIO_EXTENSIONS = ["mp3", "m4a", "wav", "ogg", "webm", "aac"]


def validate_file_size(value, max_size):
    if value.size > max_size:
        raise ValidationError(f"El archivo es demasiado grande. Máximo permitido: {max_size / (1024 * 1024)}MB.")


def audio_file_size(value):
    validate_file_size(value, 1 * 1024 * 1024)  # 1 MB


audio_extension_validator = FileExtensionValidator(allowed_extensions=AUDIO_EXTENSIONS)
