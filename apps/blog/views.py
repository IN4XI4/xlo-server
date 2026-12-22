import json
import random


from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import F, OuterRef, Subquery, Q
from django.utils import timezone
from django.shortcuts import get_object_or_404
from django.contrib.contenttypes.models import ContentType
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import viewsets, status
from rest_framework.generics import CreateAPIView
from rest_framework.decorators import action
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import MultiPartParser, JSONParser, FormParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.filters import OrderingFilter

from .models import (
    Story,
    Card,
    Block,
    Comment,
    Like,
    UserStoryView,
    UserCardView,
    RecallCard,
    RecallBlock,
    RecallComment,
    Notification,
)
from .permissions import (
    StoryPermissions,
    CardPermissions,
    IsStaffOrSuperUser,
    BlockPermissions,
    CommentPermissions,
    RecallLikePermissions,
    NotificationPermissions,
)
from .serializers import (
    StorySerializer,
    StoryDetailSerializer,
    StoryFullCreateSerializer,
    CardSerializer,
    CommentSerializer,
    LikeSerializer,
    BlockSerializer,
    BlockDetailSerializer,
    UserStoryViewSerializer,
    RecallCardSerializer,
    RecallCardDetailSerializer,
    RecallBlockSerializer,
    RecallBlockDetailSerializer,
    RecallCommentSerializer,
    NotificationSerializer,
)
from .tasks import send_like_email, send_new_stories_email, send_ask_for_help_email
from .filters import UserOwnedFilterBackend
from apps.base.models import Topic
from apps.spaces.models import Space
from apps.users.utils import award_activity_points


def clean_data(data):
    return {field: value for field, value in data.items() if value != ""}


def safe_json_loads(value, default=None):
    """
    Intenta cargar un JSON válido desde un valor dado.
    Si falla, devuelve un valor predeterminado.
    """
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


BLOCK_FILE_FIELDS = ("image", "image_2", "audio")


class StoryFullValidationError(Exception):
    """Aborts a create/update-story-full transaction, carrying the error payload and HTTP status."""

    def __init__(self, errors, status_code=status.HTTP_400_BAD_REQUEST):
        super().__init__(errors)
        self.errors = errors
        self.status_code = status_code


def delete_stored_files(file_names):
    for name in file_names:
        try:
            default_storage.delete(name)
        except Exception:
            pass


def block_file_names(blocks):
    """Returns the stored file names (image, image_2, audio) of the given blocks queryset."""
    names = []
    for row in blocks.values_list(*BLOCK_FILE_FIELDS):
        names.extend(name for name in row if name)
    return names


class StoriesPagination(PageNumberPagination):
    page_size = 15
    page_size_query_param = "page_size"
    max_page_size = 50


class BlocksPagination(PageNumberPagination):
    page_size = 200


class NotificationsPagination(PageNumberPagination):
    page_size = 10


