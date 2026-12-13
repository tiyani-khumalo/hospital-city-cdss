import os
import json
import uuid
import jwt
import datetime
import bcrypt
import hashlib
from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, Depends, HTTPException, WebSocket, WebSocketDisconnect, Query
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel
from openai import OpenAI
from jwt import PyJWTError
from sqlalchemy.orm import Session

from database import (
    SessionLocal, CaseContract, PractitionerNode, PatientConsent,
    encrypt_data, decrypt_data, Base, engine
)
from dispatch import dispatch_to_patient

ENVIRONMENT = os.getenv("ENVIRONMENT", "production").lower()
JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY")
if not JWT_SECRET_KEY:
    raise RuntimeError("CRITICAL: JWT_SECRET_KEY is missing from environment variables.")

ALGORITHM = "HS256"

app = FastAPI(title="Hospital City CDSS")
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/auth/login")

app.mount("/static", StaticFiles(directory="static"), name="static")

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def get_current_node(token: str = Depends(oauth2_scheme)):
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[ALGORITHM])
        node_id: str = payload.get("sub")
        if node_id is None:
            raise HTTPException(status_code=401, detail="Invalid token.")
        return node_id
    except PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired token.")

def hash_identity(identity: str) -> str:
    return hashlib.sha256(identity.strip().lower().encode("utf-8")).hexdigest()

# ---------------------------------------------------------
# DATA MODELS
# ---------------------------------------------------------
class WebConsultRequest(BaseModel):
    contact: str
    symptoms: str
    target_node: str = None 

class AuthRequest(BaseModel):
    national_id: str
    council_number: str
    contact: str
    credential: str

class LoginRequest(BaseModel):
    contact: str
    credential: str

class ApproveRequest(BaseModel):
    output_type: str  # 'script' or 'referral'
    output_text: str  # The final text from the doctor

# ---------------------------------------------------------
# SYSTEM HEALTH CHECK (FOR SOVEREIGN HOSTING / LOAD BALANCERS)
# ---------------------------------------------------------
@app.get("/health")
async def health_check():
    return {"status": "online", "environment": ENVIRONMENT}

# ---------------------------------------------------------
# FRONTEND ROUTING
# ---------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
async def serve_practitioner_dashboard():
    with open("static/index.html", "r", encoding="utf-8") as f:
        return f.read()

@app.get("/patient", response_class=HTMLResponse)
async def serve_patient_portal():
    with open("static/patient.html", "r", encoding="utf-8") as f:
        return f.read()

@app.get("/document", response_class=HTMLResponse)
async def serve_document_viewer():
    with open("static/document.html", "r", encoding="utf-8") as f:
        return f.read()

@app.get("/hub", response_class=HTMLResponse)
async def serve_hub_portal():
    with open("static/hub.html", "r", encoding="utf-8") as f:
        return f.read()

@app.get("/login", response_class=HTMLResponse)
async def serve_login_portal():
    with open("static/login.html", "r", encoding="utf-8") as f:
        return f.read()

@app.get("/about", response_class=HTMLResponse)
async def serve_about_page():
    with open("static/about.html", "r", encoding="utf-8") as f:
        return f.read()

# ---------------------------------------------------------
# SECURE DOCUMENT DECRYPTION ENGINE (THE PATIENT LOOP)
# ---------------------------------------------------------
@app.get("/api/document")
async def get_decrypted_document(token: str = Query(...), db: Session = Depends(get_db)):
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[ALGORITHM])
        case_id = payload.get("case_id")
        if not case_id:
            raise HTTPException(status_code=401, detail="Invalid document token.")
    except PyJWTError:
        raise HTTPException(status_code=401, detail="This document link is invalid or has expired.")

    target_case = db.query(CaseContract).filter(
        CaseContract.case_id == case_id,
        CaseContract.is_settled == True
    ).first()

    if not target_case or not target_case.final_output_encrypted:
        raise HTTPException(status_code=404, detail="Medical document not found.")

    decrypted_output = decrypt_data(target_case.final_output_encrypted)

    return {
        "case_id": target_case.case_id,
        "practitioner_node": target_case.settled_by_node,
        "issued_at": target_case.timestamp.strftime("%Y-%m-%d %H:%M UTC") if target_case.timestamp else "",
        "document_text": decrypted_output
    }

