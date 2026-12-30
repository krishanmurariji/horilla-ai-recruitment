"""
vertex/roles.py

Example Vertex roles for Ariel HR: each one is an ordinary Django Group holding standard
permissions, shown and edited in the Groups and Permissions grid. The role matrix tests and
the ``vertex_demo_users`` command both build users from this one definition, so the rules that
are tested are exactly the ones you can set up by hand.

Admin (superuser) needs none of this and passes every check.
"""

# permission codenames of the vertex app, grouped by what they allow
PROJECTS_VIEW = ["view_project", "view_vertexdashboard"]
PROJECTS_MANAGE = ["add_project", "change_project", "add_projectmember", "delete_projectmember",
                   "add_projectdocument", "delete_projectdocument", "add_projectcall"]
PROJECTS_ALL = ["view_allprojects", "change_allprojects"]

ROLES = {
    # HR (use case study, permission matrix): sees every project but does not edit them or their team; requests
    # reviews but does not schedule them; manages hiring requests (status, comments) but does not raise them
    "Vertex - HR Manager": [
        *PROJECTS_VIEW, "view_allprojects",
        "view_statusupdate", "view_allstatusupdates",
        "view_statusformtemplate", "add_statusformtemplate", "change_statusformtemplate", "delete_statusformtemplate",
        "view_resourcerequest", "change_resourcerequest",
        "view_allresourcerequests", "view_resourcevisibility",
        "view_reviewrequest", "add_reviewrequest", "view_allreviewrequests",
        "view_meetingminute", "add_meetingminute", "change_meetingminute", "delete_meetingminute",
        "view_feedback", "add_feedback", "change_feedback", "view_allfeedback", "change_feedbackapproval",
        "view_selffeedback", "add_selffeedback", "view_allselffeedback", "change_feedbacksetting",
        "view_feedbackformtemplate", "add_feedbackformtemplate", "change_feedbackformtemplate",
        "delete_feedbackformtemplate",
        "view_performancereport", "add_performancereport", "view_allperformancereports",
        "change_performancepublication",
        "view_pip", "add_pip", "change_pip",
        "view_myperformance",
        "view_appraisalcycle", "add_appraisalcycle", "change_appraisalcycle",
        "view_appraisalformtemplate", "add_appraisalformtemplate", "change_appraisalformtemplate",
        "delete_appraisalformtemplate",
        "view_appraisal", "change_appraisal", "view_allappraisals", "change_appraisalrelease",
        "view_goal", "add_goal", "change_goal", "delete_goal", "view_allgoals",
        "view_promotion", "add_promotion", "view_allpromotions", "change_promotionvalidation",
        "view_trainingrecommendation", "add_trainingrecommendation", "change_trainingrecommendation",
        "delete_trainingrecommendation", "view_alltraining",
        "view_schedulednotice", "add_schedulednotice", "change_schedulednotice",
        "view_expense", "view_allexpenses", "view_expensesetting",
        "view_bill", "view_allbills",
        "view_talentanalytics", "view_payrollexport", "view_managementreport",
    ],
    # creates projects (the use case study, UC-01: Super Admin / PM) and becomes their project manager
    "Vertex - Project Manager": [
        *PROJECTS_VIEW, "add_project", "change_project", "add_projectmember", "delete_projectmember",
        "add_projectdocument", "delete_projectdocument", "add_projectcall",
        "view_statusupdate", "add_statusupdate",
        "view_resourcerequest", "add_resourcerequest", "view_resourcevisibility",
        "view_reviewrequest", "add_reviewrequest", "change_reviewrequest", "add_projectreview",
        "view_meetingminute", "add_meetingminute", "change_meetingminute", "delete_meetingminute",
        "view_feedback", "add_feedback", "change_feedback",
        "view_myperformance", "view_selffeedback", "add_selffeedback",
        "view_appraisal", "change_appraisal",
        "view_goal", "add_goal", "change_goal", "delete_goal",
        "view_promotion", "add_promotion",
        "view_trainingrecommendation", "add_trainingrecommendation", "change_trainingrecommendation",
        "delete_trainingrecommendation",
        "view_managementreport",
    ],
    "Vertex - Technical Lead": [
        *PROJECTS_VIEW, "add_projectdocument",
        "view_statusupdate", "add_statusupdate",
        "view_reviewrequest", "add_codereview", "add_projectreview",
        "view_feedback", "add_feedback", "change_feedback",
        "view_myperformance", "view_selffeedback", "add_selffeedback",
        "view_appraisal", "view_goal", "view_trainingrecommendation",
    ],
    "Vertex - Developer": [
        *PROJECTS_VIEW, "add_projectdocument",
        "view_statusupdate", "add_statusupdate",
        "view_reviewrequest",
        "view_myperformance", "view_selffeedback", "add_selffeedback",
        "view_appraisal", "view_goal", "add_selfgoal", "change_selfgoal", "delete_selfgoal",
        "view_trainingrecommendation",
    ],
    "Vertex - Business Person": [
        *PROJECTS_VIEW, "view_statusupdate",
    ],
    "Vertex - Leadership (read only)": [
        *PROJECTS_VIEW, "view_allprojects", "view_statusupdate", "view_resourcevisibility",
        "view_resourcerequest", "view_allresourcerequests",
        "view_allreviewrequests", "view_reviewrequest",
        "view_appraisalcycle", "view_appraisal", "view_allappraisals", "view_goal", "view_allgoals",
        "view_promotion", "view_allpromotions", "view_trainingrecommendation", "view_alltraining",
        "view_expense", "view_allexpenses", "view_bill", "view_allbills",
        "view_talentanalytics", "view_managementreport",
    ],
    # CEO / management (use case study): also requests reviews, gives feedback and sees hiring requests
    "Vertex - Leadership Approver": [
        *PROJECTS_VIEW, "view_allprojects", "view_statusupdate", "view_resourcevisibility",
        "view_resourcerequest", "view_allresourcerequests",
        "view_reviewrequest", "add_reviewrequest", "view_feedback", "add_feedback", "change_feedback",
        "view_appraisal", "view_allappraisals", "view_goal", "view_allgoals",
        "view_promotion", "view_allpromotions", "change_promotionapproval",
        "view_trainingrecommendation", "view_alltraining",
        "view_expense", "view_allexpenses", "view_bill", "view_allbills",
        "view_talentanalytics", "view_payrollexport", "view_managementreport",
    ],
    # finance: approves and sees every expense, can read the expense settings, and looks after every bill
    # (enters, edits, discards drafts, marks paid, cancels, sets the due-date alerts and sends them now). Each bill
    # action is a permission of its own (vertex/models.py, under Bill): these lists are only starting sets.
    "Vertex - Accountant": [
        *PROJECTS_VIEW, "view_expense", "view_allexpenses", "change_expenseapproval", "view_expensesetting",
        "view_bill", "add_bill", "change_bill", "delete_bill", "view_allbills",
        "change_billpayment", "change_billcancellation", "change_billalertsetting", "change_billalertsend",
    ],
    # front desk: raises payment requests, uploads the invoice and marks its own expenses paid; enters the
    # bills that arrive, sees the ones it entered, corrects them and discards its drafts. Paying and
    # cancelling bills is left to finance (change_billpayment, change_billcancellation: give them to anyone)
    "Vertex - Front Desk": [
        *PROJECTS_VIEW, "view_expense", "add_expense", "change_expense", "view_bill", "add_bill", "change_bill",
        "delete_bill",
    ],
}

