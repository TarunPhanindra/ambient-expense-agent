# Ambient Expense Agent 🤖💸

An event-driven, human-in-the-loop AI agent that automatically approves low-value expense claims and escalates high-value ones to a human manager — built on **ADK 2.0** and deployed to **Google Cloud Vertex AI Agent Runtime**, using **Google Antigravity IDE**.

> Built while completing Kaggle's 5-Day AI Agents course. I directed this build in plain English through Antigravity's agent-first workflow — describing intent, and letting Antigravity scaffold, implement, test, and deploy the system.

---

## 🧠 What it does

1. An expense claim (free text, e.g. `"claim: $45 for lunch"`) is parsed by a `parser_agent` (Gemini-powered `LlmAgent`) into a structured `ExpenseInput` schema.
2. A routing node evaluates the amount:
   - **< $100** → `auto_approve` node approves instantly.
   - **≥ $100** → `review_agent` node pauses execution (`RequestInput`, interrupt ID `"decision"`) and waits for a human decision.
3. A standalone **Manager Dashboard** (FastAPI, deployed on Cloud Run) polls pending sessions via Vertex AI Session Service, shows them in a glassmorphic UI, and lets a manager Approve/Reject.
4. On decision, the dashboard resumes the paused agent by calling the reasoning engine's `:streamQuery` endpoint directly.
5. For production, expense events instead arrive via a **Pub/Sub push subscription** straight into the deployed agent's `:query` endpoint — fully event-driven, no polling needed on ingestion.

---

## 🏗️ Architecture

```
External Finance System / Email
        │  publishes JSON
        ▼
 Pub/Sub Topic (expense-reports)
        │  push subscription (no wrapper)
        ▼
┌─────────────────────────────────────────┐
│     Vertex AI Agent Runtime               │
│                                           │
│   parser_agent (Gemini LlmAgent)          │
│                │                         │
│         Amount >= $100?                  │
│         /                    \           │
│      < $100                >= $100       │
│        │                      │          │
│  auto_approve         review_agent        │
│  (Instant)            (RequestInput)      │
│                          │                │
│                    Persist State          │
│                          ▼                │
│              Vertex AI Session Service    │
└─────────────────────────────────────────┘
        ▲                       │
        │ POST /api/action      │ GET /api/pending
        │ (Resume Session)      │ (Query Sessions)
        │                       ▼
        └──────── Manager Dashboard ────────
                 (Cloud Run / FastAPI)
                          │
                          ▼
                Human Manager (Browser)
```

---

## 🧰 Tech Stack

| Layer                  | Technology |
|-------------------------|------------|
| Agent framework          | ADK 2.0 (`LlmAgent`, graph workflow, `RequestInput` interrupts) |
| Parsing model            | Gemini (via `parser_agent`) |
| IDE / build workflow     | Google Antigravity |
| Agent hosting            | Vertex AI Agent Runtime (Reasoning Engine) |
| Session persistence      | Vertex AI Session Service |
| Messaging / event bus    | Google Cloud Pub/Sub (+ dead-letter topic) |
| Manager dashboard        | FastAPI, deployed on Cloud Run |
| Dependency management    | `uv` (locked via `uv.lock`) |
| Deployment CLI           | `agents-cli` |

---

## 📁 Project Structure

```
ambient-expense-agent/
├── agent/                       # Core agent (formerly "expense-agent")
│   ├── app/
│   │   └── agent.py             # Graph: parser_agent → route_expense → auto_approve / review_agent
│   ├── verify_hitl.py           # Programmatic HITL pause/resume test (InMemoryRunner)
│   ├── deployment/
│   │   └── terraform/           # IaC: IAM, APIs, storage, telemetry
│   ├── uv.lock
│   └── agents-cli-manifest.yaml  # (gitignored — contains project-specific config)
├── dashboard/                    # Manager Dashboard (formerly "submission_frontend")
│   ├── main.py                   # FastAPI app: /, /api/pending, /api/action/{session_id}
│   └── ...
├── .gitignore
└── README.md
```

---

## 🚀 Setup & Deployment