# ---------------------------------------------------------
# HYPER-SCALE WEBSOCKET CONNECTION MANAGER
# ---------------------------------------------------------
class ConnectionManager:
    def __init__(self):
        self.active_nodes: dict[str, WebSocket] = {}

    async def connect(self, websocket: WebSocket, node_id: str):
        await websocket.accept()
        self.active_nodes[node_id] = websocket

    def disconnect(self, node_id: str):
        if node_id in self.active_nodes:
            del self.active_nodes[node_id]

    async def broadcast(self, message: dict):
        for connection in list(self.active_nodes.values()):
            try:
                await connection.send_json(message)
            except Exception:
                pass

    async def route_to_node(self, message: dict, target_node: str):
        if target_node in self.active_nodes:
            try:
                await self.active_nodes[target_node].send_json(message)
            except Exception:
                pass

manager = ConnectionManager()

# ---------------------------------------------------------
# WEBSOCKET LISTENER (ZERO-TRUST JWT VERIFIED)
# ---------------------------------------------------------
@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket, token: str = Query(...)):
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[ALGORITHM])
        node_id = payload.get("sub")
        
        if not node_id:
            await websocket.close(code=1008)
            return

        await manager.connect(websocket, node_id)
        
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            manager.disconnect(node_id)
            
    except (PyJWTError, Exception):
        await websocket.close(code=1008)

# ---------------------------------------------------------
# IDENTITY & FINANCIAL VERIFICATION
# ---------------------------------------------------------
@app.post("/api/auth/verify")
async def register_practitioner(request: AuthRequest, db: Session = Depends(get_db)):
    request.council_number = request.council_number.upper().strip()
    request.national_id = request.national_id.strip()

    if len(request.national_id) != 13:
        raise HTTPException(status_code=400, detail="Invalid National ID format.")
    if not request.council_number.startswith(("MP", "IN", "PN", "CH")):
        raise HTTPException(status_code=400, detail="Unrecognized Council Prefix.")

    existing_node = db.query(PractitionerNode).filter(PractitionerNode.council_number == request.council_number).first()
    if existing_node:
        raise HTTPException(status_code=400, detail="Node already registered. Please login.")

    salt = bcrypt.gensalt()
    hashed_pw = bcrypt.hashpw(request.credential.encode("utf-8"), salt).decode("utf-8")
    
    practitioner = PractitionerNode(
        council_number=request.council_number,
        national_id_encrypted=encrypt_data(request.national_id),
        contact_method=request.contact,
        hashed_credential=hashed_pw,
        is_verified=True 
    )
    db.add(practitioner)
    db.commit()

    expiration = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=8)
    token_payload = {"sub": request.council_number, "exp": expiration}
    access_token = jwt.encode(token_payload, JWT_SECRET_KEY, algorithm=ALGORITHM)
    
    return {"access_token": access_token, "node_id": request.council_number}

@app.post("/api/auth/login")
async def login_practitioner(request: LoginRequest, db: Session = Depends(get_db)):
    practitioner = db.query(PractitionerNode).filter(PractitionerNode.contact_method == request.contact).first()
    
    if not practitioner:
        raise HTTPException(status_code=401, detail="Invalid contact or password/PIN.")

    is_valid = bcrypt.checkpw(request.credential.encode("utf-8"), practitioner.hashed_credential.encode("utf-8"))
    
    if not is_valid:
        raise HTTPException(status_code=401, detail="Invalid contact or password/PIN.")

    expiration = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=8)
    token_payload = {"sub": practitioner.council_number, "exp": expiration}
    access_token = jwt.encode(token_payload, JWT_SECRET_KEY, algorithm=ALGORITHM)
    
    return {"access_token": access_token, "node_id": practitioner.council_number}

# ---------------------------------------------------------
# PATIENT CONSENT LOOKUP PIPELINE
# ---------------------------------------------------------
@app.get("/api/consent-status/{contact}")
async def check_consent(contact: str, db: Session = Depends(get_db)):
    hashed_contact = hash_identity(contact)
    existing_consent = db.query(PatientConsent).filter(PatientConsent.contact_hash == hashed_contact).first()
    return {"consented": bool(existing_consent)}

