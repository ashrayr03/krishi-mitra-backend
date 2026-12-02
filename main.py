import os
import json
from datetime import datetime
import firebase_admin
from firebase_admin import credentials, messaging
import requests
from fastapi import FastAPI, File, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from google import genai
from google.genai import types
from pydantic import BaseModel
from sqlalchemy import Column, DateTime, Float, Integer, String, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

app = FastAPI(title="Krishi Mitra Karnataka API")

# Allow requests from both Android Emulator and Chrome
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize Firebase Admin SDK safely for sending FCM price alerts
if not firebase_admin._apps:
    try:
        if os.path.exists("firebase-key.json"):
            cred = credentials.Certificate("firebase-key.json")
            firebase_admin.initialize_app(cred)
        elif os.getenv("FIREBASE_KEY_JSON"):
            cred = credentials.Certificate(json.loads(os.getenv("FIREBASE_KEY_JSON")))
            firebase_admin.initialize_app(cred)
    except Exception as e:
        print("Firebase Admin init skipped:", e)

# =============================================================================
# 1. DATABASE SETUP (SQLite locally; switch to PostgreSQL via DATABASE_URL)
# =============================================================================
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./krishi_mitra.db")
connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()


class PriceAlertDB(Base):
    __tablename__ = "alerts"
    id = Column(Integer, primary_key=True, index=True)
    crop = Column(String, nullable=False)
    target_price = Column(Integer, nullable=False)
    fcm_token = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class ScanHistoryDB(Base):
    __tablename__ = "scan_history"
    id = Column(Integer, primary_key=True, index=True)
    crop_disease = Column(String, nullable=False)
    confidence = Column(Float, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


Base.metadata.create_all(bind=engine)


class AlertCreate(BaseModel):
    crop: str
    target_price: int
    fcm_token: str = ""


class ScanCreate(BaseModel):
    crop_disease: str
    confidence: float


# =============================================================================
# 2. MODULE 4: KARNATAKA MANDI PRICES (Agmarknet / OGD + Nov 2026 Fallback)
# =============================================================================
OGD_API_KEY = os.getenv("OGD_API_KEY", "")
OGD_RESOURCE_URL = os.getenv("OGD_RESOURCE_URL", "")

FALLBACK_RATES = [
    {
        "cropKey": "Arecanut", "cropEn": "Arecanut", "cropKn": "ಅಡಿಕೆ",
        "mandiEn": "TUMCOS Channagiri", "mandiKn": "ಟಮ್ಕೋಸ್ ಚನ್ನಗಿರಿ",
        "districtEn": "Davanagere", "districtKn": "ದಾವಣಗೆರೆ",
        "minPrice": 36000, "modalPrice": 46789, "maxPrice": None,
        "date": "18 Nov 2026",
    },
    {
        "cropKey": "Onion", "cropEn": "Onion", "cropKn": "ಈರುಳ್ಳಿ",
        "mandiEn": "Shivamogga APMC", "mandiKn": "ಶಿವಮೊಗ್ಗ ಎಪಿಎಂಸಿ",
        "districtEn": "Shivamogga", "districtKn": "ಶಿವಮೊಗ್ಗ",
        "minPrice": 3000, "modalPrice": 4500, "maxPrice": 6000,
        "date": "11 Nov 2026",
    },
    {
        "cropKey": "Tomato", "cropEn": "Tomato", "cropKn": "ಟೊಮೆಟೊ",
        "mandiEn": "Mulbagal APMC", "mandiKn": "ಮುಳಬಾಗಿಲು ಎಪಿಎಂಸಿ",
        "districtEn": "Kolar", "districtKn": "ಕೋಲಾರ",
        "minPrice": 400, "modalPrice": 1333, "maxPrice": 2666,
        "date": "22 Nov 2026",
    },
    {
        "cropKey": "Tomato", "cropEn": "Tomato", "cropKn": "ಟೊಮೆಟೊ",
        "mandiEn": "Binny Mill Bengaluru APMC", "mandiKn": "ಬಿನ್ನಿ ಮಿಲ್ ಬೆಂಗಳೂರು ಎಪಿಎಂಸಿ",
        "districtEn": "Bengaluru", "districtKn": "ಬೆಂಗಳೂರು",
        "minPrice": 2900, "modalPrice": 2900, "maxPrice": 2900,
        "date": "09 Nov 2026",
    },
    {
        "cropKey": "Potato", "cropEn": "Potato", "cropKn": "ಆಲೂಗಡ್ಡೆ",
        "mandiEn": "Shivamogga APMC", "mandiKn": "ಶಿವಮೊಗ್ಗ ಎಪಿಎಂಸಿ",
        "districtEn": "Shivamogga", "districtKn": "ಶಿವಮೊಗ್ಗ",
        "minPrice": 1800, "modalPrice": 2200, "maxPrice": 2600,
        "date": "11 Nov 2026",
    },
    {
        "cropKey": "Potato", "cropEn": "Potato", "cropKn": "ಆಲೂಗಡ್ಡೆ",
        "mandiEn": "Hubballi APMC", "mandiKn": "ಹುಬ್ಬಳ್ಳಿ ಎಪಿಎಂಸಿ",
        "districtEn": "Dharwad", "districtKn": "ಧಾರವಾಡ",
        "minPrice": 1400, "modalPrice": 1600, "maxPrice": 1800,
        "date": "16 Nov 2026",
    },
]


@app.get("/api/mandi-prices")
def get_karnataka_mandi_prices():
    if OGD_API_KEY and OGD_RESOURCE_URL:
        try:
            resp = requests.get(
                OGD_RESOURCE_URL,
                params={
                    "api-key": OGD_API_KEY,
                    "format": "json",
                    "limit": 30,
                    "filters[state]": "Karnataka",
                },
                timeout=8,
            )
            records = resp.json().get("records", [])
            if records:
                mapped = []
                for r in records:
                    crop = r.get("commodity", "Crop")
                    mapped.append({
                        "cropKey": crop,
                        "cropEn": crop,
                        "cropKn": crop,
                        "mandiEn": r.get("market", "Karnataka APMC"),
                        "mandiKn": r.get("market", "ಕರ್ನಾಟಕ ಎಪಿಎಂಸಿ"),
                        "districtEn": r.get("district", "Karnataka"),
                        "districtKn": r.get("district", "ಕರ್ನಾಟಕ"),
                        "minPrice": int(float(r.get("min_price", 0))),
                        "modalPrice": int(float(r.get("modal_price", 0))),
                        "maxPrice": int(float(r.get("max_price", 0))),
                        "date": r.get("arrival_date", ""),
                    })
                return {"source": "agmarknet_live", "rates": mapped}
        except Exception:
            pass

    return {"source": "fastapi_karnataka", "rates": FALLBACK_RATES}


# =============================================================================
# 3. MODULE 5: 7-DAY PRICE FORECAST (Ready for LSTM / GRU .keras model)
# =============================================================================
CROP_BASE_PRICES = {
    "Arecanut": 46789,
    "Onion": 4500,
    "Tomato": 2900,
    "Potato": 2200,
}

CROP_TRENDS = {
    "Arecanut": [0.005, 0.010, 0.014, 0.018, 0.022, 0.025, 0.030],
    "Onion": [0.010, 0.020, 0.035, 0.040, 0.045, 0.055, 0.060],
    "Tomato": [-0.020, -0.035, -0.050, -0.040, -0.060, -0.075, -0.080],
    "Potato": [0.000, 0.005, 0.008, 0.010, 0.012, 0.015, 0.018],
}


@app.get("/api/forecast/{crop}")
def get_7day_forecast(crop: str):
    base = CROP_BASE_PRICES.get(crop, 2500)
    changes = CROP_TRENDS.get(crop, [0.01, 0.01, 0.02, 0.02, 0.02, 0.03, 0.03])

    days = [
        {"day": f"Day {i}", "price": round(base * (1 + pct))}
        for i, pct in enumerate(changes, start=1)
    ]

    day7_price = days[-1]["price"]
    diff = day7_price - base
    trend = "UP" if diff > 0 else "DOWN"

    return {
        "crop": crop,
        "currentPrice": base,
        "day7Price": day7_price,
        "change": diff,
        "trend": trend,
        "forecast": days,
    }


# =============================================================================
# 4. MODULE 6: PRICE ALERTS, FCM TRIGGER & SCAN HISTORY
# =============================================================================
@app.get("/api/alerts")
def list_alerts():
    db = SessionLocal()
    try:
        rows = db.query(PriceAlertDB).order_by(PriceAlertDB.id.desc()).all()
        return {
            "alerts": [
                {"id": r.id, "crop": r.crop, "targetPrice": r.target_price}
                for r in rows
            ]
        }
    finally:
        db.close()


@app.post("/api/alerts")
def create_alert(payload: AlertCreate):
    db = SessionLocal()
    try:
        alert = PriceAlertDB(
            crop=payload.crop,
            target_price=payload.target_price,
            fcm_token=payload.fcm_token,
        )
        db.add(alert)
        db.commit()
        db.refresh(alert)
        return {"id": alert.id, "crop": alert.crop, "targetPrice": alert.target_price}
    finally:
        db.close()


@app.delete("/api/alerts/{alert_id}")
def delete_alert(alert_id: int):
    db = SessionLocal()
    try:
        row = db.query(PriceAlertDB).filter(PriceAlertDB.id == alert_id).first()
        if row:
            db.delete(row)
            db.commit()
        return {"deleted": True}
    finally:
        db.close()


@app.post("/api/alerts/check-and-notify")
def check_alerts_and_notify():
    if not firebase_admin._apps:
        return {"error": "firebase-key.json or FIREBASE_KEY_JSON not set."}

    db = SessionLocal()
    sent_count = 0
    try:
        current_prices = {r["cropKey"]: r["modalPrice"] for r in FALLBACK_RATES}
        alerts = db.query(PriceAlertDB).all()

        for alert in alerts:
            live_price = current_prices.get(alert.crop, 0)
            if live_price >= alert.target_price and alert.fcm_token:
                msg = messaging.Message(
                    notification=messaging.Notification(
                        title=f"{alert.crop} Price Alert!",
                        body=f"Karnataka mandi rate reached ₹{live_price}/qtl (target ₹{alert.target_price}).",
                    ),
                    token=alert.fcm_token,
                )
                messaging.send(msg)
                sent_count += 1

        return {"checked": len(alerts), "notificationsSent": sent_count}
    finally:
        db.close()


@app.get("/api/scans")
def list_scans():
    db = SessionLocal()
    try:
        rows = db.query(ScanHistoryDB).order_by(ScanHistoryDB.id.desc()).all()
        return {
            "scans": [
                {
                    "id": r.id,
                    "cropDisease": r.crop_disease,
                    "confidence": r.confidence,
                }
                for r in rows
            ]
        }
    finally:
        db.close()


@app.post("/api/scans")
def save_scan(payload: ScanCreate):
    db = SessionLocal()
    try:
        scan = ScanHistoryDB(
            crop_disease=payload.crop_disease,
            confidence=payload.confidence,
        )
        db.add(scan)
        db.commit()
        db.refresh(scan)
        return {
            "id": scan.id,
            "cropDisease": scan.crop_disease,
            "confidence": scan.confidence,
        }
    finally:
        db.close()


# =============================================================================
# 5. MODULE 2 & 3: AI LEAF PLANT IDENTIFICATION, DISEASE & SOLUTION
# =============================================================================
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")


@app.post("/api/diagnose-leaf")
async def diagnose_leaf(file: UploadFile = File(...)):
    image_bytes = await file.read()
    if not GEMINI_API_KEY:
        return {"error": "GEMINI_API_KEY is not set on the backend server."}

    prompt = (
        "You are an agricultural plant pathologist helping farmers in Karnataka, India. "
        "Analyze this leaf photo carefully and return ONLY valid JSON with these exact keys:\n"
        '{"plantEn": "...", "plantKn": "...", '
        '"diseaseEn": "...", "diseaseKn": "...", '
        '"confidence": 0.92, '
        '"isHealthy": false, '
        '"solutionEn": "Clear 2-3 step treatment & prevention advice.", '
        '"solutionKn": "ಕನ್ನಡದಲ್ಲಿ ಸ್ಪಷ್ಟ 2-3 ಹಂತದ ಚಿಕಿತ್ಸೆ ಮತ್ತು ತಡೆಗಟ್ಟುವ ಸಲಹೆ."}\n'
        "If the image is NOT a plant leaf or is too blurry, set plantEn to 'Not a clear leaf' "
        "and confidence below 0.50."
    )

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=[
                types.Part.from_bytes(
                    data=image_bytes,
                    mime_type=file.content_type or "image/jpeg",
                ),
                prompt,
            ],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
            ),
        )

        raw_text = (response.text or "").strip().removeprefix("```json").removesuffix("```").strip()
        result = json.loads(raw_text)

        db = SessionLocal()
        try:
            scan = ScanHistoryDB(
                crop_disease=f"{result.get('plantEn', 'Unknown')} - {result.get('diseaseEn', 'Unknown')}",
                confidence=float(result.get("confidence", 0.0)),
            )
            db.add(scan)
            db.commit()
        finally:
            db.close()

        return result
    except Exception as e:
        return {"error": f"AI Error: {str(e)}"}


