



## 🛡 REDFLAG DETECTOR 

SCAM ALERT 

“”Before you tap, check the trap.”” Multi-Agent AI for WhatsApp-based digital fraud detection and response. 



##### 🚨 PROBLEM: DIGITAL FRAUD IS EVERYWHERE 

One convincing WhatsApp message is enough: 

- Fake electricity disconnection alerts 

- Fake KYC and bank account warnings 

- UPI refund and payment scams 

- Fake job offers and task scams 

- Digital arrest and deepfake calls 



Real Example (March 10, 2024): A 99-year-old Mumbai resident lost ₹2.78 lakh after falling for a fake electricity bill scam. 

India's Cyber Fraud Crisis (2024) 

- 💸 ₹22,845 crore lost 

- 📊 36.37 lakh financial fraud incidents reported 



Children, parents, grandparents and first-time smartphone users often fall for scams because they aren't familiar with digital threats. 

##### 🛡 OUR SOLUTION 

💬 Multilingual Text & Voice Assistance 01 

Text or voice assistance in 6 languages. 

- 🔍 Multi-Agent Scam Intelligence 

02 Analyses messages, links and numbers to detect threats and assess risk. 

- 📡 Cyber Threat Intelligenc Matches threats against scam reports and official advisories. 

03 

🚨 Automatic Panic Mode Detects fraud emergencies and 04 provides immediate protective steps. 



















📋 Smart Case Creation & Tracking 05 Collects incident details, prepares complaint drafts and generates case IDs. 

- 🖥 Human Support Dashboard 

- 06 View, claim, investigate, update and resolve reported cases. 

   - 🔔 Automated Notifications & Follow-ups WhatsApp updates on case progress, with scheduled follow-ups. 

07 

🙋 Smart Human Handoff 08 Type "human" to connect with a real support agent. 



###### 🔍 AGENT 1 — INTELLIGENT TRIAGE 

NORMALIZE & EXTRACT — CLEANS TEXT, MASKS SENSITIVE DATA, DETECTS LINKS, NUMBERS AND INTENT CLUES. 

DETECT EMERGENCIES — 136 MULTILINGUAL RULES IDENTIFY FRAUD ACTIONS WHILE FILTERING NEGATIONS AND HYPOTHETICALS. 

- UNDERSTAND CONTEXT — CHECKS PREVIOUS 8 CHAT TURNS, CORRECTIONS AND LANGUAGE. 

- HYBRID AI — COMBINES RULES + GEMINI WITH CONFIDENCE CHECKS AND DETERMINISTIC FALLBACK. CLASSIFY & ROUTE — ASSIGNS INTENT, URGENCY AND DESTINATION. 



<!-- Start of picture text -->
RECOVER → AGENT 3 VERIFY → AGENT 2 LEARN → INFO<br><!-- End of picture text -->



OUTPUT: INTENT · URGENCY · SIGNALS · LANGUAGE · ROUTE · CONFIDENCE 

###### 🚨 AGENT 3 — CONVERSATION CONTROLLER 



MANAGES CONVERSATIONS, INCIDENTS AND SUPPORT ACTIONS. 

###### 1. INTELLIGENT CONVERSATION CONTROL 

CLASSIFIES MESSAGES INTO 11 ROUTES USING CHAT HISTORY AND PENDING QUESTIONS. 

RUNS AGENTS 1/2 ONLY WHEN NEEDED. 

###### 2. RULE-BASED ACTION SELECTION 

NORMAL: CONTEXTUAL REPLIES WITH RISK WARNINGS. PANIC: STARTS ONLY FOR NEW, CONFIRMED HARM SIGNALS FROM AGENT 1. HANDOFF: CONNECTS USERS TO HUMAN SUPPORT. 

###### 3. SAFE AI RESPONSES 

PYTHON GENERATES VERDICTS; GEMINI EXPLAINS EVIDENCE. INVALID AI REPLIES TRIGGER SAFE TEMPLATE FALLBACKS. 

###### 4. ADAPTIVE PANIC MODE 

SIGNAL-BASED EMERGENCY STEPS AND AUTOMATIC DETAIL PREFILL. REMEMBERS ANSWERS AND HANDLES NEW SUSPICIOUS MESSAGES IN THE ACTIVE INCIDENT. 

COLLECTS 9 CORE FIELDS + CASE-SPECIFIC DETAILS, ONE QUESTION AT A TIME. 

###### 5. COMPLAINT & CASE MANAGEMENT 

