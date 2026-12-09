import os

from django.db import models
from xloserver.constants import ACTIVITY_POINT_ACTIONS
from django.conf import settings
from django.core.cache import cache
from django.dispatch import receiver
from django.db.models.signals import post_save, post_delete
from django.contrib.auth.models import AbstractUser, UserManager
from rest_framework.authtoken.models import Token
from django_countries.fields import CountryField


class MrvUserManager(UserManager):
    def create_superuser(self, email, password, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return self._create_user(email=email, username=email, password=password, **extra_fields)


def content_file_name(instance, filename):
    return os.path.join("profile_pics", filename)


class ProfileColor(models.Model):
    color = models.CharField(max_length=10)

    def __str__(self):
        return str(self.color)


class Gender(models.Model):
    gender = models.CharField(max_length=50)

    def __str__(self):
        return str(self.gender)


class Experience(models.Model):
    experience = models.CharField(max_length=50)

    class Meta:
        verbose_name = "Experience"
        verbose_name_plural = "Experience"

    def __str__(self):
        return str(self.experience)


@receiver(post_save, sender=ProfileColor)
@receiver(post_delete, sender=ProfileColor)
def invalidate_profile_colors_cache(sender, **kwargs):
    cache.delete("users:profile_colors")


@receiver(post_save, sender=Gender)
@receiver(post_delete, sender=Gender)
def invalidate_genders_cache(sender, **kwargs):
    cache.delete("users:genders")


@receiver(post_save, sender=Experience)
@receiver(post_delete, sender=Experience)
def invalidate_experience_cache(sender, **kwargs):
    cache.delete("users:experience")


class CustomUser(AbstractUser):
    email = models.EmailField(unique=True)
    birthday = models.DateField(auto_now=False, auto_now_add=False, null=True, blank=True)
    profile_picture = models.ImageField(upload_to=content_file_name, null=True, blank=True)
    updated_time = models.DateField(auto_now=True)
    profile_color = models.ForeignKey(ProfileColor, null=True, blank=True, on_delete=models.SET_NULL)
    gender = models.ForeignKey(Gender, null=True, blank=True, on_delete=models.SET_NULL)
    experience = models.ForeignKey(Experience, null=True, blank=True, on_delete=models.SET_NULL)
    biography = models.TextField(null=True, blank=True)
    profession = models.CharField(max_length=50, null=True, blank=True)
    website = models.CharField(max_length=50, null=True, blank=True)
    linkedin_profile = models.CharField(max_length=50, null=True, blank=True)
    country = CountryField(blank=True, null=True)
    reset_code = models.CharField(max_length=50, null=True, blank=True)
    active_days = models.IntegerField(default=0)
    google_id = models.CharField(max_length=255, unique=True, null=True, blank=True)

    # Settings fields:
    show_info = models.BooleanField(default=True)  # Shows detailed profile info to others
    email_weekly_recalls = models.BooleanField(default=True)  # Every week as a recall reminder
    email_new_stories = models.BooleanField(default=True)  # For liked topics
    email_reply = models.BooleanField(default=True)  # Everytime someone liked or replied your comment
    email_info = models.BooleanField(default=True)  # The admin is allowed to send emails anytime

    coin_balance = models.IntegerField(default=0)
    coin_last_updated_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    average_score = models.FloatField(default=0)
    points = models.IntegerField(default=0)
    level = models.PositiveSmallIntegerField(default=0)

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = []
    objects = MrvUserManager()

    class Meta(AbstractUser.Meta):
        # Rankings: ordering and counting users by points or average score.
        indexes = [
            models.Index(fields=["points"], name="users_customuser_points_idx"),
            models.Index(fields=["average_score"], name="users_customuser_avg_idx"),
        ]


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_auth_token(sender, instance=None, created=False, **kwargs):
    if created:
        Token.objects.create(user=instance)


@receiver(post_save, sender=CustomUser)
def setup_new_user(sender, instance, created, **kwargs):
    if created:
        from apps.base.models import Mentor
        from apps.wallet.models import CoinLedgerEntry

        Mentor.objects.create(user=instance, created_by=instance)

        from apps.blog.models import Notification

        WELCOME_COINS = 50
        CustomUser.objects.filter(pk=instance.pk).update(coin_balance=WELCOME_COINS)
        CoinLedgerEntry.objects.create(
            user=instance,
            entry_type=CoinLedgerEntry.Type.CREDIT,
            amount=WELCOME_COINS,
            reference_id="welcome_bonus",
            idempotency_key=f"welcome_bonus_{instance.pk}",
        )
        Notification.objects.create(
            user=instance,
            notification_type=Notification.Type.WELCOME,
            metadata={"coins_awarded": WELCOME_COINS},
        )


@receiver(post_save, sender=CustomUser)
def create_user_avatar(sender, instance, created, **kwargs):
    if created:
        from apps.avatar.models import (
            Avatar,
            AvatarItemCatalog,
            AvatarColorCatalog,
            AvatarSkinColorCatalog,
            UserUnlockedItem,
            UserUnlockedColor,
            UserUnlockedSkinColor,
            UserUnlockedEyesColor,
        )

        # Boy items
        face_item = UserUnlockedItem.objects.create(
            user=instance, catalog_item=AvatarItemCatalog.objects.get(code="BOY_FACE_1")
        )
        hair_item = UserUnlockedItem.objects.create(
            user=instance, catalog_item=AvatarItemCatalog.objects.get(code="BOY_HAIR_1")
        )
        shirt_item = UserUnlockedItem.objects.create(
            user=instance, catalog_item=AvatarItemCatalog.objects.get(code="BOY_SHIRT_1")
        )
        pants_item = UserUnlockedItem.objects.create(
            user=instance, catalog_item=AvatarItemCatalog.objects.get(code="BOY_PANT_1")
        )
        shoes_item = UserUnlockedItem.objects.create(
            user=instance, catalog_item=AvatarItemCatalog.objects.get(code="BOY_SHOE_1")
        )

        # Girl items
        UserUnlockedItem.objects.create(user=instance, catalog_item=AvatarItemCatalog.objects.get(code="GIRL_FACE_1"))
        UserUnlockedItem.objects.create(user=instance, catalog_item=AvatarItemCatalog.objects.get(code="GIRL_HAIR_1"))
        UserUnlockedItem.objects.create(user=instance, catalog_item=AvatarItemCatalog.objects.get(code="GIRL_SHIRT_1"))
        UserUnlockedItem.objects.create(user=instance, catalog_item=AvatarItemCatalog.objects.get(code="GIRL_PANT_1"))
        UserUnlockedItem.objects.create(user=instance, catalog_item=AvatarItemCatalog.objects.get(code="GIRL_SHOE_1"))

        # Colors
        color = UserUnlockedColor.objects.create(
            user=instance, catalog_item=AvatarColorCatalog.objects.get(code="BLACK")
        )
        skin_color = UserUnlockedSkinColor.objects.create(
            user=instance, catalog_item=AvatarSkinColorCatalog.objects.get(code="SKIN_LIGHT")
        )
        eyes_color = UserUnlockedEyesColor.objects.create(user=instance, color_code="BLACK")

        # Random bonus unlocks
        random_skin = AvatarSkinColorCatalog.objects.exclude(code="SKIN_LIGHT").order_by("?").first()
        random_color = AvatarColorCatalog.objects.exclude(code="BLACK").order_by("?").first()

        if random_skin:
            UserUnlockedSkinColor.objects.create(user=instance, catalog_item=random_skin)
        if random_color:
            UserUnlockedColor.objects.create(user=instance, catalog_item=random_color)

        Avatar.objects.create(
            user=instance,
            face_item=face_item,
            hair_item=hair_item,
            hair_color=color,
            shirt_item=shirt_item,
            shirt_color=color,
            pants_item=pants_item,
            pants_color=color,
            shoes_item=shoes_item,
            shoes_color=color,
            eyes_color=eyes_color,
            skin_color=skin_color,
        )


class BadgeTypes(models.TextChoices):
    VETERAN = "VETERAN", "Veteran"
    STORYTELLER = "STORYTELLER", "Storyteller"
    POPULAR = "POPULAR", "Popular"
    COLLABORATOR = "COLLABORATOR", "Collaborator"
    EXPLORER = "EXPLORER", "Explorer"


_LEVEL_COLORS = {
    "Bronze": ("#A97142", "#F0DEA4"),
    "Silver": ("#A7A7A7", "#DCDCDC"),
    "Gold": ("#BC9313", "#E4D4A1"),
    "Obsidian": ("#3E2856", "#B2A9BB"),
    "Mixelo": ("#3DB1FF", "#B8E3FF"),
}


class BadgeLevels(models.TextChoices):
    BRONZE = "Bronze", "Bronze"
    SILVER = "Silver", "Silver"
    GOLD = "Gold", "Gold"
    OBSIDIAN = "Obsidian", "Obsidian"
    MIXELO = "Mixelo", "Mixelo"

    @classmethod
    def get_colors(cls, level):
        return _LEVEL_COLORS.get(level, ("#FFFFFF", "#000000"))


class UserBadge(models.Model):
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name="badges")
    badge_type = models.CharField(max_length=20, choices=BadgeTypes.choices)
    level = models.CharField(max_length=20, choices=BadgeLevels.choices)
    awarded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "badge_type", "level")

    def __str__(self):
        return f"{self.user.username} - {self.get_badge_type_display()} ({self.level})"


class Follow(models.Model):
    follower = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name="following")
    followed = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name="followers")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("follower", "followed")
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.follower} -> {self.followed}"


ActivityPointActionKey = models.TextChoices(
    "ActivityPointActionKey", {key: key for key in ACTIVITY_POINT_ACTIONS}
)


class ActivityPoints(models.Model):
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name="activity_points_log")
    action_key = models.CharField(max_length=50, choices=ActivityPointActionKey.choices)
    points = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["user", "-created_at"])]
        verbose_name_plural = "Activity Points"

    def __str__(self):
        return f"{self.user} — {self.action_key} ({self.points} pts)"
