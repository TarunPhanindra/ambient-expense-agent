import json
import os
import re
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from dotenv import load_dotenv
import google.auth
import google.auth.transport.requests
import httpx
from google.adk.sessions.vertex_ai_session_service import VertexAiSessionService

# Load environment variables
load_dotenv()

app = FastAPI(title="Expense Manager Dashboard")

# Read configurations
PROJECT_ID = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("PROJECT_ID")
AGENT_RUNTIME_ID = os.environ.get("AGENT_RUNTIME_ID")
LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION") or "us-east1"

# Initialize Session Service
session_service = VertexAiSessionService(
    project=PROJECT_ID,
    location=LOCATION,
    agent_engine_id=AGENT_RUNTIME_ID.split('/')[-1] if AGENT_RUNTIME_ID else None
)

class ActionPayload(BaseModel):
    approved: bool
    interrupt_id: str

@app.get("/api/pending")
async def get_pending():
    if not PROJECT_ID or not AGENT_RUNTIME_ID:
        raise HTTPException(
            status_code=500,
            detail="Environment variables GOOGLE_CLOUD_PROJECT and AGENT_RUNTIME_ID must be set."
        )
    try:
        # List all active sessions for default-user
        res = await session_service.list_sessions(
            app_name=AGENT_RUNTIME_ID,
            user_id="default-user"
        )
        
        pending_list = []
        for s in res.sessions:
            full_session = await session_service.get_session(
                app_name=AGENT_RUNTIME_ID,
                user_id="default-user",
                session_id=s.id
            )
            if not full_session:
                continue
            
            # Identify unresolved adk_request_input function calls
            calls = {}
            for event in full_session.events:
                if event.content and event.content.parts:
                    for part in event.content.parts:
                        if part.function_call and part.function_call.name == "adk_request_input":
                            calls[part.function_call.id] = {
                                "session_id": s.id,
                                "interrupt_id": part.function_call.id,
                                "message": part.function_call.args.get("message", ""),
                                "amount": None,
                                "description": None,
                            }
                        elif part.function_response and part.function_response.name == "adk_request_input":
                            calls.pop(part.function_response.id, None)
            
            # Enrich calls with parsed payload details
            for interrupt_id, call_info in calls.items():
                msg = call_info["message"]
                match = re.search(r"Please approve or deny the expense of \$([\d\.]+) for '(.*)'\.", msg)
                if match:
                    call_info["amount"] = float(match.group(1))
                    call_info["description"] = match.group(2)
                else:
                    # Fallback: check session history for parser agent output
                    for event in full_session.events:
                        if event.author == "parser_agent" and event.content and event.content.parts:
                            for part in event.content.parts:
                                if part.text:
                                    try:
                                        data = json.loads(part.text)
                                        if "amount" in data:
                                            call_info["amount"] = data["amount"]
                                            call_info["description"] = data.get("description", "")
                                    except Exception:
                                        pass
                
                # Apply defaults if parser failed
                if call_info["amount"] is None:
                    call_info["amount"] = 0.0
                if call_info["description"] is None:
                    call_info["description"] = "Expense Claim"
                
                pending_list.append(call_info)
                
        return pending_list
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/action/{session_id}")
async def handle_action(session_id: str, payload: ActionPayload):
    if not PROJECT_ID or not AGENT_RUNTIME_ID:
        raise HTTPException(
            status_code=500,
            detail="Environment variables GOOGLE_CLOUD_PROJECT and AGENT_RUNTIME_ID must be set."
        )
    try:
        # Get gcloud default credentials to authenticate query to Agent Runtime
        credentials, project = google.auth.default()
        auth_req = google.auth.transport.requests.Request()
        credentials.refresh(auth_req)
        
        # Build target location and streamQuery URL
        parts = AGENT_RUNTIME_ID.split('/')
        location = "us-east1"
        if len(parts) >= 4 and parts[2] == "locations":
            location = parts[3]
            
        service_url = f"https://{location}-aiplatform.googleapis.com/v1/{AGENT_RUNTIME_ID}"
        stream_url = f"{service_url}:streamQuery"
        
        # Build resume payload
        approved_val = payload.approved
        resume_payload = {
            "role": "user",
            "parts": [
                {
                    "function_response": {
                        "id": payload.interrupt_id,
                        "name": "adk_request_input",
                        "response": {
                            "approved": approved_val,
                            "decision": "approve" if approved_val else "deny"
                        }
                    }
                }
            ]
        }
        
        input_payload = {
            "user_id": "default-user",
            "session_id": session_id,
            "message": resume_payload
        }
        
        post_payload = {
            "class_method": "async_stream_query",
            "input": input_payload
        }
        
        headers = {
            "Authorization": f"Bearer {credentials.token}",
            "Content-Type": "application/json"
        }
        
        collected_events = []
        final_text = ""
        
        async with httpx.AsyncClient() as client:
            async with client.stream("POST", stream_url, headers=headers, json=post_payload, timeout=120.0) as response:
                if response.status_code != 200:
                    err_body = await response.aread()
                    raise HTTPException(status_code=response.status_code, detail=err_body.decode())
                
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                        collected_events.append(event)
                        # Extract final text outputs
                        if "content" in event and "parts" in event["content"]:
                            for part in event["content"]["parts"]:
                                if "text" in part:
                                    final_text += part["text"] + "\n"
                    except Exception:
                        pass
                        
        return {
            "status": "success",
            "final_text": final_text.strip(),
            "events": collected_events
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/", response_class=HTMLResponse)
async def get_dashboard():
    html_content = """
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Expense Manager Dashboard</title>
        <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;600;800&display=swap" rel="stylesheet">
        <style>
            :root {
                --primary: #4f46e5;
                --primary-hover: #4338ca;
                --success: #10b981;
                --danger: #ef4444;
                --bg: #030712;
                --card-bg: rgba(17, 24, 39, 0.7);
                --card-border: rgba(255, 255, 255, 0.08);
                --text: #f3f4f6;
                --text-muted: #9ca3af;
            }

            * {
                box-sizing: border-box;
                margin: 0;
                padding: 0;
            }

            body {
                font-family: 'Outfit', sans-serif;
                background-color: var(--bg);
                color: var(--text);
                min-height: 100vh;
                display: flex;
                flex-direction: column;
                overflow-x: hidden;
                background-image: radial-gradient(circle at 10% 20%, rgba(79, 70, 229, 0.15) 0%, transparent 40%),
                                  radial-gradient(circle at 90% 80%, rgba(16, 185, 129, 0.08) 0%, transparent 40%);
            }

            header {
                padding: 2rem 4rem;
                display: flex;
                justify-content: space-between;
                align-items: center;
                border-bottom: 1px solid var(--card-border);
                backdrop-filter: blur(8px);
                background: rgba(3, 7, 18, 0.4);
                position: sticky;
                top: 0;
                z-index: 10;
            }

            header h1 {
                font-weight: 800;
                font-size: 1.8rem;
                background: linear-gradient(to right, #a5b4fc, #818cf8, #4f46e5);
                -webkit-background-clip: text;
                -webkit-text-fill-color: transparent;
                display: flex;
                align-items: center;
                gap: 0.5rem;
            }

            header h1 span {
                font-size: 1.5rem;
            }

            .badge {
                background: rgba(79, 70, 229, 0.2);
                border: 1px solid rgba(79, 70, 229, 0.4);
                color: #c7d2fe;
                padding: 0.25rem 0.75rem;
                border-radius: 9999px;
                font-size: 0.85rem;
                font-weight: 600;
            }

            main {
                flex: 1;
                max-width: 1200px;
                width: 100%;
                margin: 0 auto;
                padding: 3rem 2rem;
            }

            .dashboard-header {
                margin-bottom: 2.5rem;
                animation: fadeInDown 0.6s cubic-bezier(0.16, 1, 0.3, 1);
            }

            .dashboard-header h2 {
                font-size: 2.2rem;
                font-weight: 600;
                margin-bottom: 0.5rem;
            }

            .dashboard-header p {
                color: var(--text-muted);
                font-size: 1.1rem;
            }

            .grid {
                display: grid;
                grid-template-columns: repeat(auto-fill, minmax(360px, 1fr));
                gap: 2rem;
            }

            .card {
                background: var(--card-bg);
                border: 1px solid var(--card-border);
                border-radius: 20px;
                padding: 2rem;
                backdrop-filter: blur(20px);
                transition: all 0.4s cubic-bezier(0.16, 1, 0.3, 1);
                display: flex;
                flex-direction: column;
                justify-content: space-between;
                position: relative;
                overflow: hidden;
                box-shadow: 0 10px 30px -10px rgba(0,0,0,0.7);
                animation: scaleUp 0.5s cubic-bezier(0.16, 1, 0.3, 1) both;
            }

            .card::before {
                content: '';
                position: absolute;
                top: 0;
                left: 0;
                right: 0;
                height: 4px;
                background: linear-gradient(to right, var(--primary), var(--success));
                opacity: 0.3;
                transition: opacity 0.3s;
            }

            .card:hover {
                transform: translateY(-8px);
                border-color: rgba(255, 255, 255, 0.15);
                box-shadow: 0 20px 40px -15px rgba(79, 70, 229, 0.15);
            }

            .card:hover::before {
                opacity: 1;
            }

            .card-header {
                display: flex;
                justify-content: space-between;
                align-items: flex-start;
                margin-bottom: 1.5rem;
            }

            .card-amount {
                font-size: 2rem;
                font-weight: 800;
                color: #ffffff;
            }

            .card-session-id {
                font-size: 0.75rem;
                color: var(--text-muted);
                background: rgba(255, 255, 255, 0.05);
                padding: 0.2rem 0.6rem;
                border-radius: 6px;
                border: 1px solid rgba(255, 255, 255, 0.05);
                font-family: monospace;
            }

            .card-body {
                margin-bottom: 2rem;
            }

            .card-desc {
                font-size: 1.15rem;
                font-weight: 600;
                margin-bottom: 0.5rem;
                color: #ffffff;
            }

            .card-reason {
                font-size: 0.95rem;
                color: var(--text-muted);
                line-height: 1.5;
            }

            .card-actions {
                display: flex;
                gap: 1rem;
            }

            button {
                font-family: 'Outfit', sans-serif;
                font-size: 1rem;
                font-weight: 600;
                padding: 0.8rem 1.5rem;
                border-radius: 12px;
                border: none;
                cursor: pointer;
                transition: all 0.3s cubic-bezier(0.16, 1, 0.3, 1);
                flex: 1;
                display: flex;
                align-items: center;
                justify-content: center;
                gap: 0.5rem;
            }

            .btn-approve {
                background: var(--success);
                color: #ffffff;
            }

            .btn-approve:hover {
                background: #059669;
                transform: scale(1.02);
            }

            .btn-reject {
                background: rgba(239, 68, 68, 0.1);
                border: 1px solid var(--danger);
                color: var(--danger);
            }

            .btn-reject:hover {
                background: var(--danger);
                color: #ffffff;
                transform: scale(1.02);
            }

            /* Loading spinner overlay */
            .loading-spinner {
                display: inline-block;
                width: 1.2rem;
                height: 1.2rem;
                border: 3px solid rgba(255,255,255,0.3);
                border-radius: 50%;
                border-top-color: #ffffff;
                animation: spin 0.8s ease-in-out infinite;
            }

            /* Sliding side drawer */
            .drawer-overlay {
                position: fixed;
                top: 0;
                left: 0;
                width: 100vw;
                height: 100vh;
                background: rgba(0, 0, 0, 0.6);
                backdrop-filter: blur(4px);
                z-index: 100;
                opacity: 0;
                pointer-events: none;
                transition: opacity 0.4s ease;
            }

            .drawer-overlay.active {
                opacity: 1;
                pointer-events: auto;
            }

            .drawer {
                position: fixed;
                top: 0;
                right: 0;
                width: 500px;
                max-width: 90vw;
                height: 100vh;
                background: #0b0f19;
                border-left: 1px solid var(--card-border);
                box-shadow: -20px 0 50px rgba(0,0,0,0.8);
                z-index: 101;
                transform: translateX(100%);
                transition: transform 0.4s cubic-bezier(0.16, 1, 0.3, 1);
                padding: 3rem;
                display: flex;
                flex-direction: column;
                overflow-y: auto;
            }

            .drawer.active {
                transform: translateX(0);
            }

            .drawer-header {
                display: flex;
                justify-content: space-between;
                align-items: center;
                margin-bottom: 2rem;
            }

            .drawer-title {
                font-size: 1.8rem;
                font-weight: 800;
                background: linear-gradient(to right, #34d399, #10b981);
                -webkit-background-clip: text;
                -webkit-text-fill-color: transparent;
            }

            .drawer-close {
                background: rgba(255,255,255,0.05);
                border: 1px solid var(--card-border);
                width: 2.5rem;
                height: 2.5rem;
                border-radius: 50%;
                display: flex;
                align-items: center;
                justify-content: center;
                cursor: pointer;
                transition: background 0.2s;
                font-size: 1.2rem;
            }

            .drawer-close:hover {
                background: rgba(255,255,255,0.15);
            }

            .drawer-section {
                background: rgba(255,255,255,0.02);
                border: 1px solid var(--card-border);
                border-radius: 16px;
                padding: 1.5rem;
                margin-bottom: 1.5rem;
            }

            .drawer-label {
                font-size: 0.85rem;
                text-transform: uppercase;
                color: var(--text-muted);
                letter-spacing: 0.05em;
                margin-bottom: 0.5rem;
            }

            .drawer-value {
                font-size: 1.1rem;
                font-weight: 600;
                color: #ffffff;
            }

            .drawer-report-text {
                font-family: monospace;
                white-space: pre-wrap;
                font-size: 0.95rem;
                color: #d1d5db;
                line-height: 1.6;
                background: rgba(0,0,0,0.3);
                padding: 1.5rem;
                border-radius: 12px;
                border: 1px solid rgba(255,255,255,0.04);
            }

            /* Empty state style */
            .empty-state {
                text-align: center;
                padding: 5rem 2rem;
                background: var(--card-bg);
                border: 1px dashed var(--card-border);
                border-radius: 20px;
                grid-column: 1 / -1;
                backdrop-filter: blur(20px);
                animation: scaleUp 0.5s cubic-bezier(0.16, 1, 0.3, 1) both;
            }

            .empty-state span {
                font-size: 3rem;
                margin-bottom: 1rem;
                display: block;
            }

            .empty-state h3 {
                font-size: 1.4rem;
                margin-bottom: 0.5rem;
            }

            .empty-state p {
                color: var(--text-muted);
            }

            @keyframes spin {
                to { transform: rotate(360deg); }
            }

            @keyframes scaleUp {
                from { transform: scale(0.95); opacity: 0; }
                to { transform: scale(1); opacity: 1; }
            }

            @keyframes fadeInDown {
                from { transform: translateY(-20px); opacity: 0; }
                to { transform: translateY(0); opacity: 1; }
            }
        </style>
    </head>
    <body>
        <header>
            <h1>⚙️ ExpenseFlow <span>Dashboard</span></h1>
            <div class="badge">Vertex AI Agent Runtime</div>
        </header>

        <main>
            <div class="dashboard-header">
                <h2>Pending Manager Approvals</h2>
                <p>Expense requests >= $100 require manual review. Auto-approve under $100 is managed via ADK.</p>
            </div>

            <div class="grid" id="claims-grid">
                <!-- Javascript will load claims here -->
            </div>
        </main>

        <!-- Slide-out Drawer -->
        <div class="drawer-overlay" id="drawer-overlay" onclick="closeDrawer()"></div>
        <div class="drawer" id="drawer">
            <div class="drawer-header">
                <h3 class="drawer-title" id="drawer-status-title">Compliance Review</h3>
                <div class="drawer-close" onclick="closeDrawer()">&times;</div>
            </div>
            <div class="drawer-section">
                <div class="drawer-label">Expense Description</div>
                <div class="drawer-value" id="drawer-desc">-</div>
            </div>
            <div class="drawer-section">
                <div class="drawer-label">Claimed Amount</div>
                <div class="drawer-value" id="drawer-amount">-</div>
            </div>
            <div class="drawer-section" style="flex: 1; display: flex; flex-direction: column;">
                <div class="drawer-label">Agent Execution Report</div>
                <div class="drawer-report-text" id="drawer-report" style="flex: 1; overflow-y: auto;">-</div>
            </div>
        </div>

        <script>
            async function loadClaims() {
                const grid = document.getElementById('claims-grid');
                grid.innerHTML = '<div class="empty-state"><span>⏳</span><h3>Loading pending claims...</h3></div>';
                
                try {
                    const response = await fetch('/api/pending');
                    const claims = await response.json();
                    
                    if (claims.length === 0) {
                        grid.innerHTML = `
                            <div class="empty-state">
                                <span>🎉</span>
                                <h3>All caught up!</h3>
                                <p>No pending claims require manager review.</p>
                            </div>
                        `;
                        return;
                    }
                    
                    grid.innerHTML = '';
                    claims.forEach((claim, idx) => {
                        const card = document.createElement('div');
                        card.className = 'card';
                        card.style.animationDelay = `${idx * 0.1}s`;
                        card.innerHTML = `
                            <div>
                                <div class="card-header">
                                    <span class="card-amount">$${claim.amount.toFixed(2)}</span>
                                    <span class="card-session-id">${claim.session_id.substring(0, 8)}...</span>
                                </div>
                                <div class="card-body">
                                    <h4 class="card-desc">${claim.description}</h4>
                                    <p class="card-reason">${claim.message}</p>
                                </div>
                            </div>
                            <div class="card-actions">
                                <button class="btn-reject" onclick="processAction('${claim.session_id}', '${claim.interrupt_id}', false, this)">
                                    Reject
                                </button>
                                <button class="btn-approve" onclick="processAction('${claim.session_id}', '${claim.interrupt_id}', true, this)">
                                    Approve
                                </button>
                            </div>
                        `;
                        grid.appendChild(card);
                    });
                } catch (e) {
                    grid.innerHTML = `
                        <div class="empty-state">
                            <span>❌</span>
                            <h3>Failed to load claims</h3>
                            <p>${e.message}</p>
                        </div>
                    `;
                }
            }

            async function processAction(sessionId, interruptId, approved, button) {
                // Set loading state on button
                const originalText = button.innerText;
                button.disabled = true;
                button.innerHTML = '<div class="loading-spinner"></div> Processing...';
                
                // Disable sister button
                const actionsDiv = button.parentElement;
                Array.from(actionsDiv.children).forEach(btn => {
                    if (btn !== button) btn.disabled = true;
                });
                
                try {
                    const res = await fetch(`/api/action/${sessionId}`, {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json'
                        },
                        body: JSON.stringify({
                            approved: approved,
                            interrupt_id: interruptId
                        })
                    });
                    
                    const data = await res.json();
                    
                    if (res.status === 200) {
                        // Open drawer to present compliance review
                        openDrawer(approved, data.final_text);
                        // Reload pending claims
                        loadClaims();
                    } else {
                        alert('Error processing request: ' + (data.detail || 'Unknown error'));
                    }
                } catch (e) {
                    alert('Request failed: ' + e.message);
                } finally {
                    button.disabled = false;
                    button.innerText = originalText;
                    Array.from(actionsDiv.children).forEach(btn => {
                        btn.disabled = false;
                    });
                }
            }

            function openDrawer(approved, reportText) {
                document.getElementById('drawer-overlay').classList.add('active');
                const drawer = document.getElementById('drawer');
                drawer.classList.add('active');
                
                const title = document.getElementById('drawer-status-title');
                if (approved) {
                    title.innerText = '✅ Claim Approved';
                    title.style.background = 'linear-gradient(to right, #34d399, #10b981)';
                } else {
                    title.innerText = '❌ Claim Rejected';
                    title.style.background = 'linear-gradient(to right, #f87171, #ef4444)';
                }
                title.style.webkitBackgroundClip = 'text';
                
                document.getElementById('drawer-report').innerText = reportText || 'No report generated.';
                
                // Extract active card details if available
                const activeCard = document.querySelector('.card');
                if (activeCard) {
                    document.getElementById('drawer-desc').innerText = activeCard.querySelector('.card-desc').innerText;
                    document.getElementById('drawer-amount').innerText = activeCard.querySelector('.card-amount').innerText;
                }
            }

            function closeDrawer() {
                document.getElementById('drawer-overlay').classList.remove('active');
                document.getElementById('drawer').classList.remove('active');
            }

            // Initial load
            loadClaims();
        </script>
    </body>
    </html>
    """
    return html_content
