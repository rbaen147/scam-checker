# ScamShield: Multilingual AI Scam Checker

Scam messages are hard to spot, especially for older and non-English speakers. Paste a message or screenshot and get an instant verdict, the red flags, and what to do next, in English, Malay, or Chinese.

**Track:** AI + Cybersecurity

## Features
- Verdict: **safe / suspicious / scam**, with a 0-100 risk score
- Plain-language red flags and next steps
- Works in English, Bahasa Malaysia and 中文 (auto-detects, or choose the answer language)
- Screenshot upload and paste (Ctrl+V)
- Malaysia-specific reporting: NSRC 997, Semak Mule, MCMC
- Treats the checked message as untrusted data (prompt-injection resistant)

## Run locally
```bash
git clone https://github.com/<your-username>/scam-checker.git
cd scam-checker
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                               # then add your ANTHROPIC_API_KEY
uvicorn backend.app:app --reload
```
Open http://127.0.0.1:8000

## Structure
```
backend/app.py       FastAPI endpoint POST /api/check
backend/prompts.py   scam-analysis system prompt
frontend/index.html  single-page UI
docs/DEMO.md         60-second demo script
```

## How it works
1. The UI sends text and/or an image to `/api/check`.
2. The backend calls Claude with a strict JSON schema and a Malaysia-focused prompt.
3. The response is validated and rendered as a verdict card.

## Team
- Add names here

## License
MIT
