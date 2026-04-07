# Chief of Staff

> Local-first personal operating system with durable memory, AI planning, financial automation, and multi-agent intelligence.

A self-hosted PWA that captures voice/text input, classifies intent, stores structured notes with semantic search, and orchestrates specialized AI agents — all running on PostgreSQL + pgvector with OpenAI as primary LLM and Anthropic as fallback.

---

## Quick Start

```bash
# Prerequisites: Python 3.12+, PostgreSQL with pgvector extension

# 1. Clone and install
git clone <repo-url> && cd second_brain_2
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# 2. Configure
cp .env.example .env
# Edit .env with your API keys (see Environment section)

# 3. Database
createdb chief_of_staff
alembic upgrade head

# 4. Run
cos-serve
# → http://localhost:8000
```

---

## Pages

| Page | URL | Purpose |
|------|-----|---------|
| Chat | `/` | Voice/text input, Jarvis-style AI assistant |
| Planner | `/planner.html` | AI daily plan generation, to-do list, habits |
| Projects | `/projects.html` | Project tracking with KPI metrics, idea evaluator |
| Finance | `/finance.html` | Bank sync, expense/income tracking, budgets, insights |
| Fitness | `/fitness.html` | Workout log, health metrics |
| Graph | `/entities.html` | Knowledge graph — entities and relationships |
| Dashboard | `/dashboard.html` | Overview stats, daily/weekly AI reviews |

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│  FRONTEND — PWA (Marathon design system)                                │
│  Chat · Planner · Projects · Finance · Fitness · Graph · Dashboard      │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │ WebSocket (chat) + REST (everything else)
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  FastAPI                                                                │
│  14 route modules · async lifespan · background auto-sync (4h)          │
└────────────────────────────────┬────────────────────────────────────────┘
                                 │
    ┌────────────┬───────────────┼───────────────┬────────────┐
    ▼            ▼               ▼               ▼            ▼
┌────────┐ ┌──────────┐ ┌─────────────┐ ┌──────────┐ ┌─────────────┐
│Classify│ │Orchestrate│ │   Memory    │ │Multi-Agent│ │   Audio     │
│        │ │          │ │             │ │Orchestrator│ │             │
│4o-mini │ │  gpt-4o  │ │embed-3-small│ │router+4   │ │Whisper+TTS  │
└────────┘ └──────────┘ └─────────────┘ │  agents   │ └─────────────┘
                                        └──────────┘
    ┌────────────┬───────────────┬───────────────┬────────────┐
    ▼            ▼               ▼               ▼            ▼
┌────────┐ ┌──────────┐ ┌─────────────┐ ┌──────────┐ ┌─────────────┐
│Finance │ │Bank Sync │ │   Planner   │ │  Idea    │ │ N26 Email   │
│Insights│ │Categorize│ │             │ │Evaluator │ │  Parser     │
│        │ │          │ │             │ │          │ │             │
│4o/5.4  │ │ 4o-mini  │ │   gpt-4o   │ │5.4+Tavily│ │ Gmail API   │
└────────┘ └──────────┘ └─────────────┘ └──────────┘ └─────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────────┐
│  DATA                                                                   │
│  PostgreSQL + pgvector · Gmail API · Fintoc API · Tavily · Whisper      │
└─────────────────────────────────────────────────────────────────────────┘
```

### Chat Message Flow

```
User sends message (text or voice)
  │
  ├─ [voice] → Whisper (local) → transcribed text
  │
  ▼
Classifier (gpt-4o-mini, fallback: claude-haiku)
  │  Returns: action, category, confidence, extracted {title, description, ...}
  │
  ├─ action: "store" → MemoryService creates Note with embeddings
  │     Uses extracted title/description from classifier (not raw text)
  │
  ├─ action: "query" → Multi-Agent Orchestrator routes to specialist
  │     Router (gpt-4o-mini) → Financial / Productivity / Health / Strategy agent (gpt-4o)
  │
  └─ action: "chat" → direct to Orchestrator
  │
  ▼
Orchestrator (gpt-4o, fallback: claude-sonnet)
  │  Context: intent + last 20 conversation turns + semantic memory matches
  │
  ▼
