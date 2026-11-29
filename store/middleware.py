from django.contrib.auth import logout


def telegram_session(get_response):
    def middleware(request):
        telegram_id = request.session.get("linked_telegram_id")
        if telegram_id and request.user.is_authenticated:
            from .models import Account
            if not Account.objects.filter(user=request.user, telegram_id=telegram_id).exists():
                logout(request)
        return get_response(request)
    return middleware


def browser_security(get_response):
    def middleware(request):
        response = get_response(request)
        response["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://telegram.org; img-src 'self' data:; "
            "style-src 'self'; frame-ancestors 'self' https://web.telegram.org https://*.web.telegram.org; "
            "object-src 'none'; base-uri 'none'; form-action 'self'"
        )
        return response
    return middleware


def client_ip(request):
    from ipaddress import ip_address

    for candidate in (request.META.get("HTTP_X_REAL_IP"), request.META.get("REMOTE_ADDR")):
        if candidate:
            try:
                return str(ip_address(candidate))
            except ValueError:
                continue
    return None