# (username, first name, last name, group or None, role on the demo project or None)
DEMO_USERS = [
    ("vx.hr", "Hema", "Rao", "Vertex - HR Manager", None),
    ("vx.pm", "Priya", "Mehta", "Vertex - Project Manager", "project_manager"),
    ("vx.lead", "Tarun", "Lal", "Vertex - Technical Lead", "technical_lead"),
    ("vx.dev", "Dev", "Kumar", "Vertex - Developer", "developer"),
    ("vx.dev2", "Divya", "Nair", "Vertex - Developer", "developer"),
    ("vx.biz", "Bhavna", "Shah", "Vertex - Business Person", "business_person"),
    ("vx.boss", "Lakshmi", "Iyer", "Vertex - Leadership (read only)", None),
    ("vx.ceo", "Chitra", "Rao", "Vertex - Leadership Approver", None),
    ("vx.acct", "Anita", "Desai", "Vertex - Accountant", None),
    ("vx.desk", "Farhan", "Khan", "Vertex - Front Desk", None),
    ("vx.none", "Nina", "Nobody", None, "member"),
]
# (employee, their reporting manager): appraisals and goals follow this
REPORTING = [("vx.dev", "vx.pm"), ("vx.dev2", "vx.pm"), ("vx.pm", "vx.hr"), ("vx.lead", "vx.pm"), ("vx.biz", "vx.hr")]
DEMO_PROJECT_CODE = "VXDEMO"
DEMO_PASSWORD = "Vx-Demo-4827!"  # local test accounts only; removed with `vertex_demo_users --remove`


def build_groups():
    """Create or update every role group; returns {name: Group}."""
    from django.contrib.auth.models import Group, Permission

    groups = {}
    for name, codenames in ROLES.items():
        group, _created = Group.objects.get_or_create(name=name)
        permissions = Permission.objects.filter(content_type__app_label="vertex", codename__in=codenames)
        missing = set(codenames) - set(permissions.values_list("codename", flat=True))
        if missing:
            raise ValueError(f"{name}: unknown permissions {sorted(missing)}")
        group.permissions.set(permissions)
        groups[name] = group
    return groups