Response → WebSocket → PWA (text + optional TTS audio)
```

### Hexagonal Architecture

```
src/chief_of_staff/
├── domain/
│   ├── models/       # Dataclasses: Note, Intent, BankTransaction, etc.
│   ├── ports/        # Protocols: LLM, Embeddings, BankProvider, UnitOfWork
│   └── services/     # Business logic: Classifier, Orchestrator, Memory,
│                     #   BankSync, Planner, IdeaEvaluator, FinanceInsights
├── infra/
│   ├── llm/          # OpenAI + Anthropic adapters with FallbackLLM
│   ├── banking/      # Fintoc, N26 CSV, N26 Email (Gmail), GmailClient
│   ├── database/     # SQLAlchemy ORM, repositories, migrations
│   ├── audio/        # Whisper transcriber, OpenAI TTS
│   ├── search/       # Tavily web search adapter
│   └── storage/      # Local filesystem for audio files
├── apps/
│   └── api/
│       ├── main.py   # FastAPI app factory, lifespan, service wiring
│       └── routes/   # 14 route modules
└── static/           # 7 PWA pages + Marathon CSS design system
```

**Key principle:** `domain/` never imports `infra/`. All external dependencies flow through ports (protocols).

---

## LLM Models & Costs

### Models in Use

| Model | Provider | Role | Cost/1M tokens |
|-------|----------|------|----------------|
| gpt-4o-mini | OpenAI | Classification, orchestration, routing, categorization, planner | $0.15 in / $0.60 out |
| gpt-4o | OpenAI | Multi-agent specialists, finance insights (quick) | $2.50 in / $10 out |
| gpt-5.4 | OpenAI | Deep finance analysis, idea evaluation | $10 in / $30 out |
| text-embedding-3-small | OpenAI | Semantic memory (1536 dims) | $0.02 / 1M tokens |
| claude-haiku-4-5 | Anthropic | Classifier fallback | Fallback only |
| claude-sonnet-4-6 | Anthropic | Orchestrator fallback | Fallback only |
| Whisper (base) | Local | Speech-to-text (CPU, int8) | Free |
| tts-1 (alloy) | OpenAI | Text-to-speech | $15 / 1M chars |

### Cost per User Action

| Action | Models Used | ~Cost |
|--------|------------|-------|
| Send a chat message | 4o-mini x2 + embedding | $0.003 |
| Ask a finance question (quick) | gpt-4o x2 (SQL + interpret) | $0.02 |
| Ask a finance question (deep) | gpt-5.4 x2 | $0.16 |
| Generate daily plan | gpt-4o | $0.02 |
| Evaluate an idea | gpt-5.4 + Tavily search | $0.15 |
| Bank sync (per transaction) | gpt-4o-mini (categorizer) | $0.001 |
| Voice message (transcribe + respond) | Whisper (free) + 4o-mini + TTS | $0.012 |

### Voice Pipeline (current)

```
User speaks into microphone
  │
  │  ① RECORD (user controls start/stop)
  │
  ▼
┌─────────────────────────────────────┐
│  Whisper base (local, CPU, int8)    │  ~1.0s for 5s audio
│  faster-whisper · no API cost       │  
└──────────────┬──────────────────────┘
               │ transcript text
               ▼
┌─────────────────────────────────────┐
│  Classifier (gpt-4o-mini)           │  ~0.3s  ·  $0.001
│  intent + extracted fields          │
└──────────────┬──────────────────────┘
               │ intent
               ▼
┌─────────────────────────────────────┐
│  Orchestrator (gpt-4o-mini)         │  ~0.3s  ·  $0.001
│  context: intent + history + memory │
│  (queries route to Multi-Agent/4o)  │
└──────────────┬──────────────────────┘
               │ response text
               ▼
┌─────────────────────────────────────┐
│  TTS-1 (OpenAI, alloy voice)       │  ~0.8s  ·  $0.010
│  full audio generated then sent     │
└──────────────┬──────────────────────┘
               │ audio bytes
               ▼
         Speaker plays

  Total latency: ~2.5-3.5s  ·  Total cost: ~$0.012/exchange
```

### Service → Model Map

```
Classifier           → gpt-4o-mini     (fallback: claude-haiku)
Orchestrator          → gpt-4o-mini     (fallback: claude-sonnet)
Memory / Embeddings   → text-embedding-3-small
Multi-Agent Router    → gpt-4o-mini
Multi-Agent Agents    → gpt-4o          (financial, productivity, health, strategy)
Finance Insights      → gpt-4o (quick)  / gpt-5.4 (deep)
Bank Sync Categorizer → gpt-4o-mini     (merchant rules cache skips LLM)
Planner               → gpt-4o-mini
Idea Evaluator        → gpt-5.4 + Tavily web search
Audio                 → Whisper base (local) + OpenAI TTS-1
```

---

## Database

PostgreSQL with pgvector extension. 14 migrations, 27 tables.

### Key Tables

| Table | Purpose |
|-------|---------|
| `notes` | Universal storage: ideas, tasks, expenses, journals, references |
| `embeddings` | pgvector 1536-dim with HNSW index for semantic search |
| `tasks` | To-do items with domain, priority, due dates |
| `expenses` / `incomes` | Financial records materialized from bank transactions |
| `bank_accounts` | Connected banks (Fintoc, N26 email, CSV manual) |
| `bank_transactions` | Raw transactions with LLM categorization + approval flow |
| `merchant_rules` | Learned merchant→category mappings (skips LLM on repeat) |
| `budget_targets` | Monthly spending limits per category |
| `debts` / `investments` | Financial tracking with auto-payment matching |
| `habits` / `habit_completions` | Recurring habits with streak tracking |
| `daily_plans` / `daily_plan_items` | AI-generated daily schedules |
| `idea_evaluations` | GPT-5.4 market analysis results per idea |
| `conversations` / `conversation_messages` | Chat history with auto-titling |
| `projects` / `project_metrics_*` | Project tracking with KPI snapshots |
| `health_metrics` | Weight, sleep, energy, resting HR, body fat |
| `workouts` | Exercise logging |
| `entities` / `entity_relations` | Knowledge graph extracted from notes |

---

## Banking

Three providers, one interface (`BankProvider` protocol):

| Provider | Adapter | How it works |
|----------|---------|-------------|
| **Fintoc** | `infra/banking/fintoc.py` | Chilean banks (Banco de Chile, Itau) via REST API |
| **N26 Email** | `infra/banking/n26_email.py` | Parses noreply@n26.com emails via Gmail API |
| **CSV Manual** | `infra/banking/n26_csv.py` | Upload N26 CSV exports |

**Sync flow:** Provider fetches transactions → dedup by `(account_id, external_id)` → LLM categorizer (or merchant rule cache) → stored as `pending_review` → user approves → materialized as Expense/Income.

**Auto-sync:** Background task syncs all non-CSV accounts every 4 hours.

---

## Environment Variables

```bash
# Required
DATABASE_URL=postgresql+asyncpg://chief:chief@localhost:5432/chief_of_staff
OPENAI_API_KEY=sk-...

