"""HTTP-обработчики SprintBoard.

Порядок проверок везде один: метод и сессия (декоратор endpoint),
участие в проекте, право на операцию, архив, входные данные.
"""
from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import JsonResponse
from django.utils import timezone

from board import services
from board.models import Comment, Membership, Project, Task, TaskEvent
from core.http import APIError, body, endpoint, no_content, page, query, text

TASK_EDITABLE = {"title", "description", "priority", "assignee_id", "due_date"}


# --- Проекты --------------------------------------------------------------

@endpoint("GET", "POST")
def projects(request):
    if request.method == "GET":
        query(request)
        visible = Project.objects.filter(
            memberships__user=request.user,
        ).order_by("-created_at", "-id")
        return page(request, visible, services.project_json)

    data = body(request, {"name", "description"}, {"name"})
    name = text(data["name"], 100)
    description = text(data.get("description", ""), 2000, blank=True)
    # Проект и членство владельца создаю вместе, чтобы не было проекта без владельца.
    with transaction.atomic():
        project = Project.objects.create(
            name=name, description=description, owner=request.user,
        )
        Membership.objects.create(
            project=project, user=request.user, role=Membership.OWNER,
        )
    return JsonResponse(services.project_json(project), status=201)


@endpoint("GET", "PATCH")
def project_detail(request, project_id):
    project, _ = services.project_for(request.user, project_id)
    if request.method == "GET":
        return JsonResponse(services.project_json(project))

    services.require_owner(project, request.user)
    # Архив тут не проверяю: владелец может править и разархивировать проект.
    data = body(request, {"name", "description", "archived"})
    if not data:
        raise APIError("invalid_fields")
    if "name" in data:
        project.name = text(data["name"], 100)
    if "description" in data:
        project.description = text(data["description"], 2000, blank=True)
    if "archived" in data:
        project.archived = services.boolean(data["archived"])
    project.save()
    return JsonResponse(services.project_json(project))


# --- Участники ------------------------------------------------------------

@endpoint("GET", "POST")
def members(request, project_id):
    project, _ = services.project_for(request.user, project_id)
    if request.method == "GET":
        query(request)
        listed = project.memberships.select_related("user").order_by("user_id")
        return page(request, listed, services.member_json)

    services.require_owner(project, request.user)
    services.require_active(project)
    data = body(request, {"username"}, {"username"})
    username = data["username"]
    if not isinstance(username, str):
        raise APIError("invalid_value")
    user = User.objects.filter(username=username).first()
    if user is None:
        raise APIError("user_not_found", 404)
    try:
        with transaction.atomic():
            membership = Membership.objects.create(
                project=project, user=user, role=Membership.MEMBER,
            )
    except IntegrityError:
        raise APIError("membership_exists", 409)
    return JsonResponse(services.member_json(membership), status=201)


@endpoint("DELETE")
def member_detail(request, project_id, user_id):
    project, _ = services.project_for(request.user, project_id)
    services.require_owner(project, request.user)
    services.require_active(project)
    membership = project.memberships.filter(user_id=user_id).first()
    if membership is None:
        raise APIError("not_found", 404)
    if membership.role == Membership.OWNER:
        raise APIError("owner_required", 409)
    # Учитываю и завершённые задачи: сначала надо снять назначение.
    if project.tasks.filter(assignee_id=user_id).exists():
        raise APIError("member_in_use", 409)
    membership.delete()
    return no_content()


# --- Задачи ---------------------------------------------------------------

@endpoint("GET", "POST")
def tasks(request, project_id):
    project, _ = services.project_for(request.user, project_id)
    if request.method == "GET":
        query(request, services.TASK_FILTERS)
        found = services.filter_tasks(request.GET, project.tasks.all())
        return page(
            request, found.order_by("-created_at", "-id"), services.task_json,
        )

    services.require_active(project)
    data = body(request, TASK_EDITABLE, {"title"})
    fields = services.task_fields(data)
    services.check_assignee(project, fields.get("assignee_id"))
    with transaction.atomic():
        task = Task.objects.create(
            project=project, reporter=request.user, **fields,
        )
        TaskEvent.objects.create(
            task=task, actor=request.user, kind=TaskEvent.CREATED, data={},
        )
    return JsonResponse(services.task_json(task), status=201)


