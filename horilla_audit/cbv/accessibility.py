"""
horilla_audit/cbv/accessibility.py

Who sees each button of the history tag list: the people its view accepts.
"""


def tag_edit_accessibility(request, instance, user_perms, *args, **kwargs):
    return request.user.has_perm("horilla_audit.change_audittag")


def tag_delete_accessibility(request, instance, user_perms, *args, **kwargs):
    return request.user.has_perm("horilla_audit.delete_audittag")
