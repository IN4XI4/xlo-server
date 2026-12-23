import re
import random
import string
from datetime import datetime, timezone

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.mail import send_mail
from django.core.exceptions import ObjectDoesNotExist
from django.core.files.storage import default_storage
from django.db.models import F, IntegerField, OuterRef, Q, Subquery
from django.shortcuts import get_object_or_404
from django.utils.timezone import now
from django_countries import countries
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token
from rest_framework import viewsets, status
from rest_framework.authtoken.models import Token
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.blog.models import Card, Like, Story, Comment, UserStoryView

from apps.users.models import CustomUser, ProfileColor, Experience, Gender, UserBadge, Follow
from apps.users.permissions import UserPermissions, FollowPermissions
from apps.users.serializers import (
    UserSerializer,
    ReadOnlyUserSerializer,
    PasswordResetSerializer,
    UserMeSerializer,
    CompleteUserSerializer,
    UserBadgeInfoSerializer,
    ProfileColorSerializer,
    ExperienceSerializer,
    GenderSerializer,
    UserProfileDetailSerializer,
    OwnerUserProfileSerializer,
    PublicUserSerializer,
    ProfileStorySerializer,
    UserBadgeSerializer,
    FollowSerializer,
)
from apps.users.utils import (
    award_activity_points,
    generate_unique_username,
    get_activity_stats,
    get_categories_stats,
    get_profile_stats,
    get_ranking_stats,
)


CATALOG_CACHE_TIMEOUT = 60 * 60 * 24  # 24h; invalidated early via post_save/post_delete signals
PROFILE_STATS_DAYS = 90
PROFILE_ACTIVITY_CACHE_TIMEOUT = 60 * 5  # 5 min, for activity, categories and ranking; new data shows up once it expires
PROFILE_STORIES_ORDERINGS = ("-created_time", "-views_count", "-likes_count", "-comments_count")


class SubqueryCount(Subquery):
    """COUNT(*) of a correlated subquery."""

    template = "(SELECT COUNT(*) FROM (%(subquery)s) _count)"
    output_field = IntegerField()


class ProfileStoriesPagination(PageNumberPagination):
    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 50


class CountryListView(APIView):
    def get(self, request, *args, **kwargs):
        data = cache.get_or_set("users:countries", lambda: list(countries), CATALOG_CACHE_TIMEOUT)
        return Response(data)


class ProfileColorViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = ProfileColor.objects.all().order_by("id")
    serializer_class = ProfileColorSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def list(self, request, *args, **kwargs):
        data = cache.get_or_set(
            "users:profile_colors",
            lambda: self.get_serializer(self.get_queryset(), many=True).data,
            CATALOG_CACHE_TIMEOUT,
        )
        return Response(data)


class ExperienceViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Experience.objects.all().order_by("id")
    serializer_class = ExperienceSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def list(self, request, *args, **kwargs):
        data = cache.get_or_set(
            "users:experience",
            lambda: self.get_serializer(self.get_queryset(), many=True).data,
            CATALOG_CACHE_TIMEOUT,
        )
        return Response(data)


class GenderViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Gender.objects.all().order_by("id")
    serializer_class = GenderSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def list(self, request, *args, **kwargs):
        data = cache.get_or_set(
            "users:genders",
            lambda: self.get_serializer(self.get_queryset(), many=True).data,
            CATALOG_CACHE_TIMEOUT,
        )
        return Response(data)