GENERATES EVIDENCE-BASED COMPLAINT DRAFTS. USER REVIEWS: CONFIRM / CHANGE / CANCEL. CREATES ONE PRIORITISED SUPPORT CASE PER CONVERSATION. 

📡AGENT 2 — INVESTIGATION & RISK COLLECT → PROCESS → STORE → TRACK EVERY 6 HOURS 





MESSAGE + AGENT 1 

USER MESSAGE AND TRIAGE OUTPUT 

↓ 

7 INTELLIGENCE COLLECTORS 

I4C | PIB | CERT-IN|RBI | THE HACKER NEWS|BLEEPINGCOMPUTER | KREBS ON SECURITY FETCH REPORTS, ALERTS, METADATA AND ARTICLE DETAILS. 

INVESTIGATOR EXTRACTS INDICATORS AND SCAM TACTICS 

↓ 

↓ 

###### COLLECTOR & PROCESSING LAYER 

HTTP.PY · I4C.PY · CERTIN.PY · FEEDS.PY · BASE.PY · REGISTRY.PY . PARSING.PY · NORMALIZATION.PY CLEAN AND NORMALIZE TEXT · FINGERPRINT DEDUPLICATION · EXTRACT KEYWORDS · REDACT PERSONAL DATA 

↓ 

4-WAY INTELLIGENCE SEARCH 

EXACT INDICATORS 

KEYWORDS 

SEMANTIC SIMILARITY CATEGORY + SHARED TACTIC 

INGESTION PIPELINE · PIPELINE.PY 

DEDUPLICATE → FILTER → EXTRACT → STORE INDICATORS → GENERATE EMBEDDINGS → SAVE EXTRACTION.PY · GEMINI / MULTILINGUAL RULES · EMBEDDINGS.PY 

384-DIMENSIONAL MULTILINGUAL EMBEDDINGS 

↓ 

↓ 

PYTHON RISK ANALYZER 

COMBINES EVIDENCE, TACTICS, PATTERNS, LINKS AND REPORTED HARM 

SCAM INTELLIGENCE DATABASE 

REPORTS · SOURCES · INDICATORS · CATEGORIES · TACTICS .EMBEDDINGS · USER REPORTS · CAMPAIGNS · LOGS · TRENDS 

↓ 



<!-- Start of picture text -->
AGENT 2 OUTPUT<br><!-- End of picture text -->

↓ 

CAMPAIGN TRACKING & TREND DETECTION 

CLUSTERING.PY · CAMPAIGN_TRACKER.PY · TREND_DETECTOR.PY CLUSTER SIMILAR REPORTS · TRACK REPORTERS · LINK OFFICIAL CONFIRMATIONS · MERGE CAMPAIGNS · DETECT EMERGING, ACTIVE AND DECLINING SCAMS 



<!-- Start of picture text -->
VERDICT RISK SCORE CONFIDENCE<br>CATEGORY EVIDENCE & MATCH REASONS<br>SAFETY ADVICE ESCALATION LEVEL<br><!-- End of picture text -->

###### WHY LANGGRAPH? 

1. Conditional Edges — Fewer Calls Agents 1 and 2 run only when needed. 

2. Branches — Clear Safety Paths Three separate paths: Normal Response · Panic Mode · Human Handoff 

3. Loop — Re-check New Evidence 

If a new link, phone number or UPI ID appears, the graph can send the message back to Agent 2 for investigation. 

4. Graph State — Shared Results 

Each step updates masked results, such as: route = emergency_report · signal = otp_disclosed · action = panic_mode 

5. Graph Context — Runtime Workspace 



Holds the current message, agents, database access, user memory and working values (reply, language, decisions). All graph steps use it. 

6. Checkpoints — Execution History 

- One thread per user (thread_id = hashed user ID). 

- Records executed steps, route, action and masked reply. 

API Gateway: Single public entry point that secures internal APIs and converts Kipps requests into standard Agent3Input, keeping agents channel-independent. 

Ngrok: Provides a temporary public HTTPS tunnel to our local gateway for Kipps; replaced by a deployed server in production. 



##### TECHSTACK 

PYTHON + FASTAPI – BACKEND + APIS 

PYDANTIC – DATA VALIDATION 

LANGGRAPH – AGENT 3 FLOW 

GOOGLE GEMINI – AI: TRIAGE, SCAM CHECK, REPLIES 

###### DEVELOPER EXPERIENCE 

ONE FILE, DOCKER-COMPOSE.YML, DEFINES EVERY SERVICE, HOW THEY'RE BUILT AND HOW THEY CONNECT. ONE COMMAND STARTS THEM ALL. 

