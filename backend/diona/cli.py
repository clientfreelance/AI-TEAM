"""python -m diona.cli init | keys"""
import secrets
import sys

from cryptography.fernet import Fernet

from .config import get_settings
from .db import session_scope
from .knowledge import seed
from .models import User
from .orchestrator import register_agents
from .security import hash_password


def init():
    s = get_settings()
    with session_scope() as db:
        register_agents(db)
        seed(db)
        if not db.query(User).first():
            if not (s.founder_email and len(s.founder_password) >= 12):
                sys.exit("Set FOUNDER_EMAIL and a FOUNDER_PASSWORD of 12+ characters to create the first account.")
            db.add(User(email=s.founder_email.lower(), password_hash=hash_password(s.founder_password),
                        role="founder"))
            print(f"Founder account created for {s.founder_email}")
    print("Initialised.")


def keys():
    print(f"SECRET_KEY={secrets.token_urlsafe(48)}\nENCRYPTION_KEY={Fernet.generate_key().decode()}")


if __name__ == "__main__":
    {"init": init, "keys": keys}[sys.argv[1]]()