class StoriesViewSet(viewsets.ModelViewSet):
    parser_classes = (MultiPartParser, FormParser, JSONParser)
    permission_classes = [StoryPermissions]
    filterset_fields = {
        "title": ("icontains",),
        "topic": ("exact", "in"),
        "topic__tag": ("exact", "in"),
        "language": ("exact", "in"),
        "difficulty_level": ("exact", "in", "gte", "lte"),
        "created_time": ("gte", "lte"),
        "updated_time": ("gte", "lte"),
        "user": ("exact",),
        "user__username": ("icontains",),
        "is_active": ("exact",),
        "spaces": ("exact",),
        "views_count": ("exact",),
    }
    ordering_fields = ["created_time", "views_count"]
    ordering = ["created_time"]
    pagination_class = StoriesPagination
    filter_backends = [UserOwnedFilterBackend, DjangoFilterBackend, OrderingFilter]

    def get_serializer_class(self):
        """
        Return the class to use for the serializer.
        """
        if self.action in ["retrieve", "list", "find_by_slug", "liked_stories"]:
            return StoryDetailSerializer
        return StorySerializer

    def get_queryset(self):
        """
        Retrieves a queryset of Story objects based on user permissions.
        It returns only the active Story objects.

        Returns:
        - QuerySet: A queryset of Story objects.
        """
        user = self.request.user
        queryset = Story.objects.filter(is_active=True).select_related(
            "topic", "topic__tag", "user", "user__profile_color"
        ).prefetch_related("spaces")

        space_id = self.request.query_params.get("spaces")
        if space_id:
            if Space.user_is_member(user, space_id):
                return queryset.filter(spaces__id=space_id).distinct()

        if user.is_authenticated:
            visibility = Q(is_private=False) | Q(user=user)
            if self.action in ("retrieve", "find_by_slug"):
                visibility |= Q(spaces__owner=user) | Q(spaces__admins=user) | Q(spaces__members=user)
            queryset = queryset.filter(visibility).distinct()
        else:
            queryset = queryset.filter(is_private=False, free_access=True)

        return queryset

    def get_permissions(self):
        """
        Get the list of permissions that the current action should be checked against.
        """
        if self.action == "approve_story":
            permission_classes = [IsStaffOrSuperUser()]
        elif self.action in ["find_by_slug", "list"]:
            return [AllowAny()]
        else:
            permission_classes = [permission() for permission in self.permission_classes]
        return permission_classes

    def retrieve(self, request, *args, **kwargs):
        """
        Retrieve a specific Story instance.

        Args:
        - request (Request): The HTTP request object.

        Returns:
        - Response: Serialized story data.
        """
        instance = self.get_object()
        Story.objects.filter(pk=instance.pk).update(views_count=F("views_count") + 1)
        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    def create(self, request, *args, **kwargs):
        """
        After saving the story, the method checks if the user is a superuser. If so,
        the story's `is_active` attribute is set to True.

        Args:
        - request (Request): The HTTP request object containing story data.
        - *args: Variable length argument list.
        - **kwargs: Arbitrary keyword arguments.

        Returns:
        - Response: Serialized story data with a status of HTTP 201 CREATED.
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        story = serializer.save()
        if request.user.is_superuser:
            story.is_active = True
        story.save()
        award_activity_points(request.user, "create_story")
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    @action(detail=False, methods=["get"], url_path="find-by-slug/(?P<slug>[^/.]+)", url_name="find-by-slug")
    def find_by_slug(self, request, slug=None):
        """
        Retrieve a topic by its slug, independent of its ID.
        """
        story = get_object_or_404(self.get_queryset(), slug=slug)
        if not story.free_access and not request.user.is_authenticated:
            return Response(
                {"detail": "Authentication credentials were not provided or are invalid."},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        serializer = self.get_serializer(story)
        story.views_count += 1
        story.save()
        return Response(serializer.data)

    @action(methods=["post"], detail=True)
    def approve_story(self, request, pk=None):
        """
        Approves a story by setting `is_active` to True.

        Args:
        - request (Request): The HTTP request object.
        - pk (int, optional): The primary key of the story.

        Returns:
        - Response: Message indicating approval with HTTP 202 ACCEPTED status.
        """
        story = self.get_object()
        story.is_active = True
        story.save()
        return Response({"message": "Story approved"}, status=status.HTTP_202_ACCEPTED)

    @action(detail=False, methods=["get"])
    def liked_stories(self, request):
        user = request.user
        if not user.is_authenticated:
            return Response({"error": "Authentication required"}, status=status.HTTP_401_UNAUTHORIZED)

        story_content_type = ContentType.objects.get_for_model(Story)
        liked_stories_ids = Like.objects.filter(user=user, content_type=story_content_type, liked=True).values_list(
            "object_id", flat=True
        )
        liked_stories = Story.objects.filter(id__in=liked_stories_ids, is_active=True)
        liked_stories_queryset = self.filter_queryset(liked_stories)
        page = self.paginate_queryset(liked_stories_queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(liked_stories_queryset, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=False, methods=["get"])
    def liked_topics_stories(self, request):
        topic_content_type = ContentType.objects.get_for_model(Topic)
        likes_subquery = Like.objects.filter(
            user_id=request.user.id,
            liked=True,
            content_type=topic_content_type,
            object_id=OuterRef("topic_id"),
            is_active=True,
        ).values("created_time")[:1]

        order = request.query_params.get("order", "desc")
        search_query = request.query_params.get("search", None)

        order_criteria = "-created_time" if order == "desc" else "created_time"
        stories_queryset = Story.objects.filter(
            topic_id__in=Like.objects.filter(
                user=request.user, liked=True, content_type=topic_content_type, is_active=True
            ).values_list("object_id", flat=True),
            created_time__gt=Subquery(likes_subquery),
            is_active=True,
        )
        if search_query:
            stories_queryset = stories_queryset.filter(title__icontains=search_query)
        stories_queryset = stories_queryset.order_by(order_criteria)
        page = self.paginate_queryset(stories_queryset)
        if page is not None:
            serializer = StoryDetailSerializer(page, many=True, context={"request": request})
            return self.get_paginated_response(serializer.data)

        serializer = StoryDetailSerializer(stories_queryset, many=True, context={"request": request})
        return Response(serializer.data)

    @action(detail=True, methods=["get"], url_path="get-story-full")
    def get_story_full(self, request, pk=None):
        try:
            story = Story.objects.get(id=pk, user=request.user)
        except Story.DoesNotExist:
            return Response({"error": "Story not found."}, status=status.HTTP_404_NOT_FOUND)

        cards = Card.objects.filter(story=story).order_by("id")
        story_data = {
            "title": story.title,
            "subtitle": story.subtitle,
            "slug": story.slug,
            "is_private": story.is_private,
            "free_access": story.free_access,
            "difficulty_level": story.difficulty_level,
            "life_moments": story.life_moment,
            "story_identities": story.identity_type,
            "language": story.language,
            "cards": [],
            "image": request.build_absolute_uri(story.image.url) if story.image else None,
            "spaces": list(story.spaces.values_list("id", flat=True)),
        }
        for card in cards:
            blocks = Block.objects.filter(card=card).order_by("order", "id")
            blocks_data = [
                {
                    "id": block.id,
                    "content": block.content,
                    "content_2": block.content_2,
                    "blockType": block.block_class,
                    "quoted_by": block.quoted_by,
                    "title": block.title,
                    "block_color": block.block_color_id,
                    "block_color_string": block.block_color.color if block.block_color else None,
                    "content_class": block.content_class,
                    "image": request.build_absolute_uri(block.image.url) if block.image else None,
                    "image_2": request.build_absolute_uri(block.image_2.url) if block.image_2 else None,
                    "audio": request.build_absolute_uri(block.audio.url) if block.audio else None,
                    "options": block.options,
                }
                for block in blocks
            ]

            story_data["cards"].append(
                {
                    "id": card.id,
                    "cardTitle": card.title,
                    "selectedSoftSkill": card.soft_skill.id if card.soft_skill else None,
                    "selectedMentor": card.mentor.id if card.mentor else None,
                    "blocks": blocks_data,
                }
            )
        return Response(story_data, status=status.HTTP_200_OK)

    @action(detail=False, methods=["post"], url_path="create-story-full")
    def create_story_full(self, request, *args, **kwargs):
        data = request.data
        data = clean_data(data)
        spaces_str = data.get("spaces", "")
        if spaces_str:
            spaces_list = [int(x) for x in spaces_str.split(",") if x]
        else:
            spaces_list = []
        story_data = {
            "title": data.get("title"),
            "subtitle": data.get("subtitle"),
            "topic": data.get("topic"),
            "difficulty_level": data.get("difficulty_level"),
            "language": data.get("language"),
            "life_moment": data.get("life_moments"),
            "identity_type": data.get("story_identities"),
            "is_private": data.get("is_private"),
            "free_access": data.get("free_access"),
            "spaces": spaces_list,
        }
        story_serializer = StorySerializer(data=story_data)
        # The rollback reverts the database but not the files already written to disk:
        # track them here so they can be deleted if the creation fails.
        saved_files = []
        try:
            with transaction.atomic():
                if not story_serializer.is_valid():
                    raise StoryFullValidationError(story_serializer.errors)
                story = story_serializer.save(user=request.user, is_active=True)
                if "image" in request.FILES:
                    story.image = request.FILES["image"]
                    story.save()
                    saved_files.append(story.image.name)

                cards_keys = [key for key in request.data.keys() if key.startswith("cards[")]
                cards_count = len(set(key.split("[")[1].split("]")[0] for key in cards_keys))
                for card_index in range(cards_count):
                    card_data = {
                        "story": story.id,
                        "title": request.data.get(f"cards[{card_index}].cardTitle"),
                        "soft_skill": request.data.get(f"cards[{card_index}].selectedSoftSkill"),
                        "mentor": request.data.get(f"cards[{card_index}].selectedMentor"),
                    }
                    card_serializer = CardSerializer(data=card_data)
                    if not card_serializer.is_valid():
                        raise StoryFullValidationError(card_serializer.errors)
                    card = card_serializer.save()
                    self.create_blocks(request, card, card_index, saved_files)

                # Only notify users once the story is actually committed.
                topic_id = story.topic_id
                if topic_id:
                    transaction.on_commit(lambda: send_new_stories_email.delay(topic_id))
        except StoryFullValidationError as e:
            delete_stored_files(saved_files)
            return Response(e.errors, status=e.status_code)
        except Exception:
            delete_stored_files(saved_files)
            raise
        return Response(story_serializer.data, status=status.HTTP_201_CREATED)

    def create_blocks(self, request, card, card_index, saved_files):
        blocks_keys = [key for key in request.data.keys() if key.startswith(f"cards[{card_index}].blocks[")]
        blocks_count = len(set(key.split("[")[2].split("]")[0] for key in blocks_keys))
        for block_index in range(blocks_count):
            prefix = f"cards[{card_index}].blocks[{block_index}]"
            block_data = {
                "card": card.id,
                "content": request.data.get(f"{prefix}.content"),
                "content_2": request.data.get(f"{prefix}.content_2"),
                "block_class": request.data.get(f"{prefix}.blockType"),
                "quoted_by": request.data.get(f"{prefix}.quoted_by"),
                "block_color": request.data.get(f"{prefix}.block_color"),
                "content_class": request.data.get(f"{prefix}.content_class"),
                "title": request.data.get(f"{prefix}.title"),
                "order": request.data.get(f"{prefix}.order"),
                "options": safe_json_loads(request.data.get(f"{prefix}.options")),
            }
            for file_field in BLOCK_FILE_FIELDS:
                if f"{prefix}.{file_field}" in request.FILES:
                    block_data[file_field] = request.FILES[f"{prefix}.{file_field}"]

            block_serializer = BlockSerializer(data=block_data)
            if not block_serializer.is_valid():
                raise StoryFullValidationError(block_serializer.errors)
            block = block_serializer.save()

            for file_field in BLOCK_FILE_FIELDS:
                stored = getattr(block, file_field)
                if stored:
                    saved_files.append(stored.name)

    @action(detail=False, methods=["post"], url_path="create-story-full-json", parser_classes=[JSONParser])
    def create_story_full_json(self, request):
        serializer = StoryFullCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        story = serializer.save(user=request.user, is_active=True)
        send_new_stories_email.delay(story.topic.id)
        return Response(StorySerializer(story).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["put"], url_path="update-story-full")
    def update_story_full(self, request, pk=None):
        try:
            story = Story.objects.get(id=pk, user=request.user)
        except Story.DoesNotExist:
            return Response({"error": "Story not found."}, status=status.HTTP_404_NOT_FOUND)

        data = request.data
        data = clean_data(data)
        spaces_str = data.get("spaces", "")
        if spaces_str:
            spaces_list = [int(x) for x in spaces_str.split(",") if x]
        else:
            spaces_list = []
        story_data = {
            "title": data.get("title"),
            "subtitle": data.get("subtitle"),
            "is_private": data.get("is_private"),
            "free_access": data.get("free_access"),
            "life_moment": data.get("life_moments"),
            "identity_type": data.get("story_identities"),
            "difficulty_level": data.get("difficulty_level"),
            "language": data.get("language"),
            "spaces": spaces_list,
        }
        # saved_files: files written by this request, deleted if the update fails.
        # replaced_files: files no longer referenced (replaced, cleared or deleted), deleted only after commit.
        saved_files = []
        replaced_files = []
        try:
            with transaction.atomic():
                new_image = request.FILES.get("image")
                if new_image:
                    if story.image:
                        replaced_files.append(story.image.name)
                    story_data["image"] = new_image
                elif story.image and not request.data.get("image"):
                    replaced_files.append(story.image.name)
                    story.image = None

                story_serializer = StorySerializer(story, data=story_data, partial=True)
                if not story_serializer.is_valid():
                    raise StoryFullValidationError(story_serializer.errors)
                story.edited_time = timezone.now()
                story = story_serializer.save()
                if new_image:
                    saved_files.append(story.image.name)

                cards_keys = [key for key in request.data.keys() if key.startswith("cards[")]
                cards_count = len(set(key.split("[")[1].split("]")[0] for key in cards_keys))
                existing_card_ids = []

                for card_index in range(cards_count):
                    card_id = request.data.get(f"cards[{card_index}].id")
                    card_data = {
                        "story": story.id,
                        "title": request.data.get(f"cards[{card_index}].cardTitle"),
                        "soft_skill": request.data.get(f"cards[{card_index}].selectedSoftSkill"),
                        "mentor": request.data.get(f"cards[{card_index}].selectedMentor"),
                    }
                    if card_id:
                        try:
                            card = Card.objects.get(id=card_id, story=story)
                        except Card.DoesNotExist:
                            raise StoryFullValidationError(
                                {"error": f"Card with ID {card_id} not found."}, status.HTTP_404_NOT_FOUND
                            )
                        card_serializer = CardSerializer(card, data=card_data, partial=True)
                    else:
                        card_serializer = CardSerializer(data=card_data)

                    if not card_serializer.is_valid():
                        raise StoryFullValidationError(card_serializer.errors)
                    card = card_serializer.save()
                    existing_card_ids.append(card.id)
                    self.handle_blocks(request, card, card_index, saved_files, replaced_files)

                removed_cards = Card.objects.filter(story=story).exclude(id__in=existing_card_ids)
                replaced_files.extend(block_file_names(Block.objects.filter(card__in=removed_cards)))
                removed_cards.delete()

                # A new upload may reuse the exact name of a stale reference whose file was already gone.
                files_to_delete = [name for name in replaced_files if name not in saved_files]
                transaction.on_commit(lambda: delete_stored_files(files_to_delete))
        except StoryFullValidationError as e:
            delete_stored_files(saved_files)
            return Response(e.errors, status=e.status_code)
        except Exception:
            delete_stored_files(saved_files)
            raise
        return Response(story_serializer.data, status=status.HTTP_200_OK)

    def handle_blocks(self, request, card, card_index, saved_files, replaced_files):
        blocks_keys = [key for key in request.data.keys() if key.startswith(f"cards[{card_index}].blocks[")]
        blocks_count = len(set(key.split("[")[2].split("]")[0] for key in blocks_keys))
        existing_block_ids = []
        for block_index in range(blocks_count):
            prefix = f"cards[{card_index}].blocks[{block_index}]"
            block_id = request.data.get(f"{prefix}.id")
            block_data = {
                "card": card.id,
                "content": request.data.get(f"{prefix}.content"),
                "content_2": request.data.get(f"{prefix}.content_2"),
                "block_class": request.data.get(f"{prefix}.blockType"),
                "quoted_by": request.data.get(f"{prefix}.quoted_by"),
                "block_color": request.data.get(f"{prefix}.block_color"),
                "content_class": request.data.get(f"{prefix}.content_class"),
                "title": request.data.get(f"{prefix}.title"),
                "order": request.data.get(f"{prefix}.order"),
                "options": safe_json_loads(request.data.get(f"{prefix}.options")),
            }

            block = None
            if block_id:
                try:
                    block = Block.objects.get(id=block_id, card=card)
                except Block.DoesNotExist:
                    raise StoryFullValidationError(
                        {"error": f"Block with ID {block_id} not found."}, status.HTTP_404_NOT_FOUND
                    )

            uploaded_fields = []
            for file_field in BLOCK_FILE_FIELDS:
                uploaded = request.FILES.get(f"{prefix}.{file_field}")
                current = getattr(block, file_field) if block else None
                if uploaded:
                    # New file: replaces the current one, if any.
                    block_data[file_field] = uploaded
                    uploaded_fields.append(file_field)
                    if current:
                        replaced_files.append(current.name)
                elif block and current and not request.data.get(f"{prefix}.{file_field}"):
                    # Neither a file nor the current URL was sent: the file was removed.
                    replaced_files.append(current.name)
                    setattr(block, file_field, None)

            if block:
                block_serializer = BlockSerializer(block, data=block_data, partial=True)
            else:
                block_serializer = BlockSerializer(data=block_data, context={"request": request})

            if not block_serializer.is_valid():
                raise StoryFullValidationError(block_serializer.errors)
            block = block_serializer.save()
            existing_block_ids.append(block.id)
            for file_field in uploaded_fields:
                saved_files.append(getattr(block, file_field).name)

        removed_blocks = Block.objects.filter(card=card).exclude(id__in=existing_block_ids)
        replaced_files.extend(block_file_names(removed_blocks))
        removed_blocks.delete()


class CardsViewSet(viewsets.ModelViewSet):
    serializer_class = CardSerializer
    parser_classes = (MultiPartParser, JSONParser)
    permission_classes = [CardPermissions]
    filterset_fields = {
        "title": ("icontains",),
        "story": ("exact", "in"),
        "soft_skill": ("exact", "in"),
        "soft_skill__name": ("exact",),
        "mentor": ("exact", "in"),
        "created_time": ("gte", "lte"),
        "updated_time": ("gte", "lte"),
    }
    pagination_class = BlocksPagination

    def get_queryset(self):
        """
        Retrieves a queryset of Card objects based on user permissions.
        It returns only the active Card objects.

        Returns:
        - QuerySet: A queryset of Card objects.
        """
        if self.request.user.is_authenticated:
            return Card.objects.all().order_by("id")
        else:
            return Card.objects.filter(story__free_access=True).order_by("id")

    def get_permissions(self):
        if self.action == "list":
            return [AllowAny()]
        return [permission() for permission in self.permission_classes]

    @action(detail=False, methods=["post"], url_path="random-by-softskill")
    def random_by_softskill(self, request):
        soft_skill_name = request.data.get("soft_skill")
        seed = request.data.get("seed")
        if not soft_skill_name:
            return Response({"detail": "soft_skill_name parameter is required."}, status=status.HTTP_400_BAD_REQUEST)
        if not seed:
            return Response({"detail": "seed parameter is required."}, status=status.HTTP_400_BAD_REQUEST)
        filtered_cards = Card.objects.filter(soft_skill__name__icontains=soft_skill_name)
        filtered_cards_list = list(filtered_cards)
        random.seed(seed)
        random.shuffle(filtered_cards_list)

        page = self.paginate_queryset(filtered_cards_list)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(filtered_cards_list, many=True)
        return Response(serializer.data)


class BlocksViewSet(viewsets.ModelViewSet):
    serializer_class = BlockSerializer
    permission_classes = [BlockPermissions]
    pagination_class = BlocksPagination
    filterset_fields = {
        "card": ("exact", "in"),
        "card__story": ("exact", "in"),
        "block_class": ("exact", "in"),
    }
    ordering_fields = [
        "order",
    ]
    ordering = ["order", "id"]

    def get_serializer_context(self):
        return {"request": self.request}

    def get_serializer_class(self):
        """
        Return the class to use for the serializer.
        """
        if self.action in ["retrieve"]:
            return BlockDetailSerializer
        return BlockSerializer

    def get_queryset(self):
        if self.request.user.is_authenticated:
            return Block.objects.all().order_by("id")
        else:
            return Block.objects.filter(card__story__free_access=True).order_by("id")

    def get_permissions(self):
        if self.action == "list":
            return [AllowAny()]
        return [permission() for permission in self.permission_classes]

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        if request.user.is_authenticated and "card" in request.query_params:
            card_id = request.query_params.get("card")
            if card_id:
                card = get_object_or_404(Card, id=card_id)
                UserCardView.objects.get_or_create(user=request.user, card=card)
        return response


class CommentsViewSet(viewsets.ModelViewSet):
    serializer_class = CommentSerializer
    permission_classes = [CommentPermissions]
    filterset_fields = {
        "comment_text": ("icontains",),
        "story": ("exact", "in"),
        "user": ("exact",),
        "created_time": ("gte", "lte"),
        "updated_time": ("gte", "lte"),
        "is_active": ("exact",),
        "parent": ("exact", "isnull"),
    }
    ordering_fields = [
        "created_time",
    ]
    ordering = [
        "created_time",
    ]

    def perform_create(self, serializer):
        with transaction.atomic():
            comment = serializer.save(user=self.request.user)
            if comment.parent is not None:
                if comment.parent.user != self.request.user:
                    Notification.objects.create(
                        user=comment.parent.user,
                        notification_type="reply",
                        content_type=ContentType.objects.get_for_model(Comment),
                        object_id=comment.id,
                    )
                    if comment.parent.user.email_reply:
                        send_like_email.delay(
                            comment.parent.user.id, comment.parent.comment_text, True, comment.story.slug
                        )
            if comment.ask_for_help:
                send_ask_for_help_email.delay(
                    comment.user.id, comment.comment_text, comment.story.title, comment.story.slug
                )
        award_activity_points(comment.user, "comment_story")

    def get_queryset(self):
        if self.request.user.is_authenticated:
            return Comment.objects.filter(is_active=True).order_by("id")
        else:
            return Comment.objects.filter(story__free_access=True).order_by("id")

    def get_permissions(self):
        if self.action == "list":
            return [AllowAny()]
        return [permission() for permission in self.permission_classes]

    def get_serializer_context(self):
        return {"request": self.request}


class LikesViewSet(viewsets.ModelViewSet):
    serializer_class = LikeSerializer
    permission_classes = [RecallLikePermissions]
    filterset_fields = {
        "user": ("exact",),
        "created_time": ("gte", "lte"),
        "updated_time": ("gte", "lte"),
    }

    def get_queryset(self):
        return Like.objects.filter(is_active=True)

    def perform_create(self, serializer):
        with transaction.atomic():
            serializer.save(user=self.request.user)
            like_instance = serializer.instance
            if like_instance.liked and like_instance.content_type == ContentType.objects.get_for_model(Comment):
                comment = like_instance.content
                if comment.user != self.request.user:
                    Notification.objects.create(
                        user=comment.user,
                        notification_type="like",
                        content_type=ContentType.objects.get_for_model(Like),
                        object_id=like_instance.id,
                    )
                    if comment.user.email_reply:
                        send_like_email.delay(comment.user.id, comment.comment_text, False, comment.story.slug)


class UserStoryViewCreate(CreateAPIView):
    queryset = UserStoryView.objects.all()
    serializer_class = UserStoryViewSerializer

    def perform_create(self, serializer):
        story_id = self.request.data.get("story")
        story = get_object_or_404(Story, id=story_id)

        _, created = UserStoryView.objects.get_or_create(user=self.request.user, story=story)
        if created:
            award_activity_points(self.request.user, "view_story")


class RecallCardViewSet(viewsets.ModelViewSet):
    serializer_class = RecallCardSerializer
    permission_classes = [RecallLikePermissions]
    queryset = RecallCard.objects.all()
    filterset_fields = {
        "user": ("exact",),
        "card": ("exact",),
        "created_time": ("gte", "lte"),
        "updated_time": ("gte", "lte"),
    }

    def get_serializer_class(self):
        if self.action == "list_user_recall_cards":
            return RecallCardDetailSerializer
        return super().get_serializer_class()

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @action(detail=False, methods=["get"], url_path="user-recall-cards")
    def list_user_recall_cards(self, request, *args, **kwargs):
        user = request.user
        very_important_cards = RecallCard.objects.filter(user=user, importance_level="2").order_by("?")
        important_cards = RecallCard.objects.filter(user=user, importance_level="1").order_by("?")
        combined_cards = list(very_important_cards) + list(important_cards)
        serializer = self.get_serializer(combined_cards, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class RecallBlockViewSet(viewsets.ModelViewSet):
    permission_classes = [RecallLikePermissions]
    queryset = RecallBlock.objects.all()
    filterset_fields = {
        "user": ("exact",),
        "block": ("exact",),
        "created_time": ("gte", "lte"),
        "updated_time": ("gte", "lte"),
    }

    ordering_fields = ["importance_level", "created_time"]

    def get_queryset(self):
        return RecallBlock.objects.filter(user=self.request.user)

    def get_serializer_class(self):
        if self.action in ["create", "update", "partial_update"]:
            return RecallBlockSerializer
        return RecallBlockDetailSerializer

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @action(detail=False, methods=["get"], url_path="random-recalled-block-ids")
    def random_recalled_block_ids(self, request):
        user = request.user
        very_important_block_ids = list(
            RecallBlock.objects.filter(user=user, importance_level="2")
            .order_by("?")
            .values_list("block__id", flat=True)
        )
        important_block_ids = list(
            RecallBlock.objects.filter(user=user, importance_level="1")
            .order_by("?")
            .values_list("block__id", flat=True)
        )
        combined_ids = very_important_block_ids + important_block_ids
        block_content_type = ContentType.objects.get_for_model(Block).id
        response_data = {"block_ids": combined_ids, "block_content_type": block_content_type}
        return Response(response_data, status=status.HTTP_200_OK)


class RecallCommentViewSet(viewsets.ModelViewSet):
    serializer_class = RecallCommentSerializer
    permission_classes = [RecallLikePermissions]
    queryset = RecallComment.objects.all()
    filterset_fields = {
        "user": ("exact",),
        "comment": ("exact",),
        "created_time": ("gte", "lte"),
        "updated_time": ("gte", "lte"),
    }

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class NotificationViewSet(viewsets.ModelViewSet):
    serializer_class = NotificationSerializer
    permission_classes = [NotificationPermissions]
    filterset_fields = {
        "user": ("exact",),
        "notification_type": ("exact",),
        "date": ("gte", "lte"),
    }
    pagination_class = NotificationsPagination

    def get_queryset(self):
        return Notification.objects.filter(user=self.request.user).order_by("-id")
