"""Правила доступа, проверка полей и преобразование моделей в JSON."""
import re
from datetime import date, datetime, timezone as dt_timezone

from django.db.models import Q

from board.models import Membership, Task
from core.http import APIError, positive_id, text

DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


# --- Доступ ---------------------------------------------------------------

def project_for(user, project_id):
    """Возвращаю проект и роль пользователя или одинаковый 404 для чужих."""
    membership = (
        Membership.objects.select_related("project")
        .filter(project_id=project_id, user=user)
        .first()
    )
    if membership is None:
        raise APIError("not_found", 404)
    return membership.project, membership.role


def task_for(user, task_id, *, lock=False):
    """Беру задачу только из проектов, где пользователь сейчас участник."""
    tasks = Task.objects.select_related("project").filter(
        pk=task_id, project__memberships__user=user,
    )
    if lock:
        tasks = tasks.select_for_update()
    task = tasks.first()
    if task is None:
        raise APIError("not_found", 404)
    return task


def require_owner(project, user):
    if project.owner_id != user.pk:
        raise APIError("forbidden", 403)


def require_active(project):
    if project.archived:
        raise APIError("project_archived", 409)


def is_member(project, user_id):
    return Membership.objects.filter(project=project, user_id=user_id).exists()


# --- Проверка значений ----------------------------------------------------

def choice(value, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise APIError("invalid_value")
    return value


def due_date(value):
    """Принимаю только существующую дату строго в виде YYYY-MM-DD или null."""
    if value is None:
        return None
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        raise APIError("invalid_value")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise APIError("invalid_value")


def boolean(value):
    if not isinstance(value, bool):
        raise APIError("invalid_value")
    return value


def task_fields(data):
    """Проверяю все переданные поля задачи и возвращаю очищенные значения."""
    cleaned = {}
    if "title" in data:
        cleaned["title"] = text(data["title"], 200)
    if "description" in data:
        cleaned["description"] = text(data["description"], 10000, blank=True)
    if "priority" in data:
        cleaned["priority"] = choice(data["priority"], Task.PRIORITIES)
    if "assignee_id" in data:
        value = data["assignee_id"]
        cleaned["assignee_id"] = None if value is None else positive_id(value)
    if "due_date" in data:
        cleaned["due_date"] = due_date(data["due_date"])
    return cleaned


def check_assignee(project, assignee_id):
    # Тип уже проверен; здесь смотрю, что исполнитель состоит в проекте.
    if assignee_id is not None and not is_member(project, assignee_id):
        raise APIError("invalid_assignee")


# --- Фильтры списка задач -------------------------------------------------

TASK_FILTERS = ("status", "priority", "assignee_id", "q", "overdue")


def today_utc():
    return datetime.now(dt_timezone.utc).date()


def overdue_q():
    return Q(due_date__lt=today_utc()) & ~Q(status="done")


def filter_tasks(params, tasks):
    """Применяю фильтры списка задач; любая ошибка — invalid_query."""
    if "status" in params:
        if params["status"] not in Task.STATUSES:
            raise APIError("invalid_query")
        tasks = tasks.filter(status=params["status"])
    if "priority" in params:
        if params["priority"] not in Task.PRIORITIES:
            raise APIError("invalid_query")
        tasks = tasks.filter(priority=params["priority"])
    if "assignee_id" in params:
        raw = params["assignee_id"]
        if (not raw.isascii() or not raw.isdecimal() or len(raw) > 9
                or int(raw) < 1):
            raise APIError("invalid_query")
        tasks = tasks.filter(assignee_id=int(raw))
    if "q" in params:
        search = params["q"].strip()
        if not search or len(search) > 200:
            raise APIError("invalid_query")
        tasks = tasks.filter(
            Q(title__icontains=search) | Q(description__icontains=search)
        )
    if "overdue" in params:
        if params["overdue"] == "true":
            tasks = tasks.filter(overdue_q())
        elif params["overdue"] == "false":
            # Без срока, срок сегодня или позже, либо задача уже done.
            tasks = tasks.filter(
                Q(due_date__isnull=True) | Q(due_date__gte=today_utc())
                | Q(status="done")
            )
        else:
            raise APIError("invalid_query")
    return tasks


# --- JSON -----------------------------------------------------------------

def stamp(value):
    return value.astimezone(dt_timezone.utc).isoformat()


def project_json(project):
    return {
        "id": project.pk,
        "name": project.name,
        "description": project.description,
        "owner_id": project.owner_id,
        "archived": project.archived,
        "created_at": stamp(project.created_at),
    }


def member_json(membership):
    return {
        "id": membership.user_id,
        "username": membership.user.username,
        "role": membership.role,
    }


def task_json(task):
    return {
        "id": task.pk,
        "project_id": task.project_id,
        "title": task.title,
        "description": task.description,
        "reporter_id": task.reporter_id,
        "assignee_id": task.assignee_id,
        "priority": task.priority,
        "status": task.status,
        "due_date": task.due_date.isoformat() if task.due_date else None,
        "created_at": stamp(task.created_at),
        "updated_at": stamp(task.updated_at),
    }


def comment_json(comment):
    return {
        "id": comment.pk,
        "task_id": comment.task_id,
        "author_id": comment.author_id,
        "text": comment.text,
        "created_at": stamp(comment.created_at),
    }


def event_json(event):
    return {
        "id": event.pk,
        "task_id": event.task_id,
        "actor_id": event.actor_id,
        "kind": event.kind,
        "data": event.data,
        "created_at": stamp(event.created_at),
    }


def history_value(field, value):
    # В истории даты храню строками, ID — числами, пустое значение — null.
    if field == "due_date" and value is not None:
        return value.isoformat()
    return value

