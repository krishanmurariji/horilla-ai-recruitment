"""STEP 4 - views (controller actions)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from office_locations.forms import OfficeLocationForm
from office_locations.models import OfficeLocation


@login_required
@permission_required("office_locations.view_officelocation")
def location_list(request):
    return render(
        request,
        "office_locations/list.html",
        {"locations": OfficeLocation.objects.all()},
    )


@login_required
@permission_required("office_locations.add_officelocation")
def location_create(request):
    form = OfficeLocationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Office location created.")
        return redirect("ol-list")
    return render(request, "office_locations/form.html", {"form": form, "instance": None})


@login_required
@permission_required("office_locations.change_officelocation")
def location_edit(request, pk):
    instance = get_object_or_404(OfficeLocation, pk=pk)
    form = OfficeLocationForm(request.POST or None, instance=instance)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Office location updated.")
        return redirect("ol-list")
    return render(request, "office_locations/form.html", {"form": form, "instance": instance})


@login_required
@permission_required("office_locations.delete_officelocation")
@require_POST
def location_delete(request, pk):
    get_object_or_404(OfficeLocation, pk=pk).delete()
    messages.success(request, "Office location deleted.")
    return redirect("ol-list")
