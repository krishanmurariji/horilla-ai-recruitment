"""
base/test_permission_ticks.py

The permission pages (a role's table, an employee's table and the windows that
create a role or assign permissions): one box is one permission.

The same codename exists in several apps, for example view_project in project and
in vertex. The boxes used to carry the codename only, so ticking one of the two
gave both and unticking it took both away. Covers the saving, the boxes that are
drawn ticked, and that nothing else a role or an employee holds is touched.
"""

from pathlib import Path

from bs4 import BeautifulSoup
from django.conf import settings
from django.contrib.auth.models import Group, Permission
from django.contrib.messages import get_messages
from django.template import Context, Template
from django.test import Client, RequestFactory, override_settings
from django.urls import NoReverseMatch, reverse

from base.views import _permission_tree, _permission_tree_for
from employee.cbv.accessibility import permission_accessibility
from employee.models import Employee
from horilla.isolated_testcase import IsolatedTestCase

HX = {"HTTP_HX_REQUEST": "true"}
PASSWORD = "123qwe"


def permission(key):
    app_label, codename = key.split(".")
    return Permission.objects.get(content_type__app_label=app_label, codename=codename)


def held(permissions):
    """The full names of what is in a group.permissions or a user.user_permissions"""
    return {f"{perm.content_type.app_label}.{perm.codename}" for perm in permissions.select_related("content_type")}


def make_employee(name, is_superuser=False):
    employee = Employee.objects.create(employee_first_name=name, email=f"{name}@example.com", phone="9999999999")
    user = employee.employee_user_id
    user.is_new_employee = False
    user.is_superuser = is_superuser
    user.set_password(PASSWORD)
    user.save()
    return employee


