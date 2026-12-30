"""
vertex/filters.py
"""

import django_filters
from django import forms
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from horilla.filters import HorillaFilterSet
from vertex.models import (
    Appraisal,
    AppraisalCycle,
    Bill,
    BillStatus,
    Expense,
    Feedback,
    Goal,
    MeetingMinute,
    PerformanceReport,
    Pip,
    Project,
    Promotion,
    ResourceRequest,
    ReviewRequest,
    SelfFeedback,
    StatusUpdate,
    TrainingRecommendation,
)


class VertexProjectFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = Project
        fields = ["status", "health", "priority"]

    start_from = django_filters.DateFilter(
        field_name="start_date",
        lookup_expr="gte",
        widget=forms.DateInput(attrs={"type": "date"}),
        label=_("Start From"),
    )
    end_till = django_filters.DateFilter(
        field_name="expected_end_date",
        lookup_expr="lte",
        widget=forms.DateInput(attrs={"type": "date"}),
        label=_("End Till"),
    )

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(name__icontains=value)
            | Q(code__icontains=value)
            | Q(client_name__icontains=value)
            | Q(business_owner__icontains=value)
        )


class StatusUpdateFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = StatusUpdate
        fields = ["project", "status"]

    date_from = django_filters.DateFilter(
        field_name="update_date",
        lookup_expr="gte",
        widget=forms.DateInput(attrs={"type": "date"}),
        label=_("From"),
    )
    date_to = django_filters.DateFilter(
        field_name="update_date",
        lookup_expr="lte",
        widget=forms.DateInput(attrs={"type": "date"}),
        label=_("To"),
    )

    def filter_search(self, queryset, name, value):
        from vertex import access

        # a business person searches what they can read: a match must not give away the hidden detail
        user = getattr(self.request, "user", None)
        hidden = Q(pk__in=[])
        if user is not None:
            hidden = Q(project__in=access.client_summary_projects(user)) & ~Q(employee=access.employee_of(user))
        return queryset.filter(
            (~hidden & (Q(work_completed__icontains=value) | Q(blockers__icontains=value)))
            | Q(client_shareable_summary__icontains=value)
            | Q(employee__employee_first_name__icontains=value)
            | Q(employee__employee_last_name__icontains=value)
            | Q(project__name__icontains=value)
            | Q(project__code__icontains=value)
        )


class ResourceRequestFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = ResourceRequest
        fields = ["project", "status", "priority"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(role_title__icontains=value)
            | Q(skills__icontains=value)
            | Q(project__name__icontains=value)
            | Q(project__code__icontains=value)
        )


class ReviewRequestFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = ReviewRequest
        fields = ["project", "status", "review_type"]

    due_from = django_filters.DateFilter(
        field_name="due_date",
        lookup_expr="gte",
        widget=forms.DateInput(attrs={"type": "date"}),
        label=_("Due From"),
    )
    due_till = django_filters.DateFilter(
        field_name="due_date",
        lookup_expr="lte",
        widget=forms.DateInput(attrs={"type": "date"}),
        label=_("Due Till"),
    )

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(subject__employee_first_name__icontains=value)
            | Q(subject__employee_last_name__icontains=value)
            | Q(assigned_to__employee_first_name__icontains=value)
            | Q(assigned_to__employee_last_name__icontains=value)
            | Q(project__name__icontains=value)
            | Q(project__code__icontains=value)
            | Q(notes__icontains=value)
        )


class MeetingMinuteFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = MeetingMinute
        fields = ["status"]

    date_from = django_filters.DateFilter(
        field_name="meeting_date",
        lookup_expr="date__gte",
        widget=forms.DateInput(attrs={"type": "date"}),
        label=_("From"),
    )
    date_to = django_filters.DateFilter(
        field_name="meeting_date",
        lookup_expr="date__lte",
        widget=forms.DateInput(attrs={"type": "date"}),
        label=_("To"),
    )

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(title__icontains=value)
            | Q(location__icontains=value)
            | Q(attendees__icontains=value)
        )


class FeedbackFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = Feedback
        fields = ["status", "project", "period"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(subject__employee_first_name__icontains=value)
            | Q(subject__employee_last_name__icontains=value)
            | Q(author__employee_first_name__icontains=value)
            | Q(author__employee_last_name__icontains=value)
            | Q(period__icontains=value)
            | Q(constructive_summary__icontains=value)
        )


class SelfFeedbackFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = SelfFeedback
        fields = ["period", "status"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(employee__employee_first_name__icontains=value)
            | Q(employee__employee_last_name__icontains=value)
            | Q(period__icontains=value)
            | Q(summary__icontains=value)
        )


class PerformanceReportFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = PerformanceReport
        fields = ["period_type", "rating", "is_published"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(subject__employee_first_name__icontains=value)
            | Q(subject__employee_last_name__icontains=value)
            | Q(period__icontains=value)
        )


class PipFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = Pip
        fields = ["status", "outcome", "is_auto"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(subject__employee_first_name__icontains=value)
            | Q(subject__employee_last_name__icontains=value)
            | Q(reason__icontains=value)
        )


class CycleFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = AppraisalCycle
        fields = ["status"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(name__icontains=value)


class AppraisalFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = Appraisal
        fields = ["cycle", "stage"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(employee__employee_first_name__icontains=value)
            | Q(employee__employee_last_name__icontains=value)
            | Q(manager__employee_first_name__icontains=value)
            | Q(manager__employee_last_name__icontains=value)
            | Q(cycle__name__icontains=value)
        )


class GoalFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")
    # a goal can have several categories, so one of them is enough to match
    category = django_filters.CharFilter(lookup_expr="icontains", label=_("Category"))

    class Meta:
        model = Goal
        fields = ["status", "cycle", "category"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(title__icontains=value)
            | Q(category__icontains=value)
            | Q(employee__employee_first_name__icontains=value)
            | Q(employee__employee_last_name__icontains=value)
        )


class PromotionFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = Promotion
        fields = ["stage", "proposed_position"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(employee__employee_first_name__icontains=value)
            | Q(employee__employee_last_name__icontains=value)
            | Q(proposed_position__job_position__icontains=value)
            | Q(current_designation__icontains=value)
        )


class TrainingFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")

    class Meta:
        model = TrainingRecommendation
        fields = ["status", "source"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(employee__employee_first_name__icontains=value)
            | Q(employee__employee_last_name__icontains=value)
            | Q(skill_gap__icontains=value)
            | Q(recommended_training__icontains=value)
        )


class ExpenseFilter(HorillaFilterSet):
    search = django_filters.CharFilter(method="filter_search")
    date_from = django_filters.DateFilter(field_name="expense_date", lookup_expr="gte", widget=forms.DateInput(attrs={"type": "date"}), label=_("From"))
    date_to = django_filters.DateFilter(field_name="expense_date", lookup_expr="lte", widget=forms.DateInput(attrs={"type": "date"}), label=_("To"))

    class Meta:
        model = Expense
        fields = ["status", "category", "payment_method", "approval_required"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(title__icontains=value)
            | Q(vendor__icontains=value)
            | Q(invoice_number__icontains=value)
            | Q(raised_by__employee_first_name__icontains=value)
            | Q(raised_by__employee_last_name__icontains=value)
        )


class BillFilter(HorillaFilterSet):
    """Bills & Invoices: "Overdue" is a status to filter on although it is worked out from the due date."""

    search = django_filters.CharFilter(method="filter_search")
    status = django_filters.ChoiceFilter(
        choices=[*BillStatus.choices, ("overdue", _("Overdue"))], method="filter_status", label=_("Status")
    )
    due_from = django_filters.DateFilter(field_name="due_date", lookup_expr="gte", widget=forms.DateInput(attrs={"type": "date"}), label=_("Due from"))
    due_to = django_filters.DateFilter(field_name="due_date", lookup_expr="lte", widget=forms.DateInput(attrs={"type": "date"}), label=_("Due to"))

    class Meta:
        model = Bill
        fields = ["category", "payment_mode"]

    def filter_search(self, queryset, name, value):
        return queryset.filter(
            Q(vendor_name__icontains=value)
            | Q(bill_number__icontains=value)
            | Q(vendor_gstin__icontains=value)
            | Q(description__icontains=value)
        )

    def filter_status(self, queryset, name, value):
        from django.utils import timezone

        today = timezone.localdate()
        if value == "overdue":
            return queryset.filter(status=BillStatus.UNPAID, due_date__lt=today)
        return queryset.filter(status=value)
