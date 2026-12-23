# 🛡️ Red Flag Detector

> **"Before you tap, check the trap."**

Multi-agent AI for WhatsApp-based digital fraud detection and response.

📄 **Presentation (PDF):** [Red_flag_detector_final.pdf](Red_flag_detector_final.pdf)

---

## 🚨 Problem: Digital Fraud Is Everywhere

One convincing WhatsApp message is enough:

- Fake electricity disconnection alerts
- Fake KYC and bank account warnings
- UPI refund and payment scams
- Fake job offers and task scams
- Digital arrest and deepfake calls

**Real example (March 10, 2024):** a 99-year-old Mumbai resident lost ₹2.78 lakh after falling for a fake electricity bill scam.

**India's cyber fraud crisis (2024)**

- 💸 **₹22,845 crore** lost
- 📊 **36.37 lakh** financial fraud incidents reported

Children, parents, grandparents and first-time smartphone users often fall for scams because they aren't familiar with digital threats.

---

## 🛡️ Our Solution

| # | Feature | What it does |
|---|---|---|
| 01 | 💬 **Multilingual Text & Voice Assistance** | Text or voice assistance in 6 languages. |
| 02 | 🔍 **Multi-Agent Scam Intelligence** | Analyses messages, links and numbers to detect threats and assess risk. |
| 03 | 📡 **Cyber Threat Intelligence** | Matches threats against scam reports and official advisories. |
| 04 | 🚨 **Automatic Panic Mode** | Detects fraud emergencies and provides immediate protective steps. |
| 05 | 📋 **Smart Case Creation & Tracking** | Collects incident details, prepares complaint drafts and generates case IDs. |
| 06 | 🖥️ **Human Support Dashboard** | View, claim, investigate, update and resolve reported cases. |
| 07 | 🔔 **Automated Notifications & Follow-ups** | WhatsApp updates on case progress, with scheduled follow-ups. |
| 08 | 🙋 **Smart Human Handoff** | Type "human" to connect with a real support agent. |

---

## 🔍 Agent 1: Intelligent Triage

- **Normalize & extract:** cleans text, masks sensitive data, detects links, numbers and intent clues.
- **Detect emergencies:** 136 multilingual rules identify fraud actions, while filtering out negations and hypotheticals.
- **Understand context:** checks the previous 8 chat turns, corrections and language.
- **Hybrid AI:** combines rules + Gemini with confidence checks and a deterministic fallback.
- **Classify & route:** assigns intent, urgency and destination.

**Routes:** Recover → Agent 3 · Verify → Agent 2 · Learn → Info

**Output:** intent · urgency · signals · language · route · confidence

---

## 📡 Agent 2: Investigation & Risk

### Intelligence pipeline (collect → process → store → track, every 6 hours)

1. **7 intelligence collectors:** I4C · PIB · CERT-In · RBI · The Hacker News · BleepingComputer · Krebs on Security. They fetch reports, alerts, metadata and article details.
2. **Collector & processing layer:** `http.py` · `i4c.py` · `certin.py` · `feeds.py` · `base.py` · `registry.py` · `parsing.py` · `normalization.py`. This layer cleans and normalizes text, removes duplicates by fingerprint, extracts keywords and redacts personal data.
3. **Ingestion pipeline (`pipeline.py`):** deduplicate → filter → extract → store indicators → generate embeddings → save. It uses `extraction.py` (Gemini + multilingual rules) and `embeddings.py` (384-dimensional multilingual embeddings).
4. **Scam intelligence database:** reports · sources · indicators · categories · tactics · embeddings · user reports · campaigns · logs · trends.
5. **Campaign tracking & trend detection:** `clustering.py` · `campaign_tracker.py` · `trend_detector.py`. These cluster similar reports, track reporters, link official confirmations, merge campaigns, and detect emerging, active and declining scams.

### Investigation flow

1. **Input:** the user's message + Agent 1's triage output.
2. **Investigator:** extracts indicators and scam tactics.
3. **4-way intelligence search:** exact indicators · keywords · semantic similarity · category + shared tactics.
4. **Python risk analyzer:** combines evidence, tactics, patterns, links and reported harm.
5. **Agent 2 output:** verdict · risk score · confidence · category · evidence & match reasons · safety advice · escalation level.

---

## 🚨 Agent 3: Conversation Controller

Manages conversations, incidents and support actions.