WE HAVE 9 SERVICES: DATABASE, CACHE, API, WORKER, SCHEDULER, DASHBOARD, N8N, SPEECH AND INITIALIZATION. INSTALLING AND STARTING EACH MANUALLY ON EVERY LAPTOP IS SLOW AND ERRORPRONE. DOCKER COMPOSE BUILDS AND STARTS EVERY SERVICE WITH THE SAME VERSIONS AND SETTINGS ACROSS DEVELOPER MACHINES. 

###### DOCKER COMPOSE UP --BUILD 

MULTILINGUAL-E5 EMBEDDINGS – SEARCH BY MEANING 

###### REDIS + CELERY 

POSTGRESQL + PGVECTOR – DATABASE + VECTOR SEARCH 

REDIS + CELERY – CACHE + BACKGROUND JOBS 

KIPPS.AI – WHATSAPP CHANNEL 

N8N + META WHATSAPP API – NOTIFICATIONS + FOLLOW-UPS 

NGROK – TEMPORARY PUBLIC URL 

STARLETTE + HTML/JS – SUPPORT DASHBOARD 

DOCKER COMPOSE – DEPLOYMENT 

API PUTS SLOW JOBS IN A REDIS QUEUE AND REPLIES IMMEDIATELY. A SEPARATE CELERY WORKER PICKS THEM UP, KEEPING CHAT FAST AND THE API UNBLOCKED (--CONCURRENCY=2). 

###### 1. REDIS FOR CHAT 

###### 2. COLLECTORS — CELERY + REDIS 

KEEPS A FAST COPY OF RECENT CHAT HISTORY. 

CELERY BEAT: ADDS AN INTELLIGENCE COLLECTION JOB EVERY 6 HOURS. 

CHECKS REDIS VERSION AGAINST DB MESSAGE COUNT; REBUILDS THE CACHE IF THEY DON'T MATCH. 

CELERY WORKER: PICKS UP THE JOB AND RUNS THE COLLECTORS AND INGESTION PIPELINE. 

IF REDIS IS DOWN, READS HISTORY DIRECTLY FROM POSTGRESQL. 

REDIS LOCK: ENSURES ONLY ONE COLLECTION CYCLE RUNS AT A TIME. 

WHY CELERY? COLLECTION TAKES MINUTES (WEB REQUESTS, GEMINI, EMBEDDINGS). RUNNING IT INSIDE THE API WOULD DELAY CHAT REPLIES. 

##### FEATURES 

###### 🖥 Support Dashboard 



###### 🌐 Multilingual Support — 6 Languages 

English · Hinglish · Hindi · Marathi · Tamil · Bengali 

- Overview: Shows new, critical, ongoing and resolved cases. 

- Case List: Filter cases by status, priority and scam type. 

- Case Details: View chat history, scam analysis and complaint details. 

- Actions: Claim cases, assign agents, update status, add notes and message users on WhatsApp. 

- Language Detection: Pure-Python Unicode script and Hinglish word detection. 

- Understanding: 136 emergency rules, multilingual keywords, Gemini and semantic search. 

- Localized Responses: Replies, Panic Mode, emergency steps and notifications in all 6 languages. 

- Language Consistency: Follows user preference and ignores noninformative inputs. 

Tech Stack: HTML · CSS · JavaScript · Starlette · FastAPI 

###### 🔔 Notifications & Follow-ups 

- Message Templates: Ready-made messages for case creation, 

- assignment, replies, status changes, resolution and reminders. 

###### 🎙 Voice Support — Speech to Text 

- Audio Input: Voice notes up to 5 MB. 

- Speech-to-Text: Local faster-whisper converts audio without cloud upload. 

- Languages: English, Hindi, Marathi, Tamil and Bengali. 

- Confirmation: User reviews the transcript before sending it 

- through Agent 1 → 2 → 3. 

- Notification Queue: Saves events in the database; n8n checks for pending messages every minute. 

- WhatsApp Delivery: Uses a protected API and Kipps rfd_contact to identify users without storing phone numbers. 

- Smart Follow-ups: Every 15 minutes, selects a relevant question based on the case. 

- Response Tracking: User replies update the follow-up status in the database. 

- WhatsApp Integration: Meta WhatsApp Cloud API — official business messaging API. 