class PermissionPageCase(IsolatedTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = make_employee("ticks_admin", is_superuser=True)
        cls.employee = make_employee("ticks_dev")

    def setUp(self):
        self.client = self.client_for(self.admin)

    def client_for(self, employee):
        client = Client(raise_request_exception=False)
        self.assertTrue(client.login(username=employee.employee_user_id.username, password=PASSWORD))
        return client

    def boxes(self, url, **params):
        response = self.client.get(url, params, **HX)
        self.assertEqual(response.status_code, 200)
        page = BeautifulSoup(response.content, "html.parser")
        return page.find_all("input", {"type": "checkbox", "name": "permissions"})

    def ticked(self, url, **params):
        return sorted(box["value"] for box in self.boxes(url, **params) if box.has_attr("checked"))


class OneBoxOnePermission:
    """What holds on the group page and on the employee page alike."""

    def give(self, *keys):
        self.permissions.set([permission(key) for key in keys])

    def assertHeld(self, *keys):
        self.assertEqual(held(self.permissions), set(keys))

    def save(self, client=None, **data):
        return (client or self.client).post(reverse(self.save_url), {**self.holder, **data})

    def test_a_tick_gives_that_permission_only(self):
        for key in ("vertex.view_project", "project.view_project", "vertex.add_feedback", "pms.delete_feedback"):
            with self.subTest(key):
                self.give()
                self.assertEqual(self.save(ticked=[key]).status_code, 200)
                self.assertHeld(key)

    def test_an_untick_takes_that_permission_only(self):
        pair = {"vertex.view_project", "project.view_project"}
        for key in pair:
            with self.subTest(key):
                self.give(*pair)
                self.assertEqual(self.save(unticked=[key]).status_code, 200)
                self.assertHeld(*pair - {key})

    def test_a_row_or_select_all_saves_many_boxes_at_once(self):
        self.give("pms.view_feedback", "project.change_project", "vertex.view_feedback")
        row = [f"vertex.{action}_project" for action in ("add", "view", "change", "delete")]
        self.assertEqual(self.save(ticked=row, unticked=["vertex.view_feedback"]).status_code, 200)
        self.assertHeld("pms.view_feedback", "project.change_project", *row)

    def test_the_last_box_can_be_unticked(self):
        self.give("vertex.view_project")
        self.assertEqual(self.save(unticked=["vertex.view_project"]).status_code, 200)
        self.assertHeld()

    def test_what_the_page_does_not_show_is_kept(self):
        self.give("entra_id.run_entra_sync", "vertex.view_project")
        self.assertNotIn("entra_id.run_entra_sync", [box["value"] for box in self.boxes(*self.page)])
        self.save(ticked=["vertex.add_project"], unticked=["vertex.view_project"])
        self.assertHeld("entra_id.run_entra_sync", "vertex.add_project")

    def test_a_request_that_does_not_name_known_permissions_changes_nothing(self):
        self.give("project.view_project")
        for data in (
            {"ticked": ["view_project"]},
            {"unticked": ["view_project"]},
            {"ticked": ["vertex.view_project", "vertex.no_such_permission"]},
            {"permissions": ["view_project"]},  # a group page opened before the update
            {},
        ):
            with self.subTest(data):
                self.assertEqual(self.save(**data).status_code, 400)
                self.assertHeld("project.view_project")

    def test_the_ticked_boxes_are_the_held_permissions(self):
        self.give("vertex.view_feedback", "project.view_project")
        self.assertEqual(self.ticked(*self.page), ["project.view_project", "vertex.view_feedback"])

    def test_saving_needs_the_add_permission_permission(self):
        self.give("project.view_project")
        self.save(self.client_for(make_employee("ticks_outsider")), ticked=["vertex.view_project"])
        self.assertHeld("project.view_project")


class GroupPageTests(OneBoxOnePermission, PermissionPageCase):
    save_url = "update-group-permission"

    def setUp(self):
        super().setUp()
        self.group = Group.objects.create(name="Test role")
        self.permissions = self.group.permissions
        self.holder = {"id": self.group.pk}
        self.page = [reverse("user-group-permissions", args=[self.group.pk])]

    def test_a_rename_keeps_the_permissions(self):
        self.give("vertex.view_project", "project.view_project")
        for typed, name in ((" Renamed role ", "Renamed role"), ("abc", "Renamed role")):  # abc: too short
            with self.subTest(typed):
                self.save(name_update="true", name=typed)
                self.group.refresh_from_db()
                self.assertEqual(self.group.name, name)
                self.assertHeld("vertex.view_project", "project.view_project")

    def test_a_name_that_cannot_be_used_is_refused_with_a_message(self):
        Group.objects.create(name="Taken role")
        self.give("vertex.view_project")
        for typed, reason in (("Taken role", "already exists"), ("x" * 151, "at most 150")):
            with self.subTest(reason):
                response = self.save(name_update="true", name=typed)
                self.assertEqual(response.status_code, 400)  # the page puts the old name back
                self.assertIn(reason, " ".join(str(m) for m in get_messages(response.wsgi_request)))
                self.group.refresh_from_db()
                self.assertEqual(self.group.name, "Test role")
                self.assertHeld("vertex.view_project")

    def test_a_deleted_group_is_reported(self):
        self.group.delete()
        response = self.client.post(reverse(self.save_url), {**self.holder, "ticked": ["vertex.view_project"]})
        self.assertEqual(response.status_code, 404)


class EmployeePageTests(OneBoxOnePermission, PermissionPageCase):
    save_url = "update-user-permission"

    def setUp(self):
        super().setUp()
        self.permissions = self.employee.employee_user_id.user_permissions
        self.holder = {"employee": self.employee.pk}
        self.page = [reverse("permission-search")]

    def test_a_page_opened_before_the_update_changes_nothing(self):
        self.give("project.view_project")
        data = {"employee": self.employee.pk, "permissions": [{"codename": "view_project", "checked": False}]}
        response = self.client.post(reverse(self.save_url), data, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertHeld("project.view_project")

    def test_the_profile_tab_and_the_allocation_page_tick_the_held_ones_too(self):
        self.give("vertex.view_project")
        profile_tab = f"/employeeprofileview-Groups & Permissions/{self.employee.pk}/"
        self.assertEqual(self.ticked(profile_tab), ["vertex.view_project"])
        # The tab must not replace the table's own "select all" with one for another layout
        self.assertEqual(self.client.get(profile_tab, **HX).content.count(b"function selectAllPermissions"), 1)
        self.assertEqual(
            self.ticked(reverse("allocation-user-groups"), instance_id=self.employee.pk), ["vertex.view_project"]
        )


class AccessTests(PermissionPageCase):
    """Views that named a permission that does not exist let only superusers in."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.holder = make_employee("ticks_holder")

    def client_with(self, *keys):
        self.holder.employee_user_id.user_permissions.set([permission(key) for key in keys])
        return self.client_for(self.holder)

    def test_the_employee_list_loads_for_view_permission_only(self):
        self.employee.employee_user_id.user_permissions.set([permission("vertex.view_project")])
        url = reverse("permission-search")
        for keys, shown in ((["auth.view_permission"], True), (["auth.view_group"], False)):
            with self.subTest(keys):
                page = self.client_with(*keys).get(url, **HX).content.decode()
                self.assertEqual(f'data-user-id="{self.employee.pk}"' in page, shown)

    def test_the_profile_tab_shows_for_view_permission_or_view_group(self):
        for keys, shown in ((["auth.view_permission"], True), (["auth.view_group"], True), ([], False)):
            with self.subTest(keys):
                user = self.employee.employee_user_id
                user.user_permissions.set([permission(key) for key in keys])
                request = RequestFactory().get("/")
                request.user = type(user).objects.get(pk=user.pk)
                self.assertEqual(permission_accessibility(request), shown)

    def test_removing_someone_from_roles_needs_the_group_permission(self):
        user, role = self.employee.employee_user_id, Group.objects.create(name="Test role")
        cases = (
            ("auth.change_group", reverse("group-remove-user", args=[user.pk, role.pk])),
            ("auth.delete_group", reverse("employee-user-group-assign-delete", args=[user.pk])),
        )
        for key, url in cases:
            for keys, left in ((["auth.view_group"], 1), ([key], 0)):
                with self.subTest(url=url, keys=keys):
                    user.groups.set([role])
                    self.client_with(*keys).post(url)
                    self.assertEqual(user.groups.count(), left)

    def test_the_address_that_removed_a_fixed_permission_is_gone(self):
        with self.assertRaises(NoReverseMatch):
            reverse("group-permission-remove", args=[1, 1])


class WindowTests(PermissionPageCase):
    """The windows that create a role and assign permissions to employees."""

    def test_create_role_gives_the_ticked_ones_only(self):
        data = {"name": "New role", "permissions": ["vertex.view_project", "pms.view_feedback"]}
        self.client.post(reverse("user-group-create"), data, **HX)
        self.assertEqual(held(Group.objects.get(name="New role").permissions), set(data["permissions"]))

    def test_assign_adds_the_ticked_ones_only(self):
        permissions = self.employee.employee_user_id.user_permissions
        permissions.set([permission("pms.view_feedback")])
        data = {"employee": [self.employee.pk], "permissions": ["vertex.view_project"]}
        self.client.post(reverse("permission-table"), data, **HX)
        self.assertEqual(held(permissions), {"pms.view_feedback", "vertex.view_project"})

    def test_every_box_is_one_existing_permission_and_none_comes_twice(self):
        existing = held(Permission.objects)
        for url in ("user-group-create", "permission-table"):
            with self.subTest(url):
                values = [box["value"] for box in self.boxes(reverse(url))]
                self.assertIn("vertex.view_project", values)
                self.assertIn("project.view_project", values)
                self.assertEqual(len(values), len(set(values)))
                self.assertLessEqual(set(values), existing)


@override_settings(APPS=["entra_id"])
class FewerPermissionsTests(PermissionPageCase):
    """
    Models with fewer than the four usual permissions (Meta.default_permissions).
    entra_id has one with view and change, one with view and one with none.
    """

    BOXES = ["entra_id.change_entraconfig", "entra_id.view_entraconfig", "entra_id.view_entrasyncrun"]

    def setUp(self):
        super().setUp()
        _permission_tree_for.cache_clear()  # built once and kept: it must follow APPS here
        self.addCleanup(_permission_tree_for.cache_clear)
        self.group = Group.objects.create(name="Test role")

    def test_only_existing_permissions_have_a_box(self):
        self.employee.employee_user_id.user_permissions.set([permission("entra_id.view_entrasyncrun")])
        for url, params in (
            (reverse("user-group-permissions", args=[self.group.pk]), {}),
            (reverse("permission-search"), {"profile_tab": "true", "employee_id": self.employee.pk}),
            (reverse("allocation-user-groups"), {"instance_id": self.employee.pk}),
            (reverse("user-group-create"), {}),
            (reverse("permission-table"), {}),
        ):
            with self.subTest(url):
                self.assertEqual(sorted(box["value"] for box in self.boxes(url, **params)), self.BOXES)
                page = BeautifulSoup(self.client.get(url, params, **HX).content, "html.parser")
                self.assertEqual(len(page.select(".row-permission")), 2)  # no row for the model without any

    def test_the_table_the_theme_replaces_draws_the_same_boxes(self):
        source = Path(settings.BASE_DIR, "base/templates/base/auth/permission_table.html").read_text(encoding="utf-8")
        context = Context({"permissions": _permission_tree(), "no_permission_models": settings.NO_PERMISSION_MODALS})
        page = BeautifulSoup(Template(source).render(context), "html.parser")
        self.assertEqual(sorted(box["value"] for box in page.find_all("input", {"name": "permissions"})), self.BOXES)

    def test_select_all_saves_the_boxes_that_exist(self):
        url = reverse("user-group-permissions", args=[self.group.pk])
        data = {"id": self.group.pk, "ticked": [box["value"] for box in self.boxes(url)]}
        self.assertEqual(self.client.post(reverse("update-group-permission"), data).status_code, 200)
        self.assertEqual(held(self.group.permissions), set(self.BOXES))