# ---------------------------------------------------------
# THE AI COMPILER (STRICT TELEMEDICINE GATEKEEPER)
# ---------------------------------------------------------
@app.post("/api/web-consult")
async def web_consult(request: WebConsultRequest, db: Session = Depends(get_db)):
    try:
        prompt = f"""
        You are a clinical triage AI acting as a strict medical gatekeeper and administrative compiler for a strictly REMOTE telemedicine doctor. 
        
        CRITICAL TELEMEDICINE BOUNDARIES:
        1. The doctor is working 100% remotely via a digital screen. 
        2. BANNED ACTIONS: You MUST NEVER suggest that the remote doctor "perform a physical examination," "administer" medications, "order" in-house labs, or "monitor" the patient clinically.
        3. ALLOWED OUTCOMES: The management plan must be limited to either:
           - Digital Treatment (e.g., "Recommend tele-prescription for laxatives")
           - Physical Referral (e.g., "Refer patient for physical examination to rule out obstruction")
           - Emergency Escalation (e.g., "URGENT ER REFERRAL REQUIRED")
        
        You must reject the patient's input under two specific conditions:
        CONDITION 1 (Brevity): The input is severely inadequate (e.g., "sick", "headache", "hey fever").
        CONDITION 2 (Self-Diagnosis): The patient primarily lists medical diagnoses (e.g., "ulcers", "migraines") rather than describing actual physical sensations.
        
        Evaluate the input:
        Patient Text: "{request.symptoms}"
        
        If it fails CONDITION 1, return ONLY this JSON:
        {{
            "status": "rejected",
            "message": "Your description is too brief. Please describe your symptoms in full detail."
        }}
        
        If it fails CONDITION 2, return ONLY this JSON:
        {{
            "status": "rejected",
            "message": "Please describe exactly how your body is feeling in plain words (e.g., 'my stomach burns', 'my head throbs') instead of just naming medical conditions."
        }}
        
        If the input is adequate, return ONLY this JSON:
        {{
            "status": "accepted",
            "Patient_Summary": "A concise, objective 2-sentence clinical summary written for a remote doctor.",
            "Extracted_Symptoms": ["symptom 1", "symptom 2"],
            "Suggested_Investigations": ["Recommend referral for test 1", "Recommend referral for test 2"],
            "Proposed_Management": "State the standard immediate REMOTE action (e.g., 'Recommend tele-prescription for...' OR 'Refer patient for physical examination...')"
        }}
        """
        
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            temperature=0.0
        )
        compiled_data = json.loads(response.choices[0].message.content)
        
        if compiled_data.get("status") == "rejected":
            raise HTTPException(status_code=400, detail=compiled_data.get("message"))
            
        safe_target_node = request.target_node if request.target_node else None

        new_case = CaseContract(
            case_id=str(uuid.uuid4())[:8].upper(),
            patient_contact_encrypted=encrypt_data(request.contact),
            raw_patient_text_encrypted=encrypt_data(request.symptoms),
            patient_summary_encrypted=encrypt_data(compiled_data.get("Patient_Summary", "")),
            extracted_symptoms=json.dumps(compiled_data.get("Extracted_Symptoms", [])),
            suggested_investigations=json.dumps(compiled_data.get("Suggested_Investigations", [])),
            proposed_management=json.dumps(compiled_data.get("Proposed_Management", "")),
            target_node=safe_target_node, 
            is_settled=False
        )
        db.add(new_case)

        hashed_contact = hash_identity(request.contact)
        existing_consent = db.query(PatientConsent).filter(PatientConsent.contact_hash == hashed_contact).first()
        if not existing_consent:
            new_consent = PatientConsent(contact_hash=hashed_contact)
            db.add(new_consent)

        db.commit()
        db.refresh(new_case)

        reconstructed_brief = {
            "Raw_Patient_Text": decrypt_data(new_case.raw_patient_text_encrypted),
            "Patient_Summary": decrypt_data(new_case.patient_summary_encrypted),
            "Extracted_Symptoms": json.loads(new_case.extracted_symptoms),
            "Suggested_Investigations": json.loads(new_case.suggested_investigations),
            "Proposed_Management": json.loads(new_case.proposed_management)
        }

        live_payload = {
            "case_id": new_case.case_id,
            "patient_contact": decrypt_data(new_case.patient_contact_encrypted),
            "compiled_brief": reconstructed_brief,
            "status": "pending"
        }

        if safe_target_node:
            await manager.route_to_node(live_payload, safe_target_node)
        else:
            await manager.broadcast(live_payload)

        return {"status": "success", "case_id": new_case.case_id}
        
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Compilation failed: {str(e)}")