<!-- Start of picture text -->
Red Flag DetectorSUPPORT DESK - All cases<br>RFD-000039NEW HIGH PRIORITY PANIC MODE<br>WORKSPACE .L  1  n a . - e  1  e s +<br> Overview<br>Summary Chat () Scam check Updates to user Notes & history Actions<br>三All cases<br>At a glance CLAIM CASE<br>0 Unassigned queue<br>FRAUD TYPE Bank impersonation SUSPICIOUSRisk 48 / 100 Claim the case first, then you can update it.<br>★ My cases MONEY LOST 112,000<br>ASSIGNED TO Nobody yet STATUS- NOW NEW<br>▲ Critical ute workflow<br>In progress<br>Complaint details Draft - edited by demo.bank.mh1 Note (required to resolve, min. 5 characters)<br>DESCRIPTION Mere SBI account se Rs 12,000 kat gaye, maine OTP de diya tha<br>AMOUNT 12,000 UPDATE STATUS<br>PAYMINT METHOD<br>BANK / PROVIDER State Bank of India (SBI)  More actions Every 15 minutes Run due follow-ups<br>TRANSACTION REF. 412345678901<br>ACTING AS<br>DATE / TIME POST:http://127.0.0.1:8001/a..:<br>[DEMO] Supervisor (demi IDENTIFIERS<br>CREDENTIALS SHARED Yes (OTP)<br>ACTIONS TAKEN<br>Demo agents and teams.<br>▶ Evidence (3)<br>OUR DASHBOARD N8N WORKFLOW<br>Govt & news alerts<br>ARCHITECTURE Agent 1 Agent 2 Scam intel libraryevery 6 h<br>triage scam check matched reports<br>reply goes back the same way<br>日 on WhatsAppUser WhatsApp channelKipps.Al secure tunnelngrok only public doorGateway controller (LangGraph)Agent 3<br>save<br>Database via API Support dashboard<br>chats - cases · intel human team<br>n8n<br>WhatsApp updates case updates<br>notifications ·follow-ups<br><!-- End of picture text -->

###### 📱 Kipps.AI — WhatsApp Integration 

- Flow: WhatsApp → Kipps → ngrok → Gateway (/api/v1/kipps). 

- message: Incoming Text Input 

- backend_reply: Agent response sent to WhatsApp. 

- session_id: Maintains conversation context conversation_id 

- rfd_contact: Hashed contact code for case updates via n8n. 



<!-- Start of picture text -->
Condition 白<br>message contains human<br>True<br>False<br>Human Handoff<br>Text Input<br>sharmanandini3006@gmail.c...<br>{{backend_reply]}<br>Owner<br>{message}<br>API / Webhook<br>POST<br>https://skier-vice-exclusive.ngrokf.<br>Conversation Start Saves 3 variables<br>Normal message<br>entry point of the flow<br>Update Contact<br>rfd_contact - ({(rfd_contact}}<br><!-- End of picture text -->

###### Human Handoff 

- Kipps: containes "human" transfers chat to a live agent; bot stops. 



##### CHALLENGES FACED 



1. Latency — Kipps' 10-Second Timeout 

Challenge: Kipps waits only 10 seconds for our webhook reply. 



2. Limited Scam Intelligence 

Challenge: Only 84 of 264 reports were fraudrelated; AI similarity alone missed matches. 

Three agents + Gemini took up to 8.7 seconds. 

###### Solution: 

- Set a 7.5-second Gemini limit with rule-based fallbacks. 

- Called Agent 3 directly from the gateway (no extra HTTP call). 

- Reused previous investigation results for followups. 

###### Solution: 

   - Built 5-signal hybrid search: 

   - write Exact indicators (links, phones, UPI). 

   - Keywords and AI embeddings. 

   - Scam type and tactics. 

   - Source trust and freshness. 

- Added Redis caching to avoid duplicate processing. 

### Future Scope 



<!-- Start of picture text -->
7<br><!-- End of picture text -->



Real Fraud Prevention: Partner with banks/NPCI to flag scam accounts and block fraudulent transactions. 



Voice Scam Detection: Detect fake bank, police and KYC calls in real time. 



Official Complaint Integration: Enable direct filing through authorised cybercrime APIs. 

#### 品 

Image & QR Analysis: Detect fake payment screenshots, QR codes and scam images. 



Cloud Deployment: Scale infrastructure, expand intelligence sources and add more Indian languages. 





# THANK YOU 

Presented by: NANDINI SHARMA 



<!-- Start of picture text -->
Y X<br>X<br>C<br><!-- End of picture text -->

Thank you for your valuable time. Your expertise, experience and feedback would be greatly appreciated. 

I'd love to hear your thoughts and suggestions! 

