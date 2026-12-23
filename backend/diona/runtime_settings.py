"""Founder-editable settings stored in the database."""
import copy

from sqlalchemy.orm import Session

from .models import Setting

# mode: approval (founder approves each one) | auto (standing authorisation) | blocked
DEFAULTS: dict = {
    "control": {"kill_switch": False, "execution_mode": "sandbox"},
    "policy": {
        "send_email": {"mode": "approval", "daily_limit": 25},
        "send_message": {"mode": "approval", "daily_limit": 50},
        "reply_comment": {"mode": "approval", "daily_limit": 50},
        "publish_post": {"mode": "approval", "daily_limit": 5},
        "book_meeting": {"mode": "approval", "daily_limit": 10},
        "send_report": {"mode": "auto", "daily_limit": 3},
    },
    "budget": {"daily_usd": 15.0, "task_usd": 1.0, "task_max_steps": 20, "daily_tasks": 150, "max_depth": 3},
    "priorities": {"text": "Book demos with saree and bridal boutiques in Chennai and Bengaluru."},
    "retention": {"activity_days": 180, "message_days": 730},
    "reports": {"recipient": ""},
}


def get(db: Session, key: str) -> dict:
    row = db.get(Setting, key)
    value = copy.deepcopy(DEFAULTS[key])
    if row:
        for k, v in row.value.items():
            if isinstance(v, dict) and isinstance(value.get(k), dict):
                value[k].update(v)
            else:
                value[k] = v
    return value


def put(db: Session, key: str, value: dict):
    row = db.get(Setting, key)
    if row:
        row.value = {**row.value, **value}
    else:
        db.add(Setting(key=key, value=value))
    db.flush()
