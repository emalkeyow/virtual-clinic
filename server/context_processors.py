from server.models import Notification


def unread_notifications(request):
    """Adds `unread_notification_count` (for the sidebar badge) for logged-in users with an account."""
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated or not hasattr(user, 'account'):
        return {}
    return {
        'unread_notification_count': Notification.objects.filter(account=user.account, read=False).count()
    }