1. **Intelligent conversation control:** classifies each message into one of 11 routes using chat history and pending questions, and runs Agents 1 and 2 only when needed.
2. **Rule-based action selection:**
   - **Normal:** contextual replies with risk warnings.
   - **Panic:** starts only for new, confirmed harm signals from Agent 1.
   - **Handoff:** connects users to human support.
3. **Safe AI responses:** Python decides the verdict and Gemini explains the evidence. Invalid AI replies trigger safe template fallbacks.
4. **Adaptive Panic Mode:** emergency steps based on the user's signals, with details prefilled automatically. It remembers answers and handles new suspicious messages within the active incident. It collects 9 core fields + case-specific details, one question at a time.
5. **Complaint & case management:** generates evidence-based complaint drafts. The user reviews them (confirm / change / cancel). One prioritised support case is created per conversation.

---

## 🔀 Why LangGraph?

1. **Conditional edges (fewer calls):** Agents 1 and 2 run only when needed.
2. **Branches (clear safety paths):** three separate paths: Normal Response · Panic Mode · Human Handoff.
3. **Loop (re-check new evidence):** if a new link, phone number or UPI ID appears, the graph can send the message back to Agent 2 for investigation.
4. **Graph state (shared results):** each step updates masked results, such as `route = emergency_report` · `signal = otp_disclosed` · `action = panic_mode`.
5. **Graph context (runtime workspace):** holds the current message, agents, database access, user memory and working values (reply, language, decisions). All graph steps use it.
6. **Checkpoints (execution history):** one thread per user (`thread_id` = hashed user ID). Records executed steps, route, action and the masked reply.

```
Incoming message → Load conversation → Agent 3 · Conversation manager
   → Needs fresh analysis?
        Yes → Agent 1 · Triage → Agent 2 · Investigation → Save findings
        No  → Reuse saved findings
   → Agent 3 · Decide action
        Normal response → Respond (Gemini reply + check_reply) → Case open? → Create / update support case
        Panic Mode      → Incident collector (9 fields, complaint) → Create / update support case
        Human handoff   → Create / update support case
        New suspicious evidence (max once) → back to Agent 2
   → Save state → Reply
```

**API gateway:** the single public entry point. It secures the internal APIs and converts Kipps requests into a standard `Agent3Input`, which keeps the agents channel-independent.

**ngrok:** provides a temporary public HTTPS tunnel to our local gateway for Kipps. In production it is replaced by a deployed server.

---

## 🧰 Tech Stack

| Technology | Used for |
|---|---|
| Python + FastAPI | Backend + APIs |
| Pydantic | Data validation |
| LangGraph | Agent 3 flow |
| Google Gemini | AI: triage, scam check, replies |
| Multilingual-E5 embeddings | Search by meaning |
| PostgreSQL + pgvector | Database + vector search |
| Redis + Celery | Cache + background jobs |
| Kipps.AI | WhatsApp channel |
| n8n + Meta WhatsApp API | Notifications + follow-ups |
| ngrok | Temporary public URL |
| Starlette + HTML/JS | Support dashboard |
| Docker Compose | Deployment |

### Developer experience

One file, `docker-compose.yml`, defines every service, how it is built and how the services connect. One command starts them all.

We have 9 services: database, cache, API, worker, scheduler, dashboard, n8n, speech and initialization. Installing and starting each one manually on every laptop is slow and error-prone. Docker Compose builds and starts every service with the same versions and settings on every developer machine.

```bash
docker compose up --build
```

### Redis + Celery

The API puts slow jobs in a Redis queue and replies immediately. A separate Celery worker picks them up, which keeps chat fast and the API unblocked (`--concurrency=2`).

1. **Redis for chat:**
   - Keeps a fast copy of recent chat history.
   - Checks the Redis version against the DB message count, and rebuilds the cache if they don't match.
   - If Redis is down, history is read directly from PostgreSQL.
2. **Collectors (Celery + Redis):**
   - **Celery beat** adds an intelligence collection job every 6 hours.
   - The **Celery worker** picks up the job and runs the collectors and the ingestion pipeline.
   - A **Redis lock** ensures only one collection cycle runs at a time.

**Why Celery?** Collection takes minutes (web requests, Gemini, embeddings). Running it inside the API would delay chat replies.

---

## ✨ Features

### 🖥️ Support Dashboard

- **Overview:** shows new, critical, ongoing and resolved cases.
- **Case list:** filter cases by status, priority and scam type.
- **Case details:** view chat history, scam analysis and complaint details.
- **Actions:** claim cases, assign agents, update status, add notes and message users on WhatsApp.

