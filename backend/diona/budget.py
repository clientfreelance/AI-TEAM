from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import runtime_settings
from .actions import day_start
from .models import AgentState, Usage


def spent_today(db: Session, agent: str | None = None) -> tuple[float, int]:
    stmt = select(func.coalesce(func.sum(Usage.cost_usd), 0.0),
                  func.coalesce(func.sum(Usage.input_tokens + Usage.output_tokens), 0)
                  ).where(Usage.created_at >= day_start())
    if agent:
        stmt = stmt.where(Usage.agent == agent)
    cost, tokens = db.execute(stmt).one()
    return float(cost), int(tokens)


def blocked_reason(db: Session, agent: str) -> str | None:
    limits = runtime_settings.get(db, "budget")
    if spent_today(db)[0] >= limits["daily_usd"]:
        return "workforce daily budget reached"
    state = db.get(AgentState, agent)
    cost, tokens = spent_today(db, agent)
    if state and cost >= state.daily_budget_usd:
        return f"{agent} daily budget reached"
    if state and tokens >= state.daily_token_budget:
        return f"{agent} daily token budget reached"
    return None
