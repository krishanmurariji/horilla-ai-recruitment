from django.urls import path

from chat import views

urlpatterns = [
    path("unread/", views.unread, name="chat-unread"),
    path("list/", views.conversation_list, name="chat-list"),
    path("people/", views.people, name="chat-people"),
    path("start/", views.start, name="chat-start"),
    path("reporting-manager/", views.open_reporting_manager, name="chat-reporting-manager"),
    path("group/new/", views.create_group, name="chat-group-new"),
    path("c/<int:conversation_id>/", views.thread, name="chat-thread"),
    path("c/<int:conversation_id>/messages/", views.thread_messages, name="chat-messages"),
    path("c/<int:conversation_id>/send/", views.send, name="chat-send"),
    path("c/<int:conversation_id>/info/", views.group_info, name="chat-group-info"),
    path("c/<int:conversation_id>/members/add/", views.add_members, name="chat-members-add"),
    path(
        "c/<int:conversation_id>/members/<int:participant_id>/<str:action>/",
        views.member_action,
        name="chat-member-action",
    ),
    path("c/<int:conversation_id>/rename/", views.rename, name="chat-rename"),
    path("c/<int:conversation_id>/leave/", views.leave, name="chat-leave"),
    path("m/<int:message_id>/delete/", views.delete_message, name="chat-delete"),
    path("m/<int:message_id>/file/", views.attachment, name="chat-attachment"),
    path("settings/", views.settings_page, name="chat-settings"),
]
