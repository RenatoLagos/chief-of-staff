# Chief of Staff — Product Roadmap

> A local-first personal operating system that evolves from note-taker to life management AI.

## Current State (April 2026)

| Feature | Status |
|---------|--------|
| Voice/text capture via PWA | Done |
| Local transcription (faster-whisper) | Done |
| Intent classification + data extraction | Done |
| Durable memory (pgvector semantic search) | Done |
| Jarvis orchestrator (English responses, TTS) | Done |
| Specialist tables (tasks, expenses, workouts, projects) | Done |
| Dashboard with filters, archive/delete, reviews | Done |
| LLM fallback (OpenAI primary, Anthropic secondary) | Done |

---

## Phase 1: AI Daily Planner (Kanban)

**Goal**: Every morning, an AI agent generates your optimized daily plan.

### What it does
- Collects: pending tasks, overdue items, today's calendar events, recurring habits
- Calculates: time blocks, commute/prep time, realistic scheduling
- Generates: prioritized daily plan with specific time slots
- Tracks: what got done vs what didn't (carry forward to next day)

### New tables
```
habits
  id, title, frequency (daily/weekly/custom), days_of_week (jsonb),
  preferred_time, duration_minutes, category (health/work/personal),
  status (active/paused), created_at

daily_plans
  id, plan_date, generated_at, plan_json (jsonb — the full structured plan),
  completion_rate, model_used

daily_plan_items
  id, plan_id (FK), task_id (FK nullable), habit_id (FK nullable),
  title, time_start, time_end, domain (main_project/secondary/personal/health),
  status (pending/done/skipped/carried), completed_at
```

### Task domain tagging
Add `domain` field to tasks table: `main_project | secondary_project | personal | health | learning`
This enables traceability: "This week I spent 60% on main project, 20% personal, 20% learning."

### Dashboard: Kanban view
- **Today**: time-blocked cards with drag to reorder
- **This Week**: grouped by day
- **Backlog**: unscheduled tasks
- Completion stats: pie chart by domain

### API endpoints
- `POST /api/planner/generate` — generate today's plan
- `GET /api/planner/today` — get current plan
- `PATCH /api/planner/items/{id}/done` — mark item done
- `GET /api/planner/stats?range=week` — domain breakdown

### How the AI generates the plan
```
System prompt with:
- Today's date + day of week
- All pending tasks (with due dates and priorities)
- Today's habits from habits calendar
- Known events/commitments (from tasks marked as events)
- User's time preferences (wake time, work hours, commute time)
- Yesterday's incomplete items

Output: structured JSON with time-blocked items
```

---

## Phase 2: Idea Evaluator Agent

**Goal**: Every idea gets professionally evaluated before becoming a project.

### What it does
- Takes any idea note and runs it through a market evaluator prompt
- Produces structured scores and analysis
- Stores evaluation alongside the idea

### New tables
```
idea_evaluations
  id, note_id (FK to notes where note_type='idea'),
  idea_type (app/service/content/product/physical/other),
  difficulty_score (1-10),
  market_potential (low/medium/high/very_high),
  estimated_revenue (text description),
  competition_level (none/low/medium/high/saturated),
  time_to_mvp (text — "2 weeks", "3 months"),
  target_audience (text),
  strengths (jsonb array),
  risks (jsonb array),
  verdict (pursue/park/pivot/kill),
  full_analysis (text — the complete LLM evaluation),
  model_used, created_at
```

### Evaluator prompt strategy
Two-pass approach:
1. **Classifier** already tagged it as "idea" with basic extraction
2. **Evaluator agent** (Sonnet/GPT-4o) runs a deep analysis with a market analyst persona

### Dashboard: Idea cards
- Score badges (difficulty, potential, competition)
- Verdict tag (Pursue / Park / Pivot / Kill)
- Expand to see full analysis
- Button: "Promote to Project" → creates a project from the idea

---

## Phase 3: Project Management with Metrics

**Goal**: Track projects with real business KPIs.

### What it does
- Projects are promoted from ideas or created directly
- Each project has configurable metrics (sales, MRR, users, reach, etc.)
- Track metric snapshots over time
- Connect expenses to projects

