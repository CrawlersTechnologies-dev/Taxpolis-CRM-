from visibility import rules

from . import phones


class ClearViewerMiddleware:
    """Start every request with no signed-in person noted, so one person's phone setting can never carry over to the next request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        phones.reset()
        rules.begin_request()
        try:
            return self.get_response(request)
        finally:
            phones.reset()
            rules.end_request()
