"""
Editing an interview now needs recruitment.change_interviewschedule; until now the edit form asked for
add_interviewschedule, the permission for scheduling one. Whoever could edit keeps it: the groups and people
holding add_interviewschedule get change_interviewschedule too, so nothing changes for anyone until an admin
takes it away.
"""

from django.db import migrations


def keep_who_could_edit(apps, schema_editor):
    Permission = apps.get_model("auth", "Permission")
    Group = apps.get_model("auth", "Group")
    User = apps.get_model("horilla_auth", "HorillaUser")
    perms = {
        p.codename: p
        for p in Permission.objects.filter(
            content_type__app_label="recruitment",
            codename__in=["add_interviewschedule", "change_interviewschedule"],
        )
    }
    if len(perms) < 2:  # a new database: permissions are made after the migrations, and nobody holds them yet
        return
    add, change = perms["add_interviewschedule"], perms["change_interviewschedule"]
    for group in Group.objects.filter(permissions=add).exclude(permissions=change):
        group.permissions.add(change)
    # groups first: someone whose group now gives change needs nothing of their own
    for user in User.objects.filter(user_permissions=add).exclude(user_permissions=change).distinct():
        if not Permission.objects.filter(pk=change.pk, group__user=user).exists():
            user.user_permissions.add(change)


class Migration(migrations.Migration):

    dependencies = [
        ("recruitment", "0069_merge_duplicate_candidate_documents"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("horilla_auth", "0001_initial"),
    ]

    operations = [migrations.RunPython(keep_who_could_edit, migrations.RunPython.noop)]
