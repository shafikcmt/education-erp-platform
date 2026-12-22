"""Shared examinations fixtures (Phase 9 M3-M4): a school institution on the v4 preset with the
current year, class Six with sections A and B, Maths and Science in A, Maths in B, the fixture
teacher teaching Maths in A, Ana in A, and the adopted GPA 5 scheme."""

from __future__ import annotations

import datetime as dt

import pytest
from django.core.cache import cache

from apps.academics import services as academics
from apps.core.tenancy import tenant_atomic
from apps.examinations import services
from apps.students import services as students
from apps.students.models import Guardian, Student
from apps.tenancy.models import Institution, Membership
from tests.helpers import make_user
from tests.isolation.factories import grant_role

TODAY = dt.date.today()


@pytest.fixture
def owner(org):
    person = make_user("exam-owner@example.com", mfa=True)
    grant_role(org.tenant, person.user, "tenant_owner")
    return person


@pytest.fixture
def world(org, owner):
    """North (school v4): the current year; class Six (main) with sections A and B; Maths and
    Science in A, Maths in B; the fixture teacher teaches Maths in A; Ana in A."""
    actor = owner.user
    with tenant_atomic(org.tenant):
        Institution.objects.filter(pk=org.north.pk).update(
            preset_code="school.general.v4", preset_version="4"
        )
        cache.clear()
        year = academics.create_year(
            actor=actor, institution=org.north, code="Y", name="Y",
            start_date=TODAY - dt.timedelta(days=100), end_date=TODAY + dt.timedelta(days=200),
        )  # fmt: skip
        six = academics.create_unit(
            actor=actor, institution=org.north, level_key="class", code="6", name="Six",
            campus=org.main,
        )  # fmt: skip
        a = academics.create_unit(
            actor=actor, institution=org.north, level_key="section", code="6A", name="A",
            parent=six, campus=org.main,
        )  # fmt: skip
        b = academics.create_unit(
            actor=actor, institution=org.north, level_key="section", code="6B", name="B",
            parent=six, campus=org.main,
        )  # fmt: skip
        maths = academics.create_subject(actor=actor, institution=org.north, code="M", name="Maths")
        sci = academics.create_subject(actor=actor, institution=org.north, code="S", name="Sci")
        a_maths = academics.create_offering(actor=actor, year=year, unit=a, subject=maths)
        a_sci = academics.create_offering(actor=actor, year=year, unit=a, subject=sci)
        b_maths = academics.create_offering(actor=actor, year=year, unit=b, subject=maths)
        academics.assign_teacher(
            actor=actor, offering=a_maths, membership=Membership.objects.get(user=org.teacher)
        )
        ana = students.create_student(
            actor=actor, institution=org.north, values={"name": "Ana"}, number="N-1"
        )
        students.enroll(actor=actor, student=ana, year=year, unit=a)
        [gpa5] = services.adopt_starting_schemes(actor=actor, institution=org.north)
    return {
        "year": year, "six": six, "a": a, "b": b, "maths": maths, "sci": sci,
        "a_maths": a_maths, "a_sci": a_sci, "b_maths": b_maths, "ana": ana, "gpa5": gpa5,
    }  # fmt: skip


@pytest.fixture
def two(org, owner, world):
    """Bo joins section A next to Ana."""
    with tenant_atomic(org.tenant):
        bo = students.create_student(
            actor=owner.user, institution=org.north, values={"name": "Bo"}, number="N-2"
        )
        students.enroll(actor=owner.user, student=bo, year=world["year"], unit=world["a"])
    return {**world, "bo": bo}


@pytest.fixture
def family(org, owner, two):
    """Rina (Ana's mother) with a login who receives notices; Ana herself has a login."""
    rina = make_user("rina-results@example.com").user
    grant_role(org.tenant, rina, "guardian")
    ana_login = make_user("ana-results@example.com").user
    grant_role(org.tenant, ana_login, "student")
    with tenant_atomic(org.tenant):
        link = students.link_guardian(actor=owner.user, student=two["ana"], relation="mother",
                                      values={"name": "Rina", "phone": "01711000020"})  # fmt: skip
        Guardian.objects.filter(pk=link.guardian_id).update(
            membership=Membership.objects.get(user=rina)
        )
        Student.objects.filter(pk=two["ana"].pk).update(
            membership=Membership.objects.get(user=ana_login)
        )
    return {"rina": rina, "ana": ana_login}
