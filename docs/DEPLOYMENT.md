# Deployment

## Server

A small always-on Linux server (2 vCPU, 4 GB RAM) with Docker is enough to start.

1. Follow the quick start in the README.
2. Put an HTTPS reverse proxy (Caddy, nginx) in front of `127.0.0.1:3000`.
3. Set `PUBLIC_BASE_URL=https://your.domain` and `COOKIE_SECURE=true`, then `docker compose up -d`.
4. Back up the `pgdata` and `media` volumes, and keep `.env` somewhere safe: without `ENCRYPTION_KEY` the stored
   credentials cannot be read.

Example: `docker compose exec db pg_dump -U diona diona > backup.sql`

Upgrade with `git pull && docker compose up -d --build`; migrations run automatically.

## Connect services one at a time

Each account shows **configured** until **Test connection** succeeds, then **verified**. Only verified accounts
are used in production. A test reads the account; it does not prove you have permission to publish or send, so
try one approved action per channel before widening permissions.

Set the redirect URI in every OAuth app to `<PUBLIC_BASE_URL>/api/oauth/callback`.

| Service | `.env` | On the Integrations page | Notes |
|---|---|---|---|
| Models | `ANTHROPIC_API_KEY` (or OpenAI/Gemini key, model and prices) | — | Required for agents to work |
| Business search | `GOOGLE_PLACES_API_KEY` | — | Used by SCOUT |
| Web search | `BRAVE_SEARCH_API_KEY` | — | Used by ORACLE and SCOUT |
| Gmail, Calendar, YouTube | `GOOGLE_CLIENT_ID/SECRET` | Connect with OAuth | Google may require app verification for Gmail scopes |
| Instagram, Facebook | `META_APP_ID/SECRET`, `META_VERIFY_TOKEN` | Page access token and account id | Needs Meta app review. Use a long-lived Page token |
| WhatsApp | `META_APP_SECRET` | Token and phone number id | Free-form replies only inside 24 hours |
| LinkedIn | `LINKEDIN_CLIENT_ID/SECRET` | OAuth, then organisation id | Needs Community Management API access |
| X | `X_CLIENT_ID/SECRET` | Connect with OAuth | Posting limits depend on your plan. Tokens expire in about 2 hours and are not refreshed yet |
| Images, voice | `OPENAI_IMAGE_MODEL`, `OPENAI_TTS_MODEL`, or `FAL_API_KEY` and `FAL_IMAGE_MODEL` | — | Optional |
| Media hosting | `S3_*` and AWS credentials | — | Optional; otherwise signed links from this server (needs a public URL) |

Meta webhooks: callback `<PUBLIC_BASE_URL>/api/webhooks/meta`, verify token `META_VERIFY_TOKEN`; subscribe to
messages and comments.

Check `META_GRAPH_VERSION` and `LINKEDIN_API_VERSION` against the providers' current versions before going live.

## Going live

1. Add approved pricing and product facts under **Memory → commercial**.
2. Upload real product images and footage and approve their usage rights.
3. Run in sandbox for a few days and read what the agents propose.
4. Verify Gmail and Calendar, switch to production, keep every action on "I approve each one".
5. Move individual action types to automatic, with a daily limit, when you trust them.

**Stop all outbound** (top right) holds everything immediately.