# =============================================================================
# 6. AI KRISHI SAHAYAK CHATBOT (Crop Prices, Diseases & Advice)
# =============================================================================
class ChatRequest(BaseModel):
    message: str
    lang: str = "en"


@app.post("/api/chat")
def farmer_ai_chat(payload: ChatRequest):
    if not GEMINI_API_KEY:
        return {"reply": "GEMINI_API_KEY is not set on the server."}

    price_summary = ", ".join(
        f"{r['cropEn']} at {r['mandiEn']} ({r['districtEn']}): Modal ₹{r['modalPrice']}/qtl (Min ₹{r['minPrice']})"
        for r in FALLBACK_RATES
    )

    lang_instruction = (
        "Reply clearly in simple Kannada (ಕನ್ನಡ) suitable for Karnataka farmers."
        if payload.lang == "kn"
        else "Reply clearly in simple English suitable for Karnataka farmers."
    )

    system_prompt = (
        "You are Krishi Mitra, a helpful agricultural advisor for farmers in Karnataka, India. "
        f"{lang_instruction} Keep answers practical, concise (3-5 short sentences or bullet points), "
        "and focused on crop diseases, safe treatment/prevention, and mandi selling decisions. "
        "If chemical dosage is asked, remind them to confirm exact dosage at their local Raitha Samparka Kendra (RSK).\n"
        f"Reference Karnataka mandi prices: {price_summary}"
    )

    try:
        client = genai.Client(api_key=GEMINI_API_KEY)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=[system_prompt, f"Farmer question: {payload.message}"],
        )
        return {"reply": response.text or "No response generated."}
    except Exception as e:
        return {"reply": f"AI Error: {str(e)}"}