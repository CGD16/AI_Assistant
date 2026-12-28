import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from importlib.resources import files

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.websockets import WebSocketDisconnect

from cgd import protocol as p
from cgd.api.auth import COOKIE, SUBPROTOCOL, Auth
from cgd.api.gpu import read_gpu
from cgd.config import Settings
from cgd.domain.errors import RequestError, StorageError
from cgd.orchestrator.service import Orchestrator

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
LOGIN_HINT = """<!doctype html><html lang="de"><meta charset="utf-8"><title>CGD</title>
<h1>Nicht angemeldet</h1><p>Öffne die Seite bitte mit dem Befehl <code>uv run cgd web</code>.</p>"""
MAX_WAITING_EVENTS = 2000


def create_app(
    settings: Settings,
    orchestrator: Orchestrator,
    auth: Auth,
    gpu_share: Callable[[], Awaitable[float | None]],
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        yield
        await orchestrator.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # Rejects foreign host names that a website has pointed at 127.0.0.1 (DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        from_site = request.headers.get("origin") == auth.site_origin
        if from_site and request.method == "OPTIONS":
            response = Response(status_code=204)
            response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        else:
            response = await call_next(request)
        if from_site:
            response.headers["Access-Control-Allow-Origin"] = auth.site_origin
            response.headers["Vary"] = "Origin"
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-cache"
        return response

    def signed_in(request: Request) -> None:
        if not auth.allows(request):
            raise HTTPException(401, "Nicht angemeldet.")

    protected = [Depends(signed_in)]

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"app": "cgd"}

    @app.post("/api/login-code")
    async def login_code(request: Request) -> dict[str, str]:
        if not auth.has_header(request):
            raise HTTPException(401)
        return {"code": auth.new_code()}

    @app.post("/api/site-code")
    async def site_code(request: Request) -> dict[str, str]:
        if not (auth.allows(request) and auth.has_header(request)):
            raise HTTPException(401)
        return {"code": auth.new_site_code()}

    @app.post("/api/site-login")
    async def site_login(request: Request, body: p.SiteLogin) -> dict[str, str]:
        if request.headers.get("origin") != auth.site_origin:
            raise HTTPException(403)
        token = auth.redeem_site(body.code)
        if token is None:
            raise HTTPException(401, "Der Code ist abgelaufen.")
        return {"token": token}

    @app.get("/login")
    async def login(code: str) -> Response:
        if not auth.redeem(code):
            return HTMLResponse(LOGIN_HINT, status_code=401)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            COOKIE, auth.token, max_age=365 * 86400, httponly=True, samesite="strict"
        )
        return response

    @app.get("/")
    async def index(request: Request) -> Response:
        if not auth.allows(request):
            return HTMLResponse(LOGIN_HINT, status_code=401)
        return HTMLResponse(files("cgd").joinpath("web/index.html").read_text("utf-8"))

    @app.get("/api/sessions", dependencies=protected)
    async def sessions() -> list[p.SessionView]:
        return [
            p.SessionView(id=s.id, title=s.title, last_active=s.last_active, turns=s.turns)
            for s in orchestrator.sessions()
        ]

    @app.get("/api/status", dependencies=protected)
    async def status() -> p.Status:
        share, gpu = await asyncio.gather(gpu_share(), read_gpu())
        return p.Status(
            assistant_name=settings.assistant_name,
            model=settings.model,
            context_tokens=settings.context_tokens,
            model_gpu_share=share,
            gpu=gpu,
        )

    @app.websocket("/ws")
    async def websocket(socket: WebSocket) -> None:
        if not auth.allows(socket):
            await socket.close(1008)
            return
        offered = socket.scope.get("subprotocols", [])
        await socket.accept(subprotocol=SUBPROTOCOL if SUBPROTOCOL in offered else None)
        await _serve_client(socket, orchestrator)

    app.mount("/static", StaticFiles(packages=[("cgd", "web")]))
    return app


async def _serve_client(socket: WebSocket, orchestrator: Orchestrator) -> None:
    # A client that reads too slowly is disconnected. It gets a new snapshot when it reconnects.
    waiting: asyncio.Queue[p.ServerEvent | None] = asyncio.Queue(MAX_WAITING_EVENTS)

    def send(event: p.ServerEvent) -> None:
        if waiting.full():
            orchestrator.detach(send)
            waiting.get_nowait()
            waiting.put_nowait(None)
        else:
            waiting.put_nowait(event)

    async def write() -> None:
        while (event := await waiting.get()) is not None:
            await socket.send_text(event.model_dump_json())
        await socket.close(1013)

    async def read() -> None:
        while True:
            text = await socket.receive_text()
            try:
                _handle(p.client_event.validate_json(text), orchestrator, send)
            except ValidationError:
                send(p.ErrorEvent(message="Ungültige oder zu lange Nachricht."))
            except (RequestError, StorageError) as e:
                send(p.ErrorEvent(message=str(e)))

    tasks = [asyncio.create_task(write()), asyncio.create_task(read())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            error = task.exception()
            if error and not isinstance(error, WebSocketDisconnect):
                raise error
    finally:
        orchestrator.detach(send)
        for task in tasks:
            task.cancel()
        # Unlike `gather`, `wait` passes on a cancellation from outside unchanged.
        await asyncio.wait(tasks)


def _handle(event: p.ClientEvent, orchestrator: Orchestrator, send: Callable[..., None]) -> None:
    match event:
        case p.Attach():
            orchestrator.attach(send, event.session_id)
        case p.InputText():
            orchestrator.submit(send, event.text, event.profile)
        case p.CancelTask():
            orchestrator.cancel(event.task_id)
        case p.DecideApproval():
            orchestrator.decide(send, event.step_id, event.decision)
        case p.UndoStep():
            orchestrator.undo(send, event.step_id)
