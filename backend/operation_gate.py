"""Admission barrier for reset; includes response background tasks, excludes streams."""
import threading
import time


class OperationGate:
    def __init__(self):
        self.condition = threading.Condition()
        self.blocked = False
        self.active = 0
        self.reset_lock = threading.Lock()

    def enter(self):
        with self.condition:
            if self.blocked:
                return False
            self.active += 1
            return True

    def leave(self):
        with self.condition:
            self.active -= 1
            self.condition.notify_all()

    def block(self):
        with self.condition:
            self.blocked = True

    def wait(self, timeout=20):
        deadline = time.monotonic() + timeout
        with self.condition:
            while self.active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.condition.wait(remaining)
        return True

    def reopen(self):
        with self.condition:
            self.blocked = False


gate = OperationGate()


class ResetAdmissionMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        from starlette.responses import JSONResponse
        if scope['type'] != 'http' or scope.get('path') in {
            '/api/maintenance/reset', '/api/session', '/openapi.json', '/docs', '/docs/oauth2-redirect',
        }:
            return await self.app(scope, receive, send)
        stream = scope.get('path', '').endswith('/stream.mjpg')
        if stream:
            if gate.blocked:
                return await JSONResponse({'detail': 'Restablecimiento pendiente'}, status_code=503)(scope, receive, send)
            return await self.app(scope, receive, send)
        if not gate.enter():
            return await JSONResponse({'detail': 'Restablecimiento pendiente'}, status_code=503)(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            gate.leave()
