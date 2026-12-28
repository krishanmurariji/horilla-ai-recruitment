"""
helpdesk/cbv/accessibility.py

Who sees each button of the tag list: the people its view accepts.
"""


def tag_edit_accessibility(request, instance, user_perms, *args, **kwargs):
    return request.user.has_perm("base.change_tags")


def tag_delete_accessibility(request, instance, user_perms, *args, **kwargs):
    return request.user.has_perm("base.delete_tags")
