# NEXUS Creator AI

**Turn ideas into ready-to-publish short videos with AI.**

NEXUS Creator AI is a web platform for researching content opportunities and producing vertical videos for TikTok and YouTube Shorts.

## Product goals

- Discover rising topics and content opportunities by niche and target market.
- Generate video concepts, hooks, scripts, captions, and calls to action.
- Create or import visual assets and generate voiceovers.
- Render vertical videos (9:16) with subtitles using FFmpeg.
- Export finished MP4 files and prepare platform-specific publishing.
- Track projects, generation jobs, usage, and subscription status.

## Plans

| Plan | Price | Access |
|---|---:|---|
| Free trial | $0 | First 3 days after registration |
| Monthly | $20/month | Paid subscription |
| Yearly | $199/year | Save $41 compared with $240/year |

The platform owner has permanent complimentary access. Owner access must be granted by a server-side allowlist (never by a user-editable role field).

## Planned stack

- Backend: Python, FastAPI, SQLAlchemy
- Database: PostgreSQL in production; SQLite for local development
- Frontend: responsive web application
- Video rendering: FFmpeg
- AI integrations: provider adapters configured through environment variables
- Deployment: Docker-compatible hosting

## Development status

This repository is the starting point for the MVP. Integrations that require external credentials (AI generation, payments, storage, and social publishing) must be configured and verified before they are represented as live features.

## Local development

1. Copy `.env.example` to `.env`.
2. Install Python dependencies: `pip install -r requirements.txt`.
3. Start the API: `uvicorn backend.app.main:app --reload`.
4. Open `http://localhost:8000`.

See [docs/ROADMAP.md](docs/ROADMAP.md) for implementation milestones.
