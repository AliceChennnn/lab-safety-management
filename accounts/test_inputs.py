from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from accounts.forms import BusinessRegistrationForm
from accounts.validators import PasswordPolicyValidator


class PasswordPolicyTests(SimpleTestCase):
    def test_accepts_eight_and_128_characters_with_letters_and_digits(self):
        validator = PasswordPolicyValidator()
        for value in ("Abcde!12", "Aa1" + "x" * 125):
            with self.subTest(length=len(value)):
                validator.validate(value)

    def test_rejects_values_outside_length_bounds(self):
        for value in ("Abcde12", "Aa1" + "x" * 126):
            with self.subTest(length=len(value)), self.assertRaises(ValidationError) as caught:
                PasswordPolicyValidator().validate(value)
            self.assertIn("password_length", [error.code for error in caught.exception.error_list])

    def test_rejects_password_without_ascii_letter(self):
        for value in ("1234567!", "密码全角１２３四五六"):
            with self.subTest(value=value), self.assertRaises(ValidationError) as caught:
                PasswordPolicyValidator().validate(value)
            self.assertIn("password_no_letter", [error.code for error in caught.exception.error_list])

    def test_rejects_password_without_ascii_digit(self):
        for value in ("NoDigitsHere!", "Letters１２３!"):
            with self.subTest(value=value), self.assertRaises(ValidationError) as caught:
                PasswordPolicyValidator().validate(value)
            self.assertIn("password_no_digit", [error.code for error in caught.exception.error_list])

    def test_accepts_unicode_characters_alongside_ascii_letters_and_digits(self):
        PasswordPolicyValidator().validate("Quartz7你好!")

    def test_project_password_validation_enforces_character_policy(self):
        with self.assertRaises(ValidationError) as caught:
            validate_password("NoDigitsHere!")
        self.assertIn("password_no_digit", [error.code for error in caught.exception.error_list])


class BusinessRegistrationFormTests(SimpleTestCase):
    def setUp(self):
        self.data = {
            "username": "researcher",
            "password1": "Quartz!7Nettle",
            "password2": "Quartz!7Nettle",
        }

    def test_accepts_valid_registration_input_without_database_access(self):
        form = BusinessRegistrationForm(self.data)
        self.assertTrue(form.is_valid(), form.errors.as_data())
        self.assertEqual(form.cleaned_data, self.data)

    def test_normalizes_username_like_django_user_model(self):
        form = BusinessRegistrationForm({**self.data, "username": "  ｒｅｓｅａｒｃｈｅｒ  "})
        self.assertTrue(form.is_valid(), form.errors.as_data())
        self.assertEqual(form.cleaned_data["username"], "researcher")

    def test_rejects_invalid_or_overlong_username(self):
        for value in ("<script>", "two words", "a" * 151, ""):
            with self.subTest(value=value):
                form = BusinessRegistrationForm({**self.data, "username": value})
                self.assertFalse(form.is_valid())
                self.assertIn("username", form.errors)

    def test_rejects_mismatched_password_confirmation(self):
        form = BusinessRegistrationForm({**self.data, "password2": "Different!8Nettle"})
        self.assertFalse(form.is_valid())
        self.assertEqual(form.errors.as_data()["password2"][0].code, "password_mismatch")

    def test_rejects_missing_password_fields(self):
        for name in ("password1", "password2"):
            with self.subTest(field=name):
                form = BusinessRegistrationForm({**self.data, name: ""})
                self.assertFalse(form.is_valid())
                self.assertIn(name, form.errors)

    def test_rejects_weak_password_under_shared_policy(self):
        form = BusinessRegistrationForm({
            **self.data, "password1": "NoDigitsHere!", "password2": "NoDigitsHere!"
        })
        self.assertFalse(form.is_valid())
        self.assertIn("password_no_digit", [error.code for error in form.errors.as_data()["password2"]])

    def test_preserves_django_common_password_validation(self):
        form = BusinessRegistrationForm({
            **self.data, "password1": "password123", "password2": "password123"
        })
        self.assertFalse(form.is_valid())
        self.assertIn("password_too_common", [error.code for error in form.errors.as_data()["password2"]])

    def test_checks_password_similarity_to_proposed_username(self):
        form = BusinessRegistrationForm({
            **self.data,
            "username": "QuartzNettle",
            "password1": "QuartzNettle7!",
            "password2": "QuartzNettle7!",
        })
        self.assertFalse(form.is_valid())
        self.assertIn("password_too_similar", [error.code for error in form.errors.as_data()["password2"]])

    def test_excludes_client_supplied_privileged_fields(self):
        form = BusinessRegistrationForm({
            **self.data,
            "account_type": "ADMIN",
            "is_staff": "1",
            "is_superuser": "1",
            "is_active": "0",
            "session_version": "99",
            "groups": [1],
            "user_permissions": [1],
        })
        self.assertTrue(form.is_valid(), form.errors.as_data())
        self.assertEqual(set(form.cleaned_data), {"username", "password1", "password2"})

    def test_password_whitespace_is_preserved(self):
        value = " Quartz!7Nettle "
        form = BusinessRegistrationForm({**self.data, "password1": value, "password2": value})
        self.assertTrue(form.is_valid(), form.errors.as_data())
        self.assertEqual(form.cleaned_data["password1"], value)
        self.assertEqual(form.cleaned_data["password2"], value)
