from dataclasses import replace
from datetime import timedelta

from django.utils import timezone

from accounts.models import User
from common.context import OperationContext
from common.enums import ActorRole, Scope
from common.exceptions import AccessDenied, ResourceNotFound, StateConflict
from common.transactions import business_transaction
from equipment.models import EquipmentCategory
from org.models import Lab, LabMembership
from tests.mysql import BusinessMySQLTestCase

from .models import Qualification
from .services import grant_qualification, regrant_qualification


class QualificationRegrantMySQLTests(BusinessMySQLTestCase):
    def setUp(self):
        super().setUp()
        self.now = timezone.now()
        self.member = User.objects.create(username="regrant-member")
        self.leader = User.objects.create(username="regrant-leader")
        self.lab = Lab.objects.create(name="Regrant Lab", created_by=self.leader)
        self.beneficiary = LabMembership.objects.create(user=self.member, lab=self.lab)
        self.leadership = LabMembership.objects.create(
            user=self.leader, lab=self.lab, role=LabMembership.Role.LEADER,
        )
        self.category = EquipmentCategory.objects.create(lab=self.lab, name="Regrant category")
        self.ctx = OperationContext(
            self.leader.pk, ActorRole.LEADER, Scope.LAB, self.lab.pk,
            self.now, "regrant-request", "regrant-event", None,
        )
        self.training = {
            "trainer": "Trainer", "training_date": timezone.localdate(self.now),
            "training_evidence": "Offline training confirmed",
        }

    def grant(self, **changes):
        return grant_qualification(**{
            "ctx": self.ctx, "beneficiary_membership_id": self.beneficiary.pk,
            "category_id": self.category.pk, **self.training, **changes,
        })

    def regrant(self, **changes):
        return regrant_qualification(**{
            "ctx": self.ctx, "beneficiary_membership_id": self.beneficiary.pk,
            "category_id": self.category.pk, **self.training, **changes,
        })

    def test_regrant_supersedes_active_and_extends_or_shortens_expiry(self):
        long_end = self.now + timedelta(days=30)
        short_end = self.now + timedelta(days=5)
        with business_transaction():
            first = self.grant(expires_at=long_end)
        with business_transaction():
            extended = self.regrant(expires_at=self.now + timedelta(days=90))
        first.refresh_from_db()
        self.assertEqual(extended.superseded_id, first.pk)
        self.assertEqual(first.status, Qualification.Status.SUPERSEDED)
        self.assertIsNone(first.active_marker)
        self.assertEqual(first.invalidated_reason, "SUPERSEDED")
        self.assertEqual(first.expires_at, long_end)
        self.assertEqual(extended.qualification.status, Qualification.Status.ACTIVE)
        self.assertEqual(extended.qualification.expires_at, self.now + timedelta(days=90))

        with business_transaction():
            shortened = self.regrant(expires_at=short_end)
        extended.qualification.refresh_from_db()
        self.assertEqual(extended.qualification.status, Qualification.Status.SUPERSEDED)
        self.assertEqual(shortened.qualification.expires_at, short_end)
        self.assertEqual(Qualification.objects.filter(membership=self.beneficiary, category=self.category).count(), 3)
        self.assertEqual(
            Qualification.objects.filter(
                membership=self.beneficiary, category=self.category, status=Qualification.Status.ACTIVE,
                active_marker=1,
            ).count(),
            1,
        )

    def test_regrant_uses_current_training_version_and_supports_temporary_or_permanent(self):
        with business_transaction():
            first = self.grant()
        self.category.training_version = 3
        self.category.save(update_fields=("training_version",))
        with business_transaction():
            temporary = self.regrant(expires_at=self.now + timedelta(days=10))
        self.assertEqual(temporary.qualification.training_version, 3)
        self.assertIsNotNone(temporary.qualification.expires_at)
        with business_transaction():
            permanent = self.regrant(expires_at=None)
        self.assertEqual(permanent.qualification.training_version, 3)
        self.assertIsNone(permanent.qualification.expires_at)
        first.refresh_from_db()
        self.assertEqual(first.status, Qualification.Status.SUPERSEDED)

    def test_regrant_after_terminal_history_preserves_history_without_reviving(self):
        with business_transaction():
            first = self.grant()
        first.status = Qualification.Status.REVOKED
        first.active_marker = None
        first.invalidated_at = self.now
        first.invalidated_reason = "REVOKED"
        first.save(update_fields=("status", "active_marker", "invalidated_at", "invalidated_reason"))
        with business_transaction():
            again = self.regrant()
        first.refresh_from_db()
        self.assertEqual(first.status, Qualification.Status.REVOKED)
        self.assertIsNone(first.active_marker)
        self.assertEqual(again.superseded_id, None)
        self.assertEqual(again.qualification.status, Qualification.Status.ACTIVE)
        self.assertNotEqual(again.qualification.pk, first.pk)

    def test_due_active_must_be_expired_before_regrant(self):
        with business_transaction():
            first = self.grant(expires_at=self.now + timedelta(seconds=1))
        later = replace(self.ctx, now=self.now + timedelta(minutes=1))
        with business_transaction(), self.assertRaises(StateConflict):
            regrant_qualification(**{
                "ctx": later, "beneficiary_membership_id": self.beneficiary.pk,
                "category_id": self.category.pk, **self.training,
            })
        first.refresh_from_db()
        self.assertEqual(first.status, Qualification.Status.ACTIVE)

    def test_ended_membership_and_disabled_category_are_rejected(self):
        self.category.requires_qualification = False
        self.category.save(update_fields=("requires_qualification",))
        with business_transaction(), self.assertRaises(StateConflict):
            self.regrant()
        self.category.requires_qualification = True
        self.category.save(update_fields=("requires_qualification",))
        self.beneficiary.status = LabMembership.Status.ENDED
        self.beneficiary.active_marker = None
        self.beneficiary.save(update_fields=("status", "active_marker"))
        with business_transaction(), self.assertRaises(ResourceNotFound):
            self.regrant()
        self.assertFalse(Qualification.objects.exists())

    def test_self_regrant_requires_sole_leader_exception_and_other_leader_can_regrant(self):
        second = User.objects.create(username="regrant-second-leader")
        LabMembership.objects.create(user=second, lab=self.lab, role=LabMembership.Role.LEADER)
        with business_transaction():
            first = self.grant()
        with business_transaction(), self.assertRaises(AccessDenied):
            regrant_qualification(**{
                "ctx": self.ctx, "beneficiary_membership_id": self.leadership.pk,
                "category_id": self.category.pk, **self.training,
            })
        second_ctx = replace(self.ctx, actor_id=second.pk)
        with business_transaction():
            result = regrant_qualification(**{
                "ctx": second_ctx, "beneficiary_membership_id": self.beneficiary.pk,
                "category_id": self.category.pk, **self.training,
            })
        first.refresh_from_db()
        self.assertEqual(first.status, Qualification.Status.SUPERSEDED)
        self.assertEqual(result.qualification.status, Qualification.Status.ACTIVE)