@endpoint("GET")
def summary(request, project_id):
    project, _ = services.project_for(request.user, project_id)
    # У сводки нет параметров вообще, даже page и page_size.
    if request.GET:
        raise APIError("invalid_query")
    counts = project.tasks.aggregate(
        total=Count("id"),
        overdue=Count("id", filter=services.overdue_q()),
        **{status: Count("id", filter=Q(status=status))
           for status in Task.STATUSES},
    )
    return JsonResponse({
        "total": counts["total"],
        "by_status": {status: counts[status] for status in Task.STATUSES},
        "overdue": counts["overdue"],
    })


@endpoint("GET", "PATCH", "DELETE")
def task_detail(request, task_id):
    if request.method == "GET":
        task = services.task_for(request.user, task_id)
        return JsonResponse(services.task_json(task))
    if request.method == "DELETE":
        return delete_task(request, task_id)
    return update_task(request, task_id)


def delete_task(request, task_id):
    task = services.task_for(request.user, task_id)
    # Удалять может владелец проекта или автор задачи; исполнитель — нет.
    if request.user.pk not in (task.project.owner_id, task.reporter_id):
        raise APIError("forbidden", 403)
    services.require_active(task.project)
    task.delete()
    return no_content()


def update_task(request, task_id):
    with transaction.atomic():
        task = services.task_for(request.user, task_id, lock=True)
        services.require_active(task.project)
        data = body(request, TASK_EDITABLE)
        if not data:
            raise APIError("invalid_fields")
        fields = services.task_fields(data)
        if "assignee_id" in fields:
            services.check_assignee(task.project, fields["assignee_id"])

        # Собираю только реально изменённые поля.
        changes = {}
        for field, new in fields.items():
            old = getattr(task, field)
            if old != new:
                changes[field] = {
                    "old": services.history_value(field, old),
                    "new": services.history_value(field, new),
                }
                setattr(task, field, new)
        if not changes:
            return JsonResponse(services.task_json(task))

        task.updated_at = timezone.now()
        task.save()
        TaskEvent.objects.create(
            task=task, actor=request.user, kind=TaskEvent.UPDATED,
            data={"changes": changes},
        )
    return JsonResponse(services.task_json(task))


@endpoint("POST")
def transition(request, task_id):
    with transaction.atomic():
        task = services.task_for(request.user, task_id, lock=True)
        services.require_active(task.project)
        data = body(request, {"status"}, {"status"})
        target = services.choice(data["status"], Task.STATUSES)
        if target not in Task.TRANSITIONS[task.status]:
            raise APIError("invalid_transition", 409)
        previous = task.status
        task.status = target
        task.updated_at = timezone.now()
        task.save()
        TaskEvent.objects.create(
            task=task, actor=request.user, kind=TaskEvent.STATUS_CHANGED,
            data={"from": previous, "to": target},
        )
    return JsonResponse(services.task_json(task))


# --- Комментарии и история ------------------------------------------------

@endpoint("GET", "POST")
def comments(request, task_id):
    task = services.task_for(request.user, task_id)
    if request.method == "GET":
        query(request)
        return page(
            request, task.comments.order_by("created_at", "id"),
            services.comment_json,
        )

    services.require_active(task.project)
    data = body(request, {"text"}, {"text"})
    comment_text = text(data["text"], 2000)
    with transaction.atomic():
        comment = Comment.objects.create(
            task=task, author=request.user, text=comment_text,
        )
        TaskEvent.objects.create(
            task=task, actor=request.user, kind=TaskEvent.COMMENT_ADDED,
            data={"comment_id": comment.pk},
        )
    return JsonResponse(services.comment_json(comment), status=201)


@endpoint("GET")
def history(request, task_id):
    task = services.task_for(request.user, task_id)
    query(request)
    return page(
        request, task.events.order_by("created_at", "id"),
        services.event_json,
    )
