"""
chat/views.py

The chat panel's endpoints. The panel (chat/static/chat/chat.js) loads HTML pieces from these and posts
actions to them. Every endpoint works out who is chatting (an employee, or a portal candidate) with
access.actor_from_request and applies the rules in chat/access.py and chat/services.py, so the same
endpoints serve the candidate portal later. Settings > Chat is at the bottom.
"""

import mimetypes
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from chat import access, services
from chat.forms import ChatSettingForm
from chat.models import ChatSetting, Conversation, Message, Participant
from horilla.decorators import permission_required

THREAD_LIMIT = 200


def chat_actor(view):
    """The view gets the person chatting as ``actor``; nobody usable logged in gets a 403."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        actor = access.actor_from_request(request)
        if actor is None:
            return JsonResponse({"error": _("Please log in to use chat.")}, status=403)
        return view(request, actor, *args, **kwargs)

    return wrapped


def _error(text, status=400):
    return JsonResponse({"error": str(text)}, status=status)


def _membership_or_404(actor, conversation_id):
    conversation = get_object_or_404(Conversation, pk=conversation_id)
    member = access.membership(actor, conversation)
    if member is None:
        raise Http404
    return conversation, member


def _ids(request, name):
    values = []
    for raw in request.POST.getlist(name):
        try:
            values.append(int(raw))
        except (TypeError, ValueError):
            continue
    return values


def _people_from_post(request):
    from employee.models import Employee
    from recruitment.models import Candidate

    employees = list(Employee.objects.entire().filter(pk__in=_ids(request, "employees")))
    candidates = list(
        Candidate.objects.entire().filter(pk__in=_ids(request, "candidates")).select_related("recruitment_id")
    )
    return employees, candidates


# --------------------------------------------------------------------------
# panel pieces
# --------------------------------------------------------------------------


@chat_actor
def unread(request, actor):
    """The top-bar dot: is anything unread? (The fallback poll; the websocket normally says so.)"""
    return JsonResponse({"unread": services.has_unread(actor)})


@chat_actor
def conversation_list(request, actor):
    from chat.onboarding import rm_suggestion

    query = request.GET.get("q", "")
    return render(
        request,
        "chat/_list.html",
        {
            "rows": services.conversation_rows(actor, query),
            "rm_suggestion": None if query else rm_suggestion(actor),
            "query": request.GET.get("q", ""),
            "can_start": access.can_start_chats(actor),
            "can_group": access.can_create_groups(actor),
            "is_candidate": actor.is_candidate,
        },
    )


def _thread_context(actor, conversation, member):
    setting = ChatSetting.current()
    messages_qs = services.visible_messages(conversation, member).order_by("-created_at", "-id")
    rows = list(messages_qs[: THREAD_LIMIT + 1])
    more = len(rows) > THREAD_LIMIT
    rows = list(reversed(rows[:THREAD_LIMIT]))
    can_moderate = access.can_moderate(actor)
    for message in rows:
        message.mine = message.sender_id == member.pk
        message.can_delete = (message.mine or can_moderate) and not message.is_system and not message.is_deleted
        message.image = services.is_image(message) if message.attachment_name else False
    other = (
        services.other_participant(conversation, member)
        if conversation.kind == Conversation.DIRECT
        else None
    )
    members = None
    if conversation.kind == Conversation.GROUP:
        members = list(
            conversation.participants.filter(left_at__isnull=True).select_related("employee", "candidate")
        )
    title = (other.display_name() if other else "") if conversation.kind == Conversation.DIRECT else conversation.title
    tag = ""
    if conversation.purpose:
        from chat.onboarding import purpose_label

        holder = conversation.participants.order_by("pk").values_list("pk", flat=True).first()
        tag = purpose_label(conversation, member, holder)
    return {
        "tag": tag,
        "conversation": conversation,
        "member": member,
        "messages": rows,
        "more": more,
        "other": other,
        "other_gone": services.participant_gone(other) if other else False,
        "members": members,
        "title": title,
        "blocked": services.send_blocked_reason(actor, conversation, member),
        "left_today": services.candidate_messages_left(actor, conversation, setting),
        "setting": setting,
        "can_manage": access.can_manage_group(actor, conversation, member),
        "is_candidate": actor.is_candidate,
    }


@chat_actor
def thread(request, actor, conversation_id):
    """A conversation: header, messages and the message box. Opening it marks it read."""
    conversation, member = _membership_or_404(actor, conversation_id)
    services.mark_read(actor, conversation)
    return render(request, "chat/_thread.html", _thread_context(actor, conversation, member))


@chat_actor
def thread_messages(request, actor, conversation_id):
    """Just the messages, to refresh an open conversation. ?read=1 when the panel is showing it."""
    conversation, member = _membership_or_404(actor, conversation_id)
    if request.GET.get("read") == "1":
        services.mark_read(actor, conversation)
    return render(request, "chat/_messages.html", _thread_context(actor, conversation, member))


@chat_actor
@require_POST
def send(request, actor, conversation_id):
    conversation, _member = _membership_or_404(actor, conversation_id)
    try:
        services.send_message(
            actor, conversation, request.POST.get("body", ""), request.FILES.get("attachment")
        )
    except services.ChatError as error:
        return _error(error)
    conversation.refresh_from_db()
    member = access.membership(actor, conversation)
    return render(request, "chat/_messages.html", _thread_context(actor, conversation, member))


@chat_actor
@require_POST
def delete_message(request, actor, message_id):
    message = get_object_or_404(Message.objects.select_related("conversation"), pk=message_id)
    if access.membership(actor, message.conversation) is None:
        raise Http404
    try:
        services.delete_message(actor, message)
    except services.ChatError as error:
        return _error(error, 403)
    return JsonResponse({"ok": True})


@chat_actor
def attachment(request, actor, message_id):
    """A message's file, only for the conversation's members (files are not served from public media)."""
    message = get_object_or_404(Message.objects.select_related("conversation"), pk=message_id)
    member = access.membership(actor, message.conversation)
    if member is None or not message.attachment or message.is_deleted:
        raise Http404
    if message.conversation.kind == Conversation.GROUP and message.created_at < member.joined_at:
        raise Http404
    content_type = mimetypes.guess_type(message.attachment_name)[0] or "application/octet-stream"
    inline = services.is_image(message) and request.GET.get("download") != "1"
    response = FileResponse(
        message.attachment.open("rb"),
        content_type=content_type,
        as_attachment=not inline,
        filename=message.attachment_name,
    )
    response["X-Content-Type-Options"] = "nosniff"
    return response


# --------------------------------------------------------------------------
# people, new chats and groups
# --------------------------------------------------------------------------


@chat_actor
def people(request, actor):
    """Search people to chat with or add to a group. ?mode=start|group|add&conversation=<id>&only=candidates"""
    mode = request.GET.get("mode", "start")
    conversation = None
    if mode == "start":
        allowed = access.can_start_chats(actor)
    elif mode == "group":
        allowed = access.can_create_groups(actor)
    else:
        conversation = get_object_or_404(Conversation, pk=request.GET.get("conversation") or 0)
        allowed = access.can_manage_group(actor, conversation)
    if not allowed:
        return _error(_("You do not have permission to do this."), 403)
    candidates_only = request.GET.get("only") == "candidates"
    employees, candidates = access.reachable_people(
        actor, request.GET.get("q", ""), candidates_only=candidates_only
    )
    if conversation is not None:
        in_group = conversation.participants.filter(left_at__isnull=True)
        employee_ids = set(in_group.exclude(employee__isnull=True).values_list("employee_id", flat=True))
        candidate_ids = set(in_group.filter(employee__isnull=True).values_list("candidate_id", flat=True))
        employees = [e for e in employees if e.pk not in employee_ids]
        candidates = [c for c in candidates if c.pk not in candidate_ids]
    return render(
        request,
        "chat/_people.html",
        {
            "employees": employees,
            "candidates": candidates,
            "mode": mode,
            "query": request.GET.get("q", ""),
            "candidates_only": candidates_only,
        },
    )


@chat_actor
@require_POST
def start(request, actor):
    employees, candidates = _people_from_post(request)
    if len(employees) + len(candidates) != 1:
        return _error(_("Pick one person."))
    try:
        conversation = services.start_direct(
            actor,
            employee=employees[0] if employees else None,
            candidate=candidates[0] if candidates else None,
        )
    except services.ChatError as error:
        return _error(error, 403)
    return JsonResponse({"conversation": conversation.pk})


@chat_actor
@require_POST
def open_reporting_manager(request, actor):
    """An employee opens the chat with their own Reporting Manager (no permission needed)."""
    from chat.onboarding import open_rm_chat

    try:
        conversation = open_rm_chat(actor)
    except services.ChatError as error:
        return _error(error, 403)
    return JsonResponse({"conversation": conversation.pk})


@chat_actor
@require_POST
def create_group(request, actor):
    employees, candidates = _people_from_post(request)
    try:
        conversation = services.create_group(actor, request.POST.get("title", ""), employees, candidates)
    except services.ChatError as error:
        return _error(error)
    return JsonResponse({"conversation": conversation.pk})


@chat_actor
@require_POST
def add_members(request, actor, conversation_id):
    conversation = get_object_or_404(Conversation, pk=conversation_id)
    employees, candidates = _people_from_post(request)
    try:
        services.add_members(actor, conversation, employees, candidates)
    except services.ChatError as error:
        return _error(error)
    return JsonResponse({"ok": True})


@chat_actor
@require_POST
def member_action(request, actor, conversation_id, participant_id, action):
    conversation = get_object_or_404(Conversation, pk=conversation_id)
    participant = get_object_or_404(Participant, pk=participant_id, conversation=conversation)
    try:
        if action == "remove":
            services.remove_member(actor, conversation, participant)
        elif action == "admin":
            services.make_admin(actor, conversation, participant)
        else:
            raise Http404
    except services.ChatError as error:
        return _error(error)
    return JsonResponse({"ok": True})


@chat_actor
@require_POST
def rename(request, actor, conversation_id):
    conversation = get_object_or_404(Conversation, pk=conversation_id)
    try:
        services.rename_group(actor, conversation, request.POST.get("title", ""))
    except services.ChatError as error:
        return _error(error)
    return JsonResponse({"ok": True})


@chat_actor
@require_POST
def leave(request, actor, conversation_id):
    conversation = get_object_or_404(Conversation, pk=conversation_id)
    try:
        services.leave_group(actor, conversation)
    except services.ChatError as error:
        return _error(error)
    return JsonResponse({"ok": True})


@chat_actor
def group_info(request, actor, conversation_id):
    conversation, member = _membership_or_404(actor, conversation_id)
    if conversation.kind != Conversation.GROUP:
        raise Http404
    return render(request, "chat/_group_info.html", _thread_context(actor, conversation, member))


# --------------------------------------------------------------------------
# Settings > Chat
# --------------------------------------------------------------------------


@login_required
@permission_required(access.PERM_VIEW_SETTINGS)
def settings_page(request):
    setting = ChatSetting.current()
    can_change = request.user.has_perm(access.PERM_CHANGE_SETTINGS)
    if request.method == "POST":
        if not can_change:
            return HttpResponseNotAllowed(["GET"])
        form = ChatSettingForm(request.POST, instance=setting)
        if form.is_valid():
            form.save()
            messages.success(request, _("Chat settings saved."))
            return redirect("chat-settings")
    else:
        form = ChatSettingForm(instance=setting)
    if not can_change:
        for field in form.fields.values():
            field.disabled = True
    return render(request, "chat/settings.html", {"form": form, "can_change": can_change})
