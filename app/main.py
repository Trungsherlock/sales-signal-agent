from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings, get_settings
from app.db import check_database, make_engine


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or get_settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.db_engine = make_engine(config)
        try:
            yield
        finally:
            application.state.db_engine.dispose()

    application = FastAPI(title="Sales Signal Agent", version="0.1.0", lifespan=lifespan)

    @application.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/readyz")
    def readyz(request: Request) -> JSONResponse:
        try:
            check_database(request.app.state.db_engine)
        except SQLAlchemyError:
            return JSONResponse(status_code=503, content={"status": "not_ready"})
        return JSONResponse(content={"status": "ready"})

    return application


app = create_app()
