"""Production entry point: uvicorn --factory scout.server:make_app"""

from fastapi import FastAPI
from langgraph.store.memory import InMemoryStore

from scout.__main__ import build_runner
from scout.config import load_settings
from scout.web import create_app


def make_app() -> FastAPI:
    uri = load_settings().mongodb_uri
    uri = uri.get_secret_value() if uri else None
    checkpointer = None
    if uri:  # runs survive a restart; without it they live in memory
        from langgraph.checkpoint.mongodb import MongoDBSaver
        from pymongo import MongoClient

        checkpointer = MongoDBSaver(MongoClient(uri, serverSelectionTimeoutMS=5000), db_name="scout")
    return create_app(build_runner(checkpointer, InMemoryStore()))  # ponytail: saved preferences last until restart
