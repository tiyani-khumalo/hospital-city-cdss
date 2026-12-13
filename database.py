import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, Column, String, Text, Boolean, DateTime
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.sql import func
from cryptography.fernet import Fernet

load_dotenv()

# ---------------------------------------------------------
# THE ENCRYPTION MATRIX (POPIA / GDPR COMPLIANCE)
# ---------------------------------------------------------
raw_encryption_key = os.getenv("SECRET_ENCRYPTION_KEY")
if not raw_encryption_key:
    raise RuntimeError("CRITICAL: SECRET_ENCRYPTION_KEY is missing from environment variables.")

cipher_suite = Fernet(raw_encryption_key.encode("utf-8"))

def encrypt_data(data: str) -> str:
    if not data:
        return data
    return cipher_suite.encrypt(data.encode("utf-8")).decode("utf-8")

def decrypt_data(encrypted_data: str) -> str:
    if not encrypted_data:
        return encrypted_data
    return cipher_suite.decrypt(encrypted_data.encode("utf-8")).decode("utf-8")

# ---------------------------------------------------------
# SOVEREIGN DATABASE ENGINE (SQLITE LOCAL / POSTGRESQL PROD)
# ---------------------------------------------------------
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./hospital_city.db")

# Standardize legacy postgres:// URIs used by some cloud providers
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(
    DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class PatientConsent(Base):
    __tablename__ = "patient_consents"
    
    # Universal hash for either Phone or Email
    contact_hash = Column(String, primary_key=True, index=True)
    timestamp = Column(DateTime(timezone=True), server_default=func.now())

class CaseContract(Base):
    __tablename__ = "case_contracts"

    case_id = Column(String, primary_key=True, index=True)
    timestamp = Column(DateTime(timezone=True), server_default=func.now())
    
    patient_contact_encrypted = Column(String, nullable=False)
    raw_patient_text_encrypted = Column(String)
    patient_summary_encrypted = Column(String, nullable=False)
    
    extracted_symptoms = Column(Text)
    suggested_investigations = Column(Text)
    proposed_management = Column(Text)
    
    target_node = Column(String, nullable=True) 
    is_settled = Column(Boolean, default=False)
    settled_by_node = Column(String, nullable=True)
    final_output_encrypted = Column(String, nullable=True)

class PractitionerNode(Base):
    __tablename__ = "practitioner_nodes"
    
    council_number = Column(String, primary_key=True, index=True) 
    national_id_encrypted = Column(String, nullable=False) 
    
    contact_method = Column(String, unique=True, index=True, nullable=True)
    hashed_credential = Column(String, nullable=True) 
    
    is_verified = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    bank_account_encrypted = Column(String, nullable=True) 
    
    proof_of_completions = Column(String, default="0")
    yield_vault_balance = Column(String, default="0.00")

# Build tables on startup
Base.metadata.create_all(bind=engine)