"""WSGI/ASGI entry point: uvicorn app.main:app --host 127.0.0.1 --port 8000"""
from __future__ import annotations

from .factory import create_app

app = create_app()
