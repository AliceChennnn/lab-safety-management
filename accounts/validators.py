from string import ascii_letters, digits

from django.core.exceptions import ValidationError


class PasswordPolicyValidator:
    """Shared password policy for registration and password changes (SEC-REQ-01)."""

    def validate(self, password, user=None):
        errors = []
        if not 8 <= len(password) <= 128:
            errors.append(ValidationError("密码须为 8 至 128 个字符。", code="password_length"))
        if not any(character in ascii_letters for character in password):
            errors.append(ValidationError("密码须包含至少一个英文字母。", code="password_no_letter"))
        if not any(character in digits for character in password):
            errors.append(ValidationError("密码须包含至少一个数字（0–9）。", code="password_no_digit"))
        if errors:
            raise ValidationError(errors)

    def get_help_text(self):
        return "密码须为 8 至 128 个字符，并至少包含一个英文字母和一个数字（0–9）。"
