# Diona AI Workforce OS

Diona Digital Labs' internal AI marketing and business development department: 13 agents that plan, delegate,
research, create content, work leads and handle enquiries, running on persistent workers with a founder
command center.

It starts in **sandbox mode** with every outbound action requiring approval. Nothing is sent or published until
you connect accounts, pass their connection tests and switch to production.

## Quick start

```bash
cp .env.example .env            # set POSTGRES_PASSWORD, FOUNDER_EMAIL, FOUNDER_PASSWORD (12+ chars), ANTHROPIC_API_KEY
docker compose build
docker compose run --rm --no-deps api python -m diona.cli keys   # paste both lines into .env
docker compose up -d
```

Open http://localhost:3000 and sign in. See [deployment](docs/DEPLOYMENT.md) for a cloud server and for
connecting accounts, and [architecture](docs/ARCHITECTURE.md) for how it works and what is not built.

## The workforce

| Agent | Role | Runs (IST) |
|---|---|---|
| ORACLE | Market intelligence | 00:00 |
| MUSE | Creative direction | 03:00 |
| PIXEL | Content production | 04:00 |
| SCOUT | Lead discovery | 06:00 |
| HUNTER | Sales and outreach | 09:00 |
| PULSE | Social media | 12:00 |
| ATLAS | Onboarding and demos | 15:00 |
| INSIGHT | Growth analytics | 20:30 |
| NEXUS | Chief Growth Officer | 21:00 |
| ECHO | Customer enquiries | on each incoming message |
| GUARDIAN | Quality review | rule checks and an AI review on every outbound action |
| VAULT | Budgets | on demand; budget limits are enforced in code |
| SENTINEL | Reliability | on demand; health checks run every 5 minutes without a model |

Schedules, budgets and pause state are editable in **Agent performance**.

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r backend/requirements.txt
# PostgreSQL 16 with pgvector and FFmpeg installed; a database named diona_test
cd backend && pytest
cd ../frontend && npm install && npm run typecheck && npm run build
```
