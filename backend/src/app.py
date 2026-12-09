from fastapi import FastAPI

from src.domain.contract import TITLE, WORKFLOW
from src.errors import configure_errors
from src.lifecycle import lifespan
from src.middleware import limit_body, request_context
from src.routes import auth, datasets, ops, outsourcing, reviews, runs


app = FastAPI(title=TITLE, description=WORKFLOW, version="1.1.0", lifespan=lifespan, docs_url=None, redoc_url=None)
configure_errors(app)
app.middleware("http")(limit_body)
app.middleware("http")(request_context)
app.include_router(ops.router)
for router in (auth.router, datasets.router, runs.router, reviews.router):
    app.include_router(router, prefix="/api")
# Outsourcing scan-gate / reel / handover workflow. The same routers are also
# mounted under /api/outsourcing as the canonical namespace and at /api for
# the short film/reel/handover resources.
app.include_router(outsourcing.outsourcing_router, prefix="/api/outsourcing")
app.include_router(outsourcing.films_router, prefix="/api")
app.include_router(outsourcing.reels_router, prefix="/api")
app.include_router(outsourcing.outsourcing_router, prefix="/api")
app.include_router(outsourcing.films_router, prefix="/api/outsourcing")
app.include_router(outsourcing.reels_router, prefix="/api/outsourcing")
