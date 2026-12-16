"""
context_processor.py

This module is used to register context processor`
"""

from horilla_audit.forms import HistoryForm


def history_form(request):
    """
    This method will return the history additional field form
    """
    form = HistoryForm()
    return {"history_form": form}
