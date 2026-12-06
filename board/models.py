"""Модели SprintBoard: проекты, участники, задачи, комментарии и история."""
from django.conf import settings
from django.db import models
from django.utils import timezone


class Project(models.Model):
    name = models.CharField(max_length=100)
    description = models.TextField(max_length=2000, blank=True, default="")
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="owned_projects",
    )
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self):
        return self.name


class Membership(models.Model):
    OWNER = "owner"
    MEMBER = "member"
    ROLES = ((OWNER, "Владелец"), (MEMBER, "Участник"))

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(max_length=10, choices=ROLES, default=MEMBER)

    class Meta:
        ordering = ("user_id",)
        constraints = [
            # Один пользователь состоит в проекте не больше одного раза.
            models.UniqueConstraint(
                fields=("project", "user"), name="unique_project_member",
            ),
        ]

    def __str__(self):
        return f"{self.user_id} в {self.project_id} ({self.role})"


class Task(models.Model):
    STATUSES = ("todo", "in_progress", "review", "done")
    PRIORITIES = ("low", "medium", "high")
    # Разрешённые переходы статусов: откуда -> куда можно.
    TRANSITIONS = {
        "todo": {"in_progress"},
        "in_progress": {"todo", "review"},
        "review": {"in_progress", "done"},
        "done": {"todo"},
    }

    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="tasks",
    )
    title = models.CharField(max_length=200)
    description = models.TextField(max_length=10000, blank=True, default="")
    reporter = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="reported_tasks",
    )
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="assigned_tasks",
    )
    priority = models.CharField(
        max_length=10, choices=[(p, p) for p in PRIORITIES], default="medium",
    )
    status = models.CharField(
        max_length=15, choices=[(s, s) for s in STATUSES], default="todo",
    )
    due_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    # updated_at меняю сам только при реальном изменении задачи.
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self):
        return self.title


class Comment(models.Model):
    task = models.ForeignKey(
        Task, on_delete=models.CASCADE, related_name="comments",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="task_comments",
    )
    text = models.TextField(max_length=2000)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("created_at", "id")

    def __str__(self):
        return self.text[:30]


class TaskEvent(models.Model):
    CREATED = "task_created"
    UPDATED = "task_updated"
    STATUS_CHANGED = "status_changed"
    COMMENT_ADDED = "comment_added"
    KINDS = (
        (CREATED, CREATED), (UPDATED, UPDATED),
        (STATUS_CHANGED, STATUS_CHANGED), (COMMENT_ADDED, COMMENT_ADDED),
    )

    task = models.ForeignKey(
        Task, on_delete=models.CASCADE, related_name="events",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="task_events",
    )
    kind = models.CharField(max_length=20, choices=KINDS)
    data = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("created_at", "id")

    def __str__(self):
        return f"{self.kind} для задачи {self.task_id}"