### New tables
```
project_metrics_config
  id, project_id (FK), metric_name (mrr/sales/users/reach/custom),
  metric_type (currency/count/percentage), target_value, unit

project_metric_snapshots
  id, config_id (FK), value (numeric), recorded_at, source (manual/api)

project_expenses (junction)
  id, project_id (FK), expense_id (FK)
```

### How it connects
- Ideas → evaluated → promoted to Project
- Project tracks metrics over time
- Expenses can be tagged to a project
- Tasks can be tagged to a project (via domain field)
- Weekly review includes project KPI summaries

### Dashboard: Project detail page
- KPI cards with trend arrows
- Metric history charts (sparklines)
- Connected expenses total
- Task completion rate for this project
- Decision timeline (from project notes)

---

## Phase 4: Financial Intelligence

**Goal**: Full financial visibility — expenses, debts, investments, trends.

### What it does
- Expense categorization and trends (already started)
- Debt tracking with payment schedules
- Investment portfolio tracking
- Monthly/yearly summaries with comparison

### New tables
```
debts
  id, creditor, total_amount, remaining_amount, currency,
  interest_rate, monthly_payment, due_day, status (active/paid),
  created_at, paid_at

investments
  id, name, type (stocks/crypto/real_estate/savings/other),
  initial_amount, current_value, currency, platform,
  created_at, last_updated

financial_summaries
  id, period_type (monthly/yearly), period_start, period_end,
  total_income, total_expenses, total_debt_payments,
  savings_rate, summary_json (jsonb), generated_at
```

### Future: Bank API integration
- Architecture: create a `BankPort` protocol in domain/ports
- Adapter placeholder: `infra/banking/` with interface ready
- When bank API is chosen (Plaid, Belvo for LATAM, or direct bank API), implement the adapter
- Auto-import transactions → classify as expenses

---

## Phase 5: Fitness & Health Integration

**Goal**: Track workouts, habits, and health metrics holistically.

### What it does
- Habits calendar with recurring schedule
- Workout logging (already started)
- Streak tracking and consistency metrics
- Health metrics (weight, sleep, energy — manual for now)

### New tables
```
health_metrics
  id, metric_type (weight/sleep_hours/energy_level/resting_hr),
  value (numeric), unit, recorded_at

habit_completions
  id, habit_id (FK), completed_at, notes
```

### Future: Device integration
- Architecture: create a `FitnessPort` protocol
- Adapter placeholders: `infra/fitness/garmin.py`, `infra/fitness/google_fit.py`
- When API access is set up, implement the adapter
- Auto-import: steps, calories, heart rate, sleep data

---

## Phase 6: Conversation Memory & Context

**Goal**: Jarvis remembers the conversation and can do follow-ups.

### What it does
- Store conversation turns in a session buffer
- Enable follow-up: "tell me more about that idea" → knows which idea
- Proactive suggestions: "you mentioned X three days ago, want an update?"

### Implementation
- Add `conversation_turns` table (session_id, role, content, timestamp)
- Pass last N turns as context to orchestrator
- No new tables for proactive suggestions — use existing notes + embeddings

---

## Phase 7: Notifications & Automation

**Goal**: The system proactively reaches out instead of waiting for you.

### What it does
- Background worker checks for due reminders/tasks
- Generates daily review at a configured time
- Push notifications via PWA service worker
- Overdue alerts

### Implementation
- `asyncio` background task in the server process
- PWA push via Web Push API (needs VAPID keys)
- Configurable schedules in settings

---

## Priority Order

| Phase | Impact | Effort | Suggested Sprint |
|-------|--------|--------|-----------------|
| 1. AI Daily Planner | Very High | Medium | Next |
| 2. Idea Evaluator | High | Low | After Phase 1 |
| 3. Project Metrics | High | Medium | After Phase 2 |
| 4. Financial Intelligence | Medium | Medium | After Phase 3 |
| 5. Fitness & Health | Medium | Low-Medium | After Phase 4 |
| 6. Conversation Memory | High | Low | Can parallel with any |
| 7. Notifications | Medium | Medium | After Phase 1 |

---

## Architecture Principles (carried from MVP)

- **Hexagonal**: domain never imports infra
- **Ports & adapters**: bank API, fitness API, etc. start as protocols
- **Single LLM call where possible**: classifier does extraction, evaluator does full analysis
- **Local-first**: all data in PostgreSQL, external APIs are optional adapters
- **Voice-first**: every interaction should work via voice
- **English responses**: user is practicing English