Tech stack: HTML · CSS · JavaScript · Starlette · FastAPI

### 🎙️ Voice Support (speech to text)

- **Audio input:** voice notes up to 5 MB.
- **Speech-to-text:** local faster-whisper converts audio without any cloud upload.
- **Languages:** English, Hindi, Marathi, Tamil and Bengali.
- **Confirmation:** the user reviews the transcript before it is sent through Agent 1 → 2 → 3.

### 🌐 Multilingual Support (6 languages)

English · Hinglish · Hindi · Marathi · Tamil · Bengali

- **Language detection:** pure-Python Unicode script detection plus Hinglish word detection.
- **Understanding:** 136 emergency rules, multilingual keywords, Gemini and semantic search.
- **Localized responses:** replies, Panic Mode, emergency steps and notifications in all 6 languages.
- **Language consistency:** follows the user's preference and ignores inputs that don't reveal a language.

### 🔔 Notifications & Follow-ups

- **Message templates:** ready-made messages for case creation, assignment, replies, status changes, resolution and reminders.
- **Notification queue:** events are saved in the database, and n8n checks for pending messages every minute.
- **WhatsApp delivery:** uses a protected API and the Kipps `rfd_contact` code to identify users without storing phone numbers.
- **Smart follow-ups:** every 15 minutes, a relevant question is selected based on the case.
- **Response tracking:** user replies update the follow-up status in the database.
- **WhatsApp integration:** Meta WhatsApp Cloud API, the official business messaging API.

---

## 🏗️ Architecture

```
User (WhatsApp) → Kipps.AI → ngrok → Gateway (only public door) → Agent 3 (LangGraph controller)
                                                                     ├─ Agent 1 (triage)
                                                                     ├─ Agent 2 (scam check) → Scam intel library ← Govt & news alerts (every 6 h)
                                                                     └─ save → Database (chats · cases · intel)
Database ↔ Support dashboard (human team, via API)
Database → n8n (notifications · follow-ups) → WhatsApp updates → User
(The reply goes back the same way: Gateway → ngrok → Kipps → User)
```

---

## 📱 Kipps.AI: WhatsApp Integration

**Flow:** WhatsApp → Kipps → ngrok → Gateway (`/api/v1/kipps`)

| Variable | Meaning |
|---|---|
| `message` | Incoming text input from the user |
| `backend_reply` | Agent response sent to WhatsApp |
| `session_id` | Maintains the conversation context (conversation ID) |
| `rfd_contact` | Hashed contact code for case updates via n8n |

**Kipps flow:** Conversation Start → Text Input → Condition (message contains "human"?)
- **True** → Human Handoff
- **False** → API / Webhook (POST to the gateway) → Update Contact (`rfd_contact`) → back to Text Input

### 🙋 Human Handoff

In Kipps, a message containing **"human"** transfers the chat to a live agent, and the bot stops.

---

## ⚠️ Challenges Faced

### 1. Latency: Kipps' 10-second timeout

**Challenge:** Kipps waits only 10 seconds for our webhook reply, and three agents + Gemini took up to 8.7 seconds.

**Solution:**
- Set a 7.5-second Gemini limit with rule-based fallbacks.
- Called Agent 3 directly from the gateway (no extra HTTP call).
- Reused previous investigation results for follow-ups.
- Added Redis caching to avoid duplicate processing.

### 2. Limited scam intelligence

**Challenge:** only 84 of 264 reports were fraud-related, so AI similarity alone missed matches.

**Solution:** built a 5-signal hybrid search:
- Exact indicators (links, phone numbers, UPI IDs)
- Keywords and AI embeddings
- Scam type and tactics
- Source trust and freshness

---

## 🚀 Future Scope

- **Real fraud prevention:** partner with banks / NPCI to flag scam accounts and block fraudulent transactions.
- **Voice scam detection:** detect fake bank, police and KYC calls in real time.
- **Official complaint integration:** enable direct filing through authorised cybercrime APIs.
- **Image & QR analysis:** detect fake payment screenshots, QR codes and scam images.
- **Cloud deployment:** scale the infrastructure, expand intelligence sources and add more Indian languages.

---

## 🙏 Thank You

**Presented by:** Nandini Sharma

Thank you for your valuable time. Your expertise, experience and feedback would be greatly appreciated. I'd love to hear your thoughts and suggestions!
