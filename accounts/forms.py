from django import forms
from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.forms import UsernameField
from django.contrib.auth.validators import UnicodeUsernameValidator


class BusinessRegistrationForm(forms.Form):
    """Validate registration input; account creation and auditing belong to the service."""

    username = UsernameField(label="用户名", max_length=150, validators=[UnicodeUsernameValidator()])
    password1 = forms.CharField(
        label="密码", strip=False, min_length=8, max_length=128, widget=forms.PasswordInput
    )
    password2 = forms.CharField(
        label="确认密码", strip=False, min_length=8, max_length=128, widget=forms.PasswordInput
    )

    def clean_password2(self):
        password1 = self.cleaned_data.get("password1")
        password2 = self.cleaned_data["password2"]
        if password1 is None:
            return password2
        if password1 != password2:
            raise forms.ValidationError("两次输入的密码不一致。", code="password_mismatch")
        user = get_user_model()(username=self.cleaned_data.get("username", ""))
        password_validation.validate_password(password2, user=user)
        return password2
