import os

try:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except ImportError:
    pass

MIN_PLAYERS = 2
MAX_PLAYERS = 15
RATE_LIMIT_SECONDS = 3

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin123")
SECRET_KEY = os.environ.get("SECRET_KEY", "cybur-hunt-dev-secret-key")
