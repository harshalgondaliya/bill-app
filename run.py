
import os
import logging
from pathlib import Path
from datetime import timedelta

from dotenv import load_dotenv

# Always load .env from the folder containing run.py.
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
PORT = int(os.getenv("PORT", "5000"))
SESSION_COOKIE_NAME = "bhumi_session_v2"

from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix
from app.database import create_tables, DATABASE_FILE, USE_POSTGRES
from app.routes import register_routes

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "app" / "templates"),
    static_folder=str(BASE_DIR / "app" / "static"),
)

secret = os.getenv("SECRET_KEY", "").strip()

if not secret:
    if APP_ENV == "production" or os.getenv("RENDER") or os.getenv("DATABASE_URL"):
        raise RuntimeError(
            "SECRET_KEY is required in production. Configure it in hosting settings."
        )

    secret = "local-development-only-change-before-deployment"
    logging.warning("Using development-only SECRET_KEY.")

if APP_ENV == "production" and secret == "replace-with-a-long-random-secret":
    raise RuntimeError("Replace the placeholder SECRET_KEY before deployment.")

app.config.update(
    SECRET_KEY=secret,
    APP_ENV=APP_ENV,

    SESSION_COOKIE_NAME=SESSION_COOKIE_NAME,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv(
        "COOKIE_SECURE",
        "true" if APP_ENV == "production" or os.getenv("RENDER") else "false"
    ).lower() in ("1", "true", "yes"),
    SESSION_COOKIE_PATH="/",

    PERMANENT_SESSION_LIFETIME=timedelta(days=14),
    SESSION_REFRESH_EACH_REQUEST=False,

    MAX_CONTENT_LENGTH=16 * 1024 * 1024,
)

app.wsgi_app = ProxyFix(
    app.wsgi_app,
    x_for=1,
    x_proto=1,
    x_host=1
)

if (APP_ENV == "production" or os.getenv("RENDER")) and not os.getenv("DATABASE_URL"):
    raise RuntimeError(
        "DATABASE_URL is required for cloud hosting."
    )

create_tables()
register_routes(app)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    print("\n" + "=" * 55, flush=True)
    print("BHUMI ICE-CREAM APPLICATION", flush=True)
    print("=" * 55, flush=True)
    print(f"Environment: {APP_ENV}", flush=True)
    print(f"Port: {PORT}", flush=True)
    print(f"Database: {'PostgreSQL' if USE_POSTGRES else 'SQLite'}", flush=True)

    if not USE_POSTGRES:
        print(f"Database file: {DATABASE_FILE}", flush=True)

    print(f"Session cookie: {SESSION_COOKIE_NAME}", flush=True)
    print(f"Secure cookie: {app.config['SESSION_COOKIE_SECURE']}", flush=True)
    print(f"Secret configured: {bool(os.getenv('SECRET_KEY'))}", flush=True)
    print(f"Open: http://127.0.0.1:{PORT}", flush=True)
    print("=" * 55 + "\n", flush=True)

    from waitress import serve
    serve(app, host="0.0.0.0", port=PORT)
