from collections import Counter
from time import perf_counter

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from app.core.config import settings

_requests = Counter()
_durations: Counter[str] = Counter()


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        started = perf_counter()
        response = await call_next(request)
        route = request.url.path.split("?")[0]
        key = f'{request.method}|{route}|{response.status_code}'
        _requests[key] += 1
        _durations[route] += int((perf_counter() - started) * 1000)
        return response


def metrics_response(token: str | None) -> PlainTextResponse:
    if settings.metrics_token and token != settings.metrics_token:
        return PlainTextResponse("unauthorized", status_code=401)
    lines = ["# TYPE http_requests_total counter"]
    for key, count in sorted(_requests.items()):
        method, route, status = key.split("|", 2)
        lines.append(f'http_requests_total{{method="{method}",route="{route}",status="{status}"}} {count}')
    lines.append("# TYPE http_request_duration_ms_total counter")
    for route, total in sorted(_durations.items()):
        lines.append(f'http_request_duration_ms_total{{route="{route}"}} {total}')
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
