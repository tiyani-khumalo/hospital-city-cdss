# Hospital City — AI-Assisted Clinical Triage & Dispatch System

Full-stack, zero-trust telemedicine intake, AI triage compilation, real-time practitioner routing, and encrypted document dispatch architecture.

## System Architecture

1. **Patient Intake & Consent Gate (`/patient`)**
   - Captures unstructured symptom narratives alongside `SHA-256` hashed contact consent records.
2. **AI Clinical Compiler (`/api/web-consult`)**
   - Enforces strict JSON-schema output via OpenAI (`gpt-4o-mini`) with remote-telemedicine guardrails to filter incomplete or self-diagnosed inputs and separate raw patient history from structured clinical briefs.
3. **Real-Time Zero-Trust Routing (`/`, `/ws`)**
   - JWT-authenticated WebSocket tunnel (`ConnectionManager`) pushing live case contracts to verified practitioner nodes with mandatory human-in-the-loop review before settlement.
4. **Cryptographic Document Issuance (`/api/approve/{case_id}`, `/document`)**
   - Generates 7-day JWT-signed document links with print-ready PDF views for digital scripts and referrals.
5. **Automated Outbound Dispatch (`dispatch.py`)**
   - Delivers signed links via Meta WhatsApp Cloud API (with South African phone normalization) or SMTP email, with automatic manual fallback if external delivery fails.
6. **Encryption & Containerized Deployment (`database.py`, `Dockerfile`, `docker-compose.yml`, `Caddyfile`)**
   - Application-level `Fernet` encryption at rest for patient PII, raw narratives, and signed outputs.
   - Dual database engine support (SQLite for local development, PostgreSQL 16 for production) behind Caddy for automatic HTTPS/WSS.

## Tech Stack

- **Backend:** Python 3.11, FastAPI, Uvicorn, WebSockets, SQLAlchemy, Pydantic
- **AI & Messaging:** OpenAI API, Meta WhatsApp Cloud API, SMTP
- **Security:** `cryptography` (Fernet), `PyJWT`, `bcrypt`, `SHA-256`
- **Infrastructure:** Docker, Docker Compose, PostgreSQL 16, Caddy 2

## Local Setup

1. Clone the repository and install dependencies:
   ```bash
   python -m venv venv
   source venv/bin/activate  # Windows: venv\Scripts\activate
   pip install -r requirements.txt