class UserViewSet(viewsets.ModelViewSet):
    queryset = CustomUser.objects.all()
    serializer_class = UserSerializer
    permission_classes = [UserPermissions]
    # Set per action (profile_stats, activity); actions must override an existing attribute.
    throttle_scope = None

    def get_serializer_class(self):
        if self.action in ["update", "partial_update"]:
            return CompleteUserSerializer
        elif self.action == "retrieve":
            if not self.request.user.is_authenticated:
                return PublicUserSerializer
            if str(self.kwargs.get("pk")) == str(self.request.user.pk):
                return OwnerUserProfileSerializer
            return UserProfileDetailSerializer
        return UserSerializer

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.action == "retrieve":
            return queryset.select_related("profile_color", "experience")
        return queryset

    def perform_update(self, serializer):
        instance = self.get_object()

        if "profile_picture" in serializer.validated_data.keys():
            if instance.profile_picture and instance.profile_picture != serializer.validated_data.get(
                "profile_picture"
            ):
                if default_storage.exists(instance.profile_picture.name):
                    default_storage.delete(instance.profile_picture.name)

        serializer.save()

    @action(detail=False, methods=["post"])
    def send_reset_code(self, request, pk=None):
        email = request.data.get("email")
        if not email:
            return Response({"error": "Email is required."}, status=400)
        try:
            user = CustomUser.objects.get(email=email)
        except ObjectDoesNotExist:
            return Response({"error": "User not found."}, status=404)
        reset_code = "".join(random.choices(string.ascii_letters + string.digits, k=6))

        user.reset_code = reset_code
        user.save()

        send_mail(
            "Reset your password",
            f"Use the following code to reset your password: {reset_code}. Access https://www.mixelo.io/login?view=resetpassword to proceed.",
            settings.DEFAULT_FROM_EMAIL,
            [user.email],
            fail_silently=False,
        )
        return Response({"message": "Reset code sent to email."})

    @action(detail=False, methods=["post"])
    def reset_password(self, request):
        serializer = PasswordResetSerializer(data=request.data)
        if serializer.is_valid():
            reset_code = serializer.validated_data["reset_code"]
            try:
                user = CustomUser.objects.get(reset_code=reset_code)
            except CustomUser.DoesNotExist:
                return Response(
                    {"detail": "Invalid reset code."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            user.set_password(serializer.validated_data["password"])
            user.reset_code = None
            user.save()
            return Response({"message": "Password reset successfully.", "email": user.email})
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=["post"], url_path="google_login")
    def google_login(self, request):
        token = request.data.get("id_token")
        if not token:
            return Response({"error": "id_token is required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            payload = google_id_token.verify_oauth2_token(
                token, google_requests.Request(), settings.GOOGLE_OAUTH_CLIENT_ID
            )
        except ValueError:
            return Response({"error": "Invalid Google token."}, status=status.HTTP_401_UNAUTHORIZED)

        if not payload.get("email_verified"):
            return Response({"error": "Google email is not verified."}, status=status.HTTP_400_BAD_REQUEST)

        email = payload["email"]
        google_sub = payload["sub"]

        user = CustomUser.objects.filter(email__iexact=email).first()
        if user is None:
            user = CustomUser.objects.create(
                username=generate_unique_username(email),
                email=email,
                first_name=payload.get("given_name", ""),
                last_name=payload.get("family_name", ""),
                google_id=google_sub,
            )
            user.set_unusable_password()
            user.save(update_fields=["password"])
        elif not user.google_id:
            user.google_id = google_sub
            user.save(update_fields=["google_id"])

        auth_token, _ = Token.objects.get_or_create(user=user)
        return Response({"token": auth_token.key})

    @action(detail=False, methods=["get"], url_path="me")
    def me(self, request, *args, **kwargs):
        """
        Return basic information about the authenticated user.
        """
        user = request.user
        if not user.is_authenticated:
            return Response(status=status.HTTP_401_UNAUTHORIZED)
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Conditional update: if several requests arrive at once, only one counts the day and awards the point.
        first_visit_today = (
            CustomUser.objects.filter(pk=user.pk)
            .filter(Q(last_login__isnull=True) | Q(last_login__lt=today_start))
            .update(active_days=F("active_days") + 1, last_login=now)
        )
        if first_visit_today:
            user.refresh_from_db(fields=["active_days", "last_login"])
            award_activity_points(user, "daily_login")
        serializer = UserMeSerializer(request.user, context={"request": request})
        return Response(serializer.data)

    @action(detail=False, methods=["get"], url_path="profile")
    def profile(self, request, *args, **kwargs):
        """
        Return all information about the authenticated user.
        """
        if not request.user.is_authenticated:
            return Response(status=status.HTTP_401_UNAUTHORIZED)
        serializer = CompleteUserSerializer(request.user, context={"request": request})
        return Response(serializer.data)

    @action(detail=False, methods=["get"], url_path="user-badge-information")
    def user_badge_information(self, request, *args, **kwargs):
        """
        Return all information about the authenticated user.
        """
        if not request.user.is_authenticated:
            return Response(status=status.HTTP_401_UNAUTHORIZED)
        serializer = UserBadgeInfoSerializer(request.user, context={"request": request})
        return Response(serializer.data)

    @action(
        detail=False,
        methods=["get"],
        url_path="profile-stats",
        permission_classes=[IsAuthenticated],
        throttle_classes=[ScopedRateThrottle],
        throttle_scope="profile_stats",
    )
    def profile_stats(self, request, *args, **kwargs):
        """
        Return the profile stats of the authenticated user. Private: always uses
        request.user and accepts no user id or query params.
        """
        response = Response(get_profile_stats(request.user, PROFILE_STATS_DAYS))
        response["Cache-Control"] = "private, no-store"
        return response

    @action(
        detail=True,
        methods=["get"],
        url_path="activity",
        permission_classes=[AllowAny],
        throttle_classes=[ScopedRateThrottle],
        throttle_scope="profile_activity",
    )
    def activity(self, request, pk=None):
        """
        Return the learning activity (heatmap, streaks, cards read, stories viewed) of
        any active user. Public, the same for every viewer, and cached for a few minutes.
        """
        user = get_object_or_404(CustomUser, pk=pk, is_active=True)
        data = cache.get_or_set(
            f"users:activity:{user.pk}", lambda: get_activity_stats(user), PROFILE_ACTIVITY_CACHE_TIMEOUT
        )
        return Response(data)

    @action(
        detail=True,
        methods=["get"],
        url_path="categories",
        permission_classes=[AllowAny],
        throttle_classes=[ScopedRateThrottle],
        throttle_scope="profile_categories",
    )
    def categories(self, request, pk=None):
        """
        Return how many stories of each category (TopicTag) any active user has read,
        plus the scale for the bars. Public, the same for every viewer, and cached for a
        few minutes.
        """
        user = get_object_or_404(CustomUser, pk=pk, is_active=True)
        data = cache.get_or_set(
            f"users:categories:{user.pk}", lambda: get_categories_stats(user), PROFILE_ACTIVITY_CACHE_TIMEOUT
        )
        return Response(data)

    @action(
        detail=True,
        methods=["get"],
        url_path="ranking",
        permission_classes=[IsAuthenticated],
        throttle_classes=[ScopedRateThrottle],
        throttle_scope="profile_ranking",
    )
    def ranking(self, request, pk=None):
        """
        Return the ranking summary of any active user (global by points and by average
        score, and their best topics). Any authenticated user can see it; cached for a
        few minutes.
        """
        user = get_object_or_404(CustomUser, pk=pk, is_active=True)
        data = cache.get_or_set(
            f"users:ranking:{user.pk}", lambda: get_ranking_stats(user), PROFILE_ACTIVITY_CACHE_TIMEOUT
        )
        return Response(data)

    @action(
        detail=True,
        methods=["get"],
        url_path="stories",
        permission_classes=[AllowAny],
        throttle_classes=[ScopedRateThrottle],
        throttle_scope="profile_stories",
    )
    def stories(self, request, pk=None):
        """Paginated stories of a user for the profile table, filtered by viewer."""
        user = get_object_or_404(CustomUser, pk=pk, is_active=True)

        queryset = Story.objects.filter(user=user, is_active=True)
        if not request.user.is_authenticated:
            queryset = queryset.filter(is_private=False, free_access=True)
        elif request.user.pk != user.pk:
            queryset = queryset.filter(is_private=False)

        story_content_type = ContentType.objects.get_for_model(Story)
        queryset = queryset.select_related("topic").annotate(
            likes_count=SubqueryCount(
                Like.objects.filter(content_type=story_content_type, object_id=OuterRef("pk"), liked=True)
            ),
            comments_count=SubqueryCount(Comment.objects.filter(story=OuterRef("pk"), is_active=True)),
            cards_count=SubqueryCount(Card.objects.filter(story=OuterRef("pk"))),
        )

        ordering = request.query_params.get("ordering")
        if ordering not in PROFILE_STORIES_ORDERINGS:
            ordering = "-created_time"
        queryset = queryset.order_by(ordering, "-id")

        paginator = ProfileStoriesPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        serializer = ProfileStorySerializer(page, many=True, context={"request": request})
        return paginator.get_paginated_response(serializer.data)

    @action(detail=False, methods=["put"])
    def update_password(self, request):
        user = request.user
        if not user.is_authenticated:
            return Response({"error": "Authentication required."}, status=status.HTTP_401_UNAUTHORIZED)

        current_password = request.data.get("current_password")
        new_password = request.data.get("password")
        confirm_password = request.data.get("confirm_password")

        if not user.check_password(current_password):
            return Response({"error": "Current password is incorrect."}, status=status.HTTP_400_BAD_REQUEST)

        if new_password != confirm_password:
            return Response(
                {"error": "Password and confirm password do not match."}, status=status.HTTP_400_BAD_REQUEST
            )

        if (
            len(new_password) < 10
            or len(new_password) > 100
            or not re.search("[a-z]", new_password)
            or not re.search("[!@#?]", new_password)
        ):
            return Response(
                {"error": "New password does not meet the security requirements."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        user.save()

        return Response({"message": "Password updated successfully."})


class RankingPagination(PageNumberPagination):
    page_size = 15


class ReadOnlyUserViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ReadOnlyUserSerializer
    queryset = CustomUser.objects.all()
    pagination_class = RankingPagination
    filterset_fields = {
        "username": ("exact", "in", "icontains"),
        "average_score": ("exact", "gte", "lte"),
        "points": ("exact", "gte", "lte"),
    }
    ordering_fields = ["points", "average_score"]

    def get_queryset(self):
        qs = super().get_queryset()
        search = self.request.query_params.get("search", "").strip()
        if search:
            qs = qs.filter(Q(first_name__icontains=search) | Q(last_name__icontains=search))

        qs = qs.filter(points__gt=0)

        return qs


class UserBadgeViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Badges are awarded only by the system (update-badges), never created, edited or deleted by users.
    """

    queryset = UserBadge.objects.all().order_by("id")
    serializer_class = UserBadgeSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None
    filterset_fields = {
        "user": ("exact",),
        "badge_type": ("exact",),
        "level": ("exact",),
    }

    def list(self, request, *args, **kwargs):
        # Always scoped to one user: without it the whole table would be returned unpaginated.
        if not request.query_params.get("user"):
            return Response({"user": ["This query param is required."]}, status=status.HTTP_400_BAD_REQUEST)
        return super().list(request, *args, **kwargs)

    @action(detail=False, methods=["post"], url_path="update-badges")
    def update_badges(self, request):
        user = request.user
        badges_to_add = []

        user_badges = UserBadge.objects.filter(user=user).values_list("badge_type", "level")
        user_badges_set = set(user_badges)

        # 1. Veteran Badge
        member_since = user.date_joined
        months_as_member = (now() - member_since).days // 30
        veteran_levels = {
            3: "Bronze",
            6: "Silver",
            12: "Gold",
            18: "Obsidian",
            24: "Mixelo",
        }
        for months, level in veteran_levels.items():
            if months_as_member >= months and ("VETERAN", level) not in user_badges_set:
                badges_to_add.append(UserBadge(user=user, badge_type="VETERAN", level=level))

        # 2. Storyteller Badge
        stories_count = user.stories.count()
        storyteller_levels = {
            5: "Bronze",
            20: "Silver",
            50: "Gold",
            100: "Obsidian",
            200: "Mixelo",
        }
        for stories, level in storyteller_levels.items():
            if stories_count >= stories and ("STORYTELLER", level) not in user_badges_set:
                badges_to_add.append(UserBadge(user=user, badge_type="STORYTELLER", level=level))

        # 3. Popular Badge
        story_likes = Like.objects.filter(
            content_type=ContentType.objects.get_for_model(Story),
            object_id__in=user.stories.values_list("id", flat=True),
            liked=True,
        ).count()

        comment_likes = Like.objects.filter(
            content_type=ContentType.objects.get_for_model(Comment),
            object_id__in=Comment.objects.filter(user=user).values_list("id", flat=True),
            liked=True,
        ).count()

        total_likes = story_likes + comment_likes

        popular_levels = {
            5: "Bronze",
            20: "Silver",
            50: "Gold",
            100: "Obsidian",
            200: "Mixelo",
        }
        for likes, level in popular_levels.items():
            if total_likes >= likes and ("POPULAR", level) not in user_badges_set:
                badges_to_add.append(UserBadge(user=user, badge_type="POPULAR", level=level))

        # 4. Collaborator Badge
        comments_count = user.comment_set.count()

        collaborator_levels = {
            10: "Bronze",
            30: "Silver",
            70: "Gold",
            130: "Obsidian",
            250: "Mixelo",
        }
        for comments, level in collaborator_levels.items():
            if comments_count >= comments and ("COLLABORATOR", level) not in user_badges_set:
                badges_to_add.append(UserBadge(user=user, badge_type="COLLABORATOR", level=level))

        # 5. Explorer Badge
        viewed_stories = UserStoryView.objects.filter(user=user).count()

        explorer_levels = {
            15: "Bronze",
            50: "Silver",
            100: "Gold",
            200: "Obsidian",
            400: "Mixelo",
        }
        for count, level in explorer_levels.items():
            if viewed_stories >= count and ("EXPLORER", level) not in user_badges_set:
                badges_to_add.append(UserBadge(user=user, badge_type="EXPLORER", level=level))

        if badges_to_add:
            created_badges = UserBadge.objects.bulk_create(badges_to_add, ignore_conflicts=True)

            serialized_badges = UserBadgeSerializer(created_badges, many=True).data
            return Response(
                {
                    "message": f"{len(created_badges)} badges added.",
                    "badges": serialized_badges,
                },
                status=status.HTTP_200_OK,
            )

        return Response(
            {"message": "No new badges were added."},
            status=status.HTTP_200_OK,
        )


class FollowViewSet(viewsets.ModelViewSet):
    serializer_class = FollowSerializer
    permission_classes = [FollowPermissions]
    http_method_names = ["get", "post", "delete", "head", "options"]
    filterset_fields = {
        "follower": ("exact", "in"),
        "followed": ("exact", "in"),
        "created_at": ("exact", "gte", "lte"),
    }

    def get_queryset(self):
        return Follow.objects.filter(follower__is_active=True, followed__is_active=True).select_related(
            "follower", "followed"
        )

    def perform_create(self, serializer):
        serializer.save(follower=self.request.user)
