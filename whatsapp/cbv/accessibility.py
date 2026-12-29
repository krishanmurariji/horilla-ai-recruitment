"""
whatsapp/cbv/accessibility.py

Who sees each button of the credential list: the people its view accepts.
"""


def edit_accessibility(request, instance, user_perms, *args, **kwargs):
    return request.user.has_perm("whatsapp.change_whatsappcredientials")


def delete_accessibility(request, instance, user_perms, *args, **kwargs):
    return request.user.has_perm("whatsapp.delete_whatsappcredientials")
