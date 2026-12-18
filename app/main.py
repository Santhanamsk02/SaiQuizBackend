from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import admin, auth, courses, friendly_match, roadmap, singaari, singaari_extras, sql_databases, student
from app.core.config import get_settings
from app.db.init_db import init_db


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Quiz Portal for Sai API",
        version="1.0.0",
        description="Proctored Quiz Assessment Platform API (SQLite dev / Supabase Postgres prod)",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health", tags=["System"])
    def healthcheck():
        return {
            "status": "ok",
            "environment": settings.ENVIRONMENT,
            "database_backend": "sqlite" if settings.is_sqlite else "postgresql",
        }

    app.include_router(auth.router, prefix="/api")
    app.include_router(admin.router, prefix="/api")
    app.include_router(student.router, prefix="/api")
    app.include_router(sql_databases.router, prefix="/api")
    app.include_router(courses.router, prefix="/api")
    app.include_router(roadmap.router, prefix="/api")
    app.include_router(friendly_match.router, prefix="/api")
    app.include_router(singaari.router, prefix="/api")
    app.include_router(singaari.admin_router, prefix="/api")
    app.include_router(singaari_extras.router, prefix="/api")
    return app


app = create_app()
