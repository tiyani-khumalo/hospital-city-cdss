import os
import re
import smtplib
import requests
from email.message import EmailMessage

def normalize_sa_phone(raw_contact: str) -> str | None:
    """Converts local SA numbers (069...) or +27... into Meta's required 27... format."""
    digits = re.sub(r"\D", "", raw_contact)
    if len(digits) == 10 and digits.startswith("0"):
        return "27" + digits[1:]
    if 10 <= len(digits) <= 15:
        return digits
    return None

def send_whatsapp(phone_digits: str, output_type: str, secure_link: str, node_id: str) -> dict:
    phone_number_id = os.getenv("META_PHONE_NUMBER_ID")
    access_token = os.getenv("META_WHATSAPP_TOKEN")

    if not phone_number_id or not access_token:
        return {"status": "manual_fallback", "detail": "WhatsApp credentials missing in .env."}

    url = f"https://graph.facebook.com/v17.0/{phone_number_id}/messages"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json"
    }

    doc_label = "Digital Prescription" if output_type.lower() == "script" else "Medical Referral"
    body_text = (
        f"🏥 *Hospital City | Official {doc_label}*\n\n"
        f"Practitioner Node: {node_id}\n"
        f"Your signed medical document is ready. Tap the secure link below to view or save as PDF (valid for 7 days):\n\n"
        f"{secure_link}"
    )

    payload = {
        "messaging_product": "whatsapp",
        "to": phone_digits,
        "type": "text",
        "text": {"preview_url": False, "body": body_text}
    }

    try:
        response = requests.post(url, headers=headers, json=payload, timeout=10)
        if response.status_code in (200, 201):
            return {"status": "sent_whatsapp", "detail": f"Dispatched to WhatsApp ({phone_digits})."}
        return {"status": "failed", "detail": f"Meta API {response.status_code}: {response.text}"}
    except Exception as e:
        return {"status": "failed", "detail": f"WhatsApp network error: {str(e)}"}

def send_email(email_address: str, output_type: str, secure_link: str, node_id: str) -> dict:
    smtp_host = os.getenv("SMTP_HOST")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_pass = os.getenv("SMTP_PASS")

    if not smtp_host or not smtp_user or not smtp_pass:
        return {"status": "manual_fallback", "detail": "SMTP not configured in .env."}

    doc_label = "Digital Prescription" if output_type.lower() == "script" else "Medical Referral"
    msg = EmailMessage()
    msg["Subject"] = f"Hospital City | Your Official {doc_label}"
    msg["From"] = smtp_user
    msg["To"] = email_address
    msg.set_content(
        f"Hospital City | Official {doc_label}\n\n"
        f"Signed by Practitioner Node: {node_id}\n\n"
        f"Access and print your verified document here (valid for 7 days):\n{secure_link}\n"
    )

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return {"status": "sent_email", "detail": f"Dispatched to {email_address}."}
    except Exception as e:
        return {"status": "failed", "detail": f"SMTP error: {str(e)}"}

def dispatch_to_patient(patient_contact: str, output_type: str, secure_link: str, node_id: str) -> dict:
    contact = patient_contact.strip()
    if "@" in contact:
        return send_email(contact, output_type, secure_link, node_id)

    phone_digits = normalize_sa_phone(contact)
    if phone_digits:
        return send_whatsapp(phone_digits, output_type, secure_link, node_id)

    return {"status": "manual_fallback", "detail": "Unrecognized contact format."}