# ---------------------------------------------------------
# FINANCIAL YIELD VAULT FETCH
# ---------------------------------------------------------
@app.get("/api/node/metrics")
async def get_node_metrics(node_id: str = Depends(get_current_node), db: Session = Depends(get_db)):
    node = db.query(PractitionerNode).filter(PractitionerNode.council_number == node_id).first()
    if not node:
        raise HTTPException(status_code=404, detail="Node not found.")
    
    return {
        "proof_of_completions": node.proof_of_completions,
        "yield_vault_balance": node.yield_vault_balance
    }

# ---------------------------------------------------------
# THE NODE QUEUE (READING FROM VAULT)
# ---------------------------------------------------------
@app.get("/api/queue")
async def get_queue(node_id: str = Depends(get_current_node), db: Session = Depends(get_db)):
    active_cases = db.query(CaseContract).filter(
        CaseContract.is_settled == False,
        (CaseContract.target_node == None) | (CaseContract.target_node == node_id)
    ).all()
    
    decrypted_queue = []
    for case in active_cases:
        decrypted_queue.append({
            "case_id": case.case_id,
            "patient_contact": decrypt_data(case.patient_contact_encrypted),
            "compiled_brief": {
                "Raw_Patient_Text": decrypt_data(case.raw_patient_text_encrypted), 
                "Patient_Summary": decrypt_data(case.patient_summary_encrypted),
                "Extracted_Symptoms": json.loads(case.extracted_symptoms),
                "Suggested_Investigations": json.loads(case.suggested_investigations),
                "Proposed_Management": json.loads(case.proposed_management)
            },
            "status": "pending"
        })
    return decrypted_queue

# ---------------------------------------------------------
# LIABILITY TRANSFER, YIELD SETTLEMENT & DOCUMENT GENERATION
# ---------------------------------------------------------
@app.post("/api/approve/{case_id}")
async def approve_case(case_id: str, request: ApproveRequest, node_id: str = Depends(get_current_node), db: Session = Depends(get_db)):
    target_case = db.query(CaseContract).filter(CaseContract.case_id == case_id).first()
    target_node = db.query(PractitionerNode).filter(PractitionerNode.council_number == node_id).first()
    
    if not target_case or target_case.is_settled:
        raise HTTPException(status_code=404, detail="Contract not found or already settled.")
    if not target_node:
        raise HTTPException(status_code=404, detail="Invalid target node.")
        
    target_case.is_settled = True
    target_case.settled_by_node = node_id 
    target_case.final_output_encrypted = encrypt_data(f"[{request.output_type.upper()}]\n\n{request.output_text}")
    
    BASE_CONTRACT_YIELD = 150.00
    current_completions = int(target_node.proof_of_completions)
    current_balance = float(target_node.yield_vault_balance)
    
    target_node.proof_of_completions = str(current_completions + 1)
    target_node.yield_vault_balance = f"{(current_balance + BASE_CONTRACT_YIELD):.2f}"
    
    db.commit()
    
    doc_expiration = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=7)
    doc_token = jwt.encode({"case_id": case_id, "exp": doc_expiration}, JWT_SECRET_KEY, algorithm=ALGORITHM)
    
    base_url = os.getenv("APP_BASE_URL", "http://localhost:8000").rstrip("/")
    secure_link = f"{base_url}/document?token={doc_token}"

    patient_contact = decrypt_data(target_case.patient_contact_encrypted)
    dispatch_result = dispatch_to_patient(patient_contact, request.output_type, secure_link, node_id)
    print(f"📡 DISPATCH [{case_id}]: {dispatch_result}")
    
    return {
        "status": "approved", 
        "node": node_id,
        "secure_link": secure_link,
        "dispatch": dispatch_result,
        "new_metrics": {
            "proof_of_completions": target_node.proof_of_completions,
            "yield_vault_balance": target_node.yield_vault_balance
        }
    }

# ---------------------------------------------------------
# DEVELOPMENT-ONLY RECOVERY ROUTE (LOCKED IN PRODUCTION)
# ---------------------------------------------------------
@app.post("/api/auth/recover")
async def recover_node():
    if ENVIRONMENT != "development":
        raise HTTPException(status_code=403, detail="Node vault reset is disabled in production.")
    try:
        if os.path.exists("./hospital_city.db"):
            os.remove("./hospital_city.db")
            Base.metadata.create_all(bind=engine)
            return {"status": "success", "detail": "Vault reset. You may register a new node."}
        return {"status": "success", "detail": "Vault already clean."}
    except Exception:
        raise HTTPException(status_code=500, detail="Recovery failed. Close server and delete db manually.")
    
if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)