# Recommended
ANTHROPIC_API_KEY=sk-ant-...     # LLM fallback
TAVILY_API_KEY=tvly-...          # Idea evaluation web search

# Banking (optional)
FINTOC_API_KEY=sk_live_...       # Chilean banks
GMAIL_CLIENT_ID=...              # N26 email parser
GMAIL_CLIENT_SECRET=...
GMAIL_REFRESH_TOKEN=...

# Audio (optional)
AUDIO_STORAGE_PATH=./data/audio

# Server
API_HOST=0.0.0.0
API_PORT=8000
LOG_LEVEL=INFO
LOG_FORMAT=console
```

---

## API Routes

14 route modules under `/api/`:

| Module | Prefix | Key Endpoints |
|--------|--------|---------------|
| `health` | `/api/health` | Readiness check |
| `chat` | `/api/chat` | WebSocket for real-time chat |
| `conversations` | `/api/conversations` | CRUD for chat history |
| `notes` | `/api/notes` | List, archive, delete notes |
| `tasks` | `/api/tasks` | CRUD for to-do items |
| `ideas` | `/api/ideas` | CRUD + AI evaluation |
| `planner` | `/api/planner` | AI daily plan generation, habits |
| `projects` | `/api/projects` | Projects, features, KPI metrics |
| `banking` | `/api/banking` | Bank accounts, transactions, sync, approve/reject |
| `expenses` | `/api/expenses` | Expense queries |
| `finance` | `/api/finance` | Debts, investments, summaries |
| `fitness` | `/api/fitness` | Workouts, health metrics, habit streaks |
| `entities` | `/api/entities` | Knowledge graph queries |
| `reviews` | `/api/reviews` | AI-generated daily/weekly summaries |

---

## Design System

Marathon-inspired dark tactical HUD aesthetic. Two shared CSS files:

- `marathon-tokens.css` — Design tokens (colors, spacing, typography, radii)
- `marathon-components.css` — Reusable components (panels, badges, buttons, modals, nav, inputs)

### Module Pattern

Each page section is labeled with a `MOD::` identifier:

```
MOD::PLANNER     — AI daily plan
MOD::TO-DO       — Manual to-do list
MOD::HABITS      — Recurring habits
MOD::PROJECTS    — Active projects
MOD::IDEAS       — Idea capture + evaluation
MOD::BANKING     — Connected bank accounts
MOD::PENDING     — Transactions awaiting review
MOD::EXPENSES    — Expense breakdown by category
MOD::INCOMES     — Income breakdown by category
MOD::DEBTS       — Debt tracking
MOD::HEALTH      — Health metrics
MOD::FITNESS     — Workout log
```

---

## Development

```bash
# Run tests
pytest

# Lint
ruff check src/

# Type check
mypy src/chief_of_staff/

# New migration
alembic revision --autogenerate -m "description"
alembic upgrade head
```

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Language | Python 3.12 |
| Framework | FastAPI + Uvicorn |
| Database | PostgreSQL + pgvector + SQLAlchemy (async) |
| Migrations | Alembic |
| LLM (primary) | OpenAI (gpt-4o-mini, gpt-4o, gpt-5.4) |
| LLM (fallback) | Anthropic (Haiku, Sonnet) |
| Embeddings | text-embedding-3-small (1536 dims) |
| Transcription | faster-whisper (local, CPU) |
| TTS | OpenAI tts-1 |
| Web Search | Tavily |
| Banking (Chile) | Fintoc |
| Banking (N26) | Gmail API email parser |
| Frontend | Vanilla HTML/JS + Marathon CSS design system |
| Architecture | Hexagonal (ports & adapters) |
