"""
The onboarding form's upload step used to add a second CandidateDocument next to the empty
placeholder a document request creates, so HR and the portal kept showing the request as missing.
Drop those empty placeholders wherever a filled row exists for the same candidate and request.
"""

from django.db import migrations
from django.db.models import Q


def drop_shadowed_placeholders(apps, schema_editor):
    CandidateDocument = apps.get_model("recruitment", "CandidateDocument")
    empty = Q(document="") | Q(document__isnull=True)
    filled_pairs = set(
        CandidateDocument.objects.filter(document_request_id__isnull=False)
        .exclude(empty)
        .values_list("candidate_id_id", "document_request_id_id")
    )
    shadowed = [
        doc.pk
        for doc in CandidateDocument.objects.filter(empty, document_request_id__isnull=False).only(
            "pk", "candidate_id_id", "document_request_id_id"
        )
        if (doc.candidate_id_id, doc.document_request_id_id) in filled_pairs
    ]
    CandidateDocument.objects.filter(pk__in=shadowed).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("recruitment", "0068_aisettings_vision_ollama_model_and_more"),
    ]

    operations = [migrations.RunPython(drop_shadowed_placeholders, migrations.RunPython.noop)]
