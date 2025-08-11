import os
import re
import json
from collections import defaultdict
from datetime import datetime
import requests
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles

load_dotenv()

app = FastAPI(title="Weather App ")

# templates & static
templates = Jinja2Templates(directory="templates")
if not os.path.isdir("static"):
    os.makedirs("static", exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")

ZIP_RE = re.compile(r"^\d{5}(-\d{4})?$")  # US ZIP formats: 12345 or 12345-6789

def resolve_location(location: str, api_key: str):
    """
    Accepts: city/landmark, ZIP, or 'lat,lon'
    Returns: (lat, lon, place_name)
    """
    location = location.strip()

    # 1) GPS "lat,lon"
    if "," in location and not location.endswith(","):
        parts = location.split(",", 1)
        try:
            lat = float(parts[0].strip())
            lon = float(parts[1].strip())
            return lat, lon, f"{lat},{lon}"
        except ValueError:
            pass  # fall through to other methods

    # 2) ZIP (default to US unless user gives country code)
    if ZIP_RE.match(location) or ("," in location and location.split(",", 1)[0].strip().isdigit()):
        zip_param = location if "," in location else f"{location},US"
        r = requests.get(
            "http://api.openweathermap.org/geo/1.0/zip",
            params={"zip": zip_param, "appid": api_key},
            timeout=10,
        )
        if r.status_code == 200:
            data = r.json()
            lat, lon = data["lat"], data["lon"]
            place = f'{data.get("name","")}, {data.get("country","")}'.strip(", ")
            return lat, lon, place

    # 3) City / Town / Landmark
    r = requests.get(
        "http://api.openweathermap.org/geo/1.0/direct",
        params={"q": location, "limit": 1, "appid": api_key},
        timeout=10,
    )
    arr = r.json()
    if arr:
        entry = arr[0]
        lat, lon = entry["lat"], entry["lon"]
        name = entry.get("name") or location
        state = entry.get("state", "")
        country = entry.get("country", "")
        pieces = [p for p in [name, state, country] if p]
        return lat, lon, ", ".join(pieces)

    raise HTTPException(status_code=404, detail="Location not found. Try 'city, country' or a ZIP like '80521,US'.")

def fetch_weather(lat: float, lon: float, api_key: str):
    cur = requests.get(
        "https://api.openweathermap.org/data/2.5/weather",
        params={"lat": lat, "lon": lon, "appid": api_key, "units": "metric"},
        timeout=10,
    ).json()

    fc = requests.get(
        "https://api.openweathermap.org/data/2.5/forecast",
        params={"lat": lat, "lon": lon, "appid": api_key, "units": "metric"},
        timeout=10,
    ).json()

    return cur, fc

def summarize_forecast(fc_json):
    """
    Turn 3-hour forecast into daily min/max + dominant sky for up to 5 days.
    """
    buckets = defaultdict(list)
    for item in fc_json.get("list", []):
        day = datetime.utcfromtimestamp(item["dt"]).strftime("%Y-%m-%d")
        buckets[day].append(item)

    days = []
    for day, items in list(buckets.items())[:5]:
        temps = [x["main"]["temp"] for x in items if "main" in x]
        labels = [x["weather"][0]["main"] for x in items if x.get("weather")]
        icon_codes = [x["weather"][0]["icon"] for x in items if x.get("weather")]
        main = max(set(labels), key=labels.count) if labels else ""
        icon = max(set(icon_codes), key=icon_codes.count) if icon_codes else "01d"
        days.append({
            "date": day,
            "min": round(min(temps), 1) if temps else None,
            "max": round(max(temps), 1) if temps else None,
            "main": main,
            "icon": f"https://openweathermap.org/img/wn/{icon}@2x.png"
        })
    return days

@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    # Simple homepage with form; HTML in template
    return templates.TemplateResponse("index.html", {"request": request})

@app.get("/health")
def health():
    return {"status": "ok"}

# JSON API (useful for debugging)
@app.get("/api/weather")
def api_weather(location: str = Query(..., description="City/ZIP or 'lat,lon'")):
    api_key = os.getenv("OPENWEATHER_API_KEY")
    if not api_key:
        raise HTTPException(500, "Missing OPENWEATHER_API_KEY in environment")
    lat, lon, place = resolve_location(location, api_key)
    current, forecast = fetch_weather(lat, lon, api_key)
    return {"place": place, "lat": lat, "lon": lon, "current": current, "forecast": forecast}

# HTML view
@app.get("/view", response_class=HTMLResponse)
def view(request: Request, location: str):
    api_key = os.getenv("OPENWEATHER_API_KEY")
    if not api_key:
        return templates.TemplateResponse("error.html", {"request": request, "message": "Missing OPENWEATHER_API_KEY"})

    try:
        lat, lon, place = resolve_location(location, api_key)
        current, forecast = fetch_weather(lat, lon, api_key)
        daily = summarize_forecast(forecast)
        icon_now = None
        try:
            icon_now = current["weather"][0]["icon"]
        except Exception:
            icon_now = "01d"

        return templates.TemplateResponse(
            "view.html",
            {
                "request": request,
                "place": place,
                "lat": lat,
                "lon": lon,
                "current": current,
                "now_icon_url": f"https://openweathermap.org/img/wn/{icon_now}@2x.png",
                "days": daily,
            },
        )
    except HTTPException as e:
        return templates.TemplateResponse("error.html", {"request": request, "message": e.detail})
    except Exception as e:
        return templates.TemplateResponse("error.html", {"request": request, "message": str(e)})

# Endpoint used by the "Use My Location" button (lat/lon from browser)
@app.get("/from-coords")
def from_coords(lat: float, lon: float):
    api_key = os.getenv("OPENWEATHER_API_KEY")
    if not api_key:
        raise HTTPException(500, "Missing OPENWEATHER_API_KEY in environment")
    # round to 5 decimals to keep URL short
    loc = f"{round(lat,5)},{round(lon,5)}"
    return RedirectResponse(url=f"/view?location={loc}")
