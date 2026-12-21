from unittest.mock import patch

from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from common.management.commands.seed_acceptance_data import check_environment


class AcceptanceSeedGuardTests(SimpleTestCase):
    def test_default_production_rejected_before_connection(self):
        with override_settings(SETTINGS_MODULE="config.production_settings"), patch.dict(
            "os.environ", {"LAB_SAFETY_ACCEPTANCE_SEED": "local"}, clear=False
        ), patch("common.management.commands.seed_acceptance_data.connection") as db:
            db.settings_dict = {"NAME": "lab_safety_prod", "USER": "lab_safety_app", "HOST": "127.0.0.1"}
            db.vendor = "mysql"
            with self.assertRaises(CommandError):
                check_environment(False)
            db.cursor.assert_not_called()

    def test_cloud_requires_explicit_separate_authorization_and_identity(self):
        with override_settings(SETTINGS_MODULE="config.production_settings", DEBUG=False), patch(
            "common.management.commands.seed_acceptance_data.connection"
        ) as db:
            db.vendor = "mysql"
            for token, name, user, host in (
                ("local", "lab_safety_prod", "lab_safety_app", "127.0.0.1"),
                ("cloud-demo", "lab_safety_dev", "lab_safety_app", "127.0.0.1"),
                ("cloud-demo", "lab_safety_prod", "lab_safety_migrator", "127.0.0.1"),
                ("cloud-demo", "lab_safety_prod", "lab_safety_app", "remote.example"),
            ):
                with self.subTest(token=token, name=name, user=user, host=host), patch.dict(
                    "os.environ", {"LAB_SAFETY_ACCEPTANCE_SEED": token}, clear=False
                ):
                    db.settings_dict = {"NAME": name, "USER": user, "HOST": host}
                    with self.assertRaises(CommandError):
                        check_environment(True)
            db.cursor.assert_not_called()
