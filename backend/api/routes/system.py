"""Health check (also hands out the CSRF token) and calculation tools."""

from __future__ import annotations

from .. import config
from tools import registry
from ..web import security
from .document_extractions import enabled


def health(ctx):
    user = ctx.user
    return {"ok": True, "storage": "postgresql", "retrieval": "hybrid-rrf", "llmConfigured": config.llm_configured(),
            "csrfToken": security.csrf_token, "user": user, "setupRequired": False,
            "documents": len(ctx.db.allowed_document_ids(user)) if user["role"] != "guest" and not user.get("must_change_password") else 0,
            "version": config.VERSION, "authenticated": user["role"] in ("admin", "operator", "viewer"),
            "publicAccess": False,"askTimeoutMs":config.ask_timeout_ms(), "pdfExtraction": enabled()}


def tools(_ctx):
    # assistantTools: what the model may request on /api/ask (ADR 0024).
    return {"tools": registry.http_catalog(), "assistantTools": registry.catalog()}


def calculate_emissions(ctx):
    result = ctx.db.calculate_emissions(ctx.body)
    ctx.db.audit(ctx.user, "tool", "계산 실행", "calculate_emissions", {"id": result["id"]})
    return {"result": result}


def voyage_time(ctx):
    result = ctx.db.voyage_time(ctx.body)
    ctx.db.audit(ctx.user, "tool", "계산 실행", "voyage_time", {"id": result["id"]})
    return {"result": result}


GET = {"health": health, "tools": tools}
POST = {"tools/calculate_emissions": calculate_emissions, "tools/voyage_time": voyage_time}
