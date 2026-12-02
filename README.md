# ♻️ WroCycle — Wrocław Dorm Waste Assistant

An AI-powered, bilingual (**PL / EN**) waste sorting web app built for university students living in Wrocław dormitories. Follows official **Ekosystem Wrocław** municipal sorting guidelines and Poland's **Kaucja** deposit return system.

---

## ✨ Features

- **Live Video AI Scanner (`/ws/live-scan`)** — Streams camera frames in real time to **Gemini 3.8 Live** (`bidiGenerateContent`) via WebSocket and displays instant bin color + action overlays.
- **Photo Upload & Snapshot Classification (`POST /api/classify`)** — Classifies uploaded photos via Google Gemini (`gemma-4-26b-a4b-it` with automatic fallback to `gemini-2.5-flash` / `gemini-2.5-flash-lite`) or OpenAI (`gpt-4o-mini`).
- **Interactive Sorting Game (`/game`)** — Mobile-first Tinder-style swipe game where you sort waste into Yellow, Blue, Green, and Black bins against the clock.
- **Wrocław E-Recycling & PSZOK Map** — Embedded map with pins for active Wrocław PSZOK locations (Michalczyka, Szwajcarska), nearby PWr drop-off points, geolocation-based nearest-point finder, and direct Google Maps navigation links.
- **Bilingual Blog (`/blog`)** — Responsive blog layout with PL/EN language switching.
- **Streamlit & CLI Modes** — Includes [waste_classifier_app.py](waste_classifier_app.py) (Streamlit UI) and [waste_classifier_cli.py](waste_classifier_cli.py) (local webcam/file CLI).

---

## 🗂️ Wrocław Waste Fractions Supported

| Bin / Action | Fraction | Examples |
|---|---|---|
| 🟨 **YELLOW** | Plastics & Metals | PET bottles, soda cans, Tetra Pak cartons, metal lids |
| 🟦 **BLUE** | Paper | Clean cardboard, notebooks, paper bags *(no greasy pizza boxes)* |
| 🟩 **GREEN** | Glass | Beverage bottles, glass jars *(no lids, ceramics, or drinking glasses)* |
| 🟫 **BROWN** | Bio-Waste | Fruit/veg peels, coffee grounds, eggshells *(no meat or bones)* |
| ⬛ **BLACK** | Mixed Waste | Greasy pizza boxes, kebab foil, receipts, tissues, ceramics |
| 🟧 **STORE RETURN** | Kaucja (Deposit) | Uncrushed returnable bottles & cans with deposit symbol |
| 🟥 **RED** | Special (E-Waste / Clothes) | Batteries, chargers, small electronics, textiles (take to PSZOK) |

---

## 🚀 Quick Start (Local)

### 1. Install Dependencies
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure Environment Variables
Create a `.env` file in the project root:
```env
GEMINI_API_KEY=your_google_ai_studio_key
GEMINI_MODEL=gemma-4-26b-a4b-it
# Optional overrides:
# GEMINI_LIVE_MODEL=gemini-3.8-live
# OPENAI_API_KEY=your_openai_key
# CLASSIFIER_BACKEND=openai
```

### 3. Run the FastAPI Web App
```bash
python main.py
```
Open **http://localhost:8000** (or **http://127.0.0.1:8000**).

- `/` — Home, Live AI Scanner, 5 Pillars, Wrocław E-Recycling Map
- `/game` — Swipe Sorting Game
- `/blog` — Eco-Blog
- `/api/health` — API & model status

### Alternative Runners
```bash
# Streamlit app
streamlit run waste_classifier_app.py

# CLI (webcam or image file)
python waste_classifier_cli.py [optional_image_path]
```

---

## ☁️ Deployment (Render)

This repository includes a [render.yaml](render.yaml) Blueprint:
1. Push to GitHub (`main` branch).
2. In Render Dashboard, select **New + → Blueprint** and connect the repository.
3. Add your `GEMINI_API_KEY` when prompted and click **Deploy Blueprint**.

A [Dockerfile](Dockerfile) (port `7860`) is also included for container-based hosts.

---

## 📁 Project Structure

```text
├── main.py                        # FastAPI server, page routes, /api/classify, /ws/live-scan
├── classifier_service.py          # Gemini & OpenAI vision classifier with fallback retries
├── stitch_screens/
│   ├── wrocycle_home.html         # Mobile-first home, live scanner UI, & Wrocław e-waste map
│   ├── wrocycle_game.html         # Mobile swipe sorting game
│   └── wrocycle_blog.html         # Bilingual blog page
├── waste_classifier_app.py        # Streamlit web app
├── waste_classifier_cli.py        # OpenCV + CLI classifier
├── index.html                     # Standalone DormSort WRO quick-lookup prototype
├── render.yaml                    # Render Blueprint config
├── Dockerfile                     # Container config (port 7860)
└── requirements.txt               # Python dependencies
```
