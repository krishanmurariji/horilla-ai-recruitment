"""
vertex/views_appraisals.py

The appraisal detail page and the POST actions of the appraisal module: activate / close a cycle and
delete a goal. Lists and modal forms are in vertex/cbv_appraisals.py.
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _

from horilla.decorators import login_required, permission_required
from horilla.methods import handle_no_permission
from horilla.post_only import post_only
from vertex import access, appraisal_forms, appraisals
from vertex.models import AppraisalCycle, AppraisalFormVariant, AppraisalStage


@login_required
@permission_required("vertex.view_appraisal")
def appraisal_detail(request, pk):
    appraisal = access.visible_appraisals(request.user).filter(pk=pk).first()
    if appraisal is None:
        raise Http404
    released = appraisal.stage == AppraisalStage.RELEASED
    stage_index = [s.value for s in AppraisalStage].index(appraisal.stage)
    return render(
        request,
        "vertex/appraisal_detail.html",
        {
            "appraisal": appraisal,
            "stage_index": stage_index,
            "released": released,
            "show_manager": access.can_see_manager_part(request.user, appraisal),
            "self_areas": appraisal_forms.stored_rows(appraisal, AppraisalFormVariant.SELF),
            "manager_areas": appraisal_forms.stored_rows(appraisal, AppraisalFormVariant.MANAGER),
            "self_score": appraisal_forms.stage_score(appraisal, AppraisalFormVariant.SELF),
            "manager_score": appraisal_forms.stage_score(appraisal, AppraisalFormVariant.MANAGER),
            "can_self": access.can_self_assess(request.user, appraisal),
            "can_evaluate": access.can_evaluate(request.user, appraisal),
            "can_release": access.can_release(request.user, appraisal),
            "goals": access.visible_goals(request.user).filter(
                employee=appraisal.employee, cycle=appraisal.cycle
            ),
        },
    )


@login_required
@permission_required("vertex.change_appraisalcycle")
@post_only
def cycle_activate(request, pk):
    cycle = AppraisalCycle.objects.filter(pk=pk).first()
    if cycle is None:
        raise Http404
    try:
        created = appraisals.activate_cycle(cycle, access.employee_of(request.user))
    except ValueError as error:
        messages.error(request, str(error))
        return redirect("vertex-cycles")
    messages.success(
        request,
        _("Cycle opened. %(count)s appraisals were created.") % {"count": len(created)},
    )
    return redirect("vertex-cycles")


@login_required
@permission_required("vertex.change_appraisalcycle")
@post_only
def cycle_close(request, pk):
    cycle = AppraisalCycle.objects.filter(pk=pk).first()
    if cycle is None:
        raise Http404
    try:
        appraisals.close_cycle(cycle)
    except ValueError as error:
        messages.error(request, str(error))
        return redirect("vertex-cycles")
    messages.success(request, _("Cycle closed."))
    return redirect("vertex-cycles")


@login_required
@post_only
def goal_delete(request, pk):
    goal = access.visible_goals(request.user).filter(pk=pk).first()
    if goal is None:
        raise Http404
    if not access.can_delete_goal(request.user, goal):
        return handle_no_permission(request)
    page = "vertex-my-goals" if access.set_by_self(request.user, goal) else "vertex-goals"
    goal.delete()
    messages.success(request, _("Goal deleted."))
    return redirect(page)


# ---------------------------------------------------------------------------
# HR's "Appraisal Forms" page: one self and one manager form per role, plus the self / manager split
# ---------------------------------------------------------------------------

MAX_AREAS = 40
MAX_AREA_NAME = 200


def _designations():
    from base.models import JobPosition

    return list(JobPosition.objects.values_list("job_position", flat=True))


def _clean(text):
    """Text from a form with the NUL character removed: the database refuses it."""
    return (text or "").replace(chr(0), "")


def _areas_from_post(post):
    """(areas, errors) from the editor rows; a row with no name is ignored."""
    areas, errors, seen = [], [], set()
    for i in range(MAX_AREAS + 1):
        name = _clean(post.get(f"name_{i}")).strip()
        if not name:
            continue
        if len(name) > MAX_AREA_NAME:
            errors.append(_("An area name can be at most %(n)s characters.") % {"n": MAX_AREA_NAME})
        if name.lower() in seen:
            errors.append(_("'%(name)s' appears twice.") % {"name": name})
        seen.add(name.lower())
        kind = post.get(f"type_{i}")
        if kind not in (appraisal_forms.RATING, appraisal_forms.TEXT):
            kind = appraisal_forms.RATING
        try:
            weight = int(post.get(f"weight_{i}") or 0)
        except ValueError:
            weight = -1
        if kind == appraisal_forms.RATING and not 0 <= weight <= 100:
            errors.append(_("The weight of '%(name)s' must be between 0 and 100.") % {"name": name})
            weight = 0
        if kind == appraisal_forms.TEXT:
            weight = 0
        areas.append(appraisal_forms.Area(name, kind, weight, kind == appraisal_forms.RATING and bool(post.get(f"na_{i}"))))
    if len(areas) > MAX_AREAS:
        errors.append(_("A form can have at most %(n)s areas.") % {"n": MAX_AREAS})
    if not any(a.type == appraisal_forms.RATING for a in areas):
        errors.append(_("Add at least one rated area."))
    return areas, errors


@login_required
@permission_required("vertex.view_appraisalformtemplate")
def appraisal_forms_page(request):
    from django.db import transaction

    from vertex.models import AppraisalFormArea, AppraisalFormTemplate

    can_edit = request.user.has_perm("vertex.change_appraisalformtemplate")
    roles = appraisal_forms.roles_with_forms(_designations())
    role = _clean(request.POST.get("role") or request.GET.get("role") or (roles[0] if roles else "")).strip()
    variant = _clean(request.POST.get("variant") or request.GET.get("variant")) or AppraisalFormVariant.SELF
    if variant not in (AppraisalFormVariant.SELF, AppraisalFormVariant.MANAGER):
        variant = AppraisalFormVariant.SELF
    errors = []
    posted = None
    if request.method == "POST":
        if not can_edit:
            return handle_no_permission(request)
        action = request.POST.get("action")
        if action == "split":
            try:
                value = int(request.POST.get("self_weight", ""))
            except ValueError:
                value = -1
            if 0 <= value <= 100:
                appraisal_forms.set_self_weight(value)
                messages.success(request, _("Saved: the employee's score counts %(self)s%%, the manager's %(mgr)s%%.") % {"self": value, "mgr": 100 - value})
                return redirect(f"{request.path}?{urlencode({'role': role, 'variant': variant})}")
            errors.append(_("The employee's share must be between 0 and 100."))
        elif action == "reset" and role:
            AppraisalFormTemplate.objects.filter(role__iexact=role, variant=variant).delete()
            messages.success(request, _("'%(role)s' now uses the built-in %(variant)s form.") % {"role": role, "variant": variant})
            return redirect(f"{request.path}?{urlencode({'role': role, 'variant': variant})}")
        elif action == "save":
            if not role or len(role) > 150:
                errors.append(_("Choose a role."))
            areas, area_errors = _areas_from_post(request.POST)
            errors += area_errors
            weighted = bool(request.POST.get("weighted"))
            rated = [a for a in areas if a.type == appraisal_forms.RATING]
            if weighted and sum(a.weight for a in rated) != 100 and not area_errors:
                errors.append(_("The weights add up to %(total)s%%; they must add up to 100%%.") % {"total": sum(a.weight for a in rated)})
            posted = {"weighted": weighted, "areas": areas}
            if not errors:
                with transaction.atomic():
                    template, _created = AppraisalFormTemplate.objects.get_or_create(
                        role=role, variant=variant, defaults={"weighted": weighted}
                    )
                    template.weighted, template.is_active = weighted, True
                    template.save()
                    template.areas.all().delete()
                    for position, area in enumerate(areas):
                        AppraisalFormArea.objects.create(
                            template=template, name=area.name, area_type=area.type, weight=area.weight,
                            allow_na=area.allow_na, position=position,
                        )
                messages.success(request, _("Saved the %(variant)s form for %(role)s.") % {"role": role, "variant": variant})
                return redirect(f"{request.path}?{urlencode({'role': role, 'variant': variant})}")
    current = posted or appraisal_forms.resolve_form(role, variant)
    share = appraisal_forms.self_weight()
    return render(
        request,
        "vertex/appraisal_forms.html",
        {
            "roles": roles, "role": role, "variant": variant, "can_edit": can_edit, "errors": errors,
            "weighted": current["weighted"], "areas": list(current["areas"]),
            "saved": appraisal_forms.saved_template(role, variant) is not None,
            "self_share": share, "manager_share": 100 - share,
            "max_areas": MAX_AREAS,
            "saved_roles": set(AppraisalFormTemplate.objects.values_list("role", flat=True)),
        },
    )
