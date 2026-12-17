# Connects the dynamic field signals, only when the app is installed: the test
# runner imports this package too while it looks for tests, and the app's
# models can't be imported unless it is in INSTALLED_APPS.
from django.apps import apps

if apps.is_installed("dynamic_fields"):
    from dynamic_fields import signals  # noqa: F401