### Prerequisites
- Google Cloud project with billing enabled
- `gcloud` CLI authenticated
- `uv` installed
- `agents-cli` installed
- Google Antigravity IDE (optional, but used to build this)

### 1. Clone and install
```bash
git clone https://github.com/<your-username>/ambient-expense-agent.git
cd ambient-expense-agent/agent
uv sync
```

### 2. Run locally
```bash
agents-cli run 'claim: $45 for team lunch'
```
Expected: instant auto-approval for amounts under $100.

### 3. Test the human-in-the-loop flow
```bash
uv run python verify_hitl.py
```
This sends a $120 claim, confirms it pauses with an `adk_request_input` interrupt, then resumes it with an `approve` decision.

### 4. Deploy to Vertex AI Agent Runtime
```bash
agents-cli scaffold enhance --target agent_runtime
agents-cli deploy --dry-run   # validate first
agents-cli deploy
```
This provisions the Reasoning Engine and gives you a resource ID like:
```
projects/<PROJECT_NUMBER>/locations/<REGION>/reasoningEngines/<ENGINE_ID>
```

### 5. Deploy the Manager Dashboard
```bash
cd ../dashboard
gcloud run deploy expense-manager-dashboard --source . --region <REGION>
```
Grant the Cloud Run service account `roles/aiplatform.user` so it can query/resume Agent Runtime sessions.

### 6. Wire up the Pub/Sub event pipeline
```bash
gcloud pubsub topics create expense-reports
gcloud pubsub topics create expense-reports-dead-letter

gcloud pubsub subscriptions create expense-reports-push \
  --topic=expense-reports \
  --push-endpoint="https://<REGION>-aiplatform.googleapis.com/v1/projects/<PROJECT_NUMBER>/locations/<REGION>/reasoningEngines/<ENGINE_ID>:query" \
  --push-no-wrapper \
  --ack-deadline=600 \
  --dead-letter-topic=expense-reports-dead-letter \
  --max-delivery-attempts=5
```

### 7. Test end-to-end
```bash
gcloud pubsub topics publish expense-reports \
  --message='{"amount": 150, "description": "client dinner"}'
```
Check the Manager Dashboard's `/api/pending` — the $150 claim should appear awaiting approval.

---

## 💡 What I learned

- The difference between a chatbot and a true **agent**: the ability to pause mid-execution, persist state, and resume based on external human input.
- How to design an **event-driven pipeline** with Pub/Sub (including dead-letter handling for failed deliveries) instead of polling.
- Real IAM plumbing for agent-to-agent and human-to-agent auth: service accounts, `roles/aiplatform.user`, `roles/iam.serviceAccountTokenCreator` for push auth.
- Working with an **agentic IDE (Antigravity)**: directing intent in plain English and having the implementation, testing, and deployment happen through that direction — a genuinely different way of building software than writing every line by hand.
- I also tested the agent against a simulated prompt-injection attempt (a high-value claim trying to talk itself into auto-approval) and verified it correctly routed to human review instead of bypassing the check.

---

## 🎓 Credits

Built while completing Kaggle's **5-Day AI Agents** course, following Google's official codelabs:
- [Deploying the Expense Agent to Agent Runtime on Google Cloud](https://codelabs.developers.google.com/enterprise-cloud-scale-deploying-the-expense-agent-to-agent-runtime-on-google-cloud)
- [Vibe-coding a Frontend with Antigravity](https://codelabs.developers.google.com/vibecode-frontend-with-antigravity)

---

## 🧹 Cost Cleanup

To avoid ongoing charges after testing, delete resources in this order:

```bash
# Delete the Cloud Run dashboard
gcloud run services delete expense-manager-dashboard --region <REGION>

# Delete the Pub/Sub subscription and topics
gcloud pubsub subscriptions delete expense-reports-push
gcloud pubsub topics delete expense-reports
gcloud pubsub topics delete expense-reports-dead-letter

# Delete the Agent Runtime deployment (reasoning engine)
agents-cli teardown   # or via Cloud Console: Vertex AI > Agent Engines > Delete
```

Simplest option if you're fully done experimenting: delete the entire GCP project under **IAM & Admin → Settings → Shut down project** — guarantees zero further charges.
