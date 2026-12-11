from .models import Notification


def get_unread_count(user_id) -> int:
    """Count unread notifications for an account selected by a trusted caller."""
    return Notification.objects.filter(
        recipient_id=user_id, recipient__is_active=True, read_at__isnull=True
    ).count()
