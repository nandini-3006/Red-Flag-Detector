# IN SIMPLE WORDS: Starts the Kipps gateway (app/kipps_gateway.py) on port 8000: the only app Kipps may reach through ngrok.
# It has one chat route, POST /api/v1/kipps (optional password: MESSAGE_API_KEY in .env). It uses the same test
# database as the local API on port 8001, so cases from WhatsApp appear in the dashboard (http://127.0.0.1:8081).
# Run:  powershell -ExecutionPolicy Bypass -File scripts\start_kipps.ps1     then, in another window:  ngrok http 8000
Set-Location (Split-Path $PSScriptRoot)
$env:DATABASE_URL = 'sqlite:///./data/test_langgraph.db'
$env:CONVERSATION_HASH_SALT = 'local-test-salt'
$env:PGVECTOR_ENABLED = 'false'
$env:EMBEDDING_ENABLED = 'false'
$env:INTEL_SCHEDULER_ENABLED = 'false'
$env:DASHBOARD_PUBLIC_URL = 'http://127.0.0.1:8081'   # case link (/#/cases/<id>) after the complaint draft and CONFIRM; opens on this laptop only
& .\.venv\Scripts\python -m uvicorn app.kipps_gateway:app --host 127.0.0.1 --port 8000
