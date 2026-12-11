"""myAISky - AI Weather & Agent Monitoring Dashboard

실행 (프로젝트 루트에서):
    run.bat   또는   uvicorn backend.main:app --reload
샌드박스:
    uvicorn backend.main:app --host 0.0.0.0 --port 8000
"""
import os
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent / "frontend"
DB_PATH = BASE_DIR / "weather_logs.db"

app = FastAPI(title="myAISky")
app.mount("/images", StaticFiles(directory=FRONTEND_DIR / "images"), name="images")
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


# ---------- SQLite 적재 허브 ----------
def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """DB 파일과 테이블이 없으면 자동 생성."""
    with db_connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS weather_logs (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   temperature REAL NOT NULL,
                   condition TEXT NOT NULL,
                   timestamp TEXT NOT NULL
               )"""
        )


def save_weather(temperature: float, condition: str) -> int:
    """값은 항상 파라미터 바인딩(?)으로 전달 -> SQL 인젝션 방지."""
    with db_connect() as conn:
        cur = conn.execute(
            "INSERT INTO weather_logs (temperature, condition, timestamp) VALUES (?, ?, ?)",
            (float(temperature), str(condition), datetime.now().isoformat(timespec="seconds")),
        )
        return cur.lastrowid


init_db()



def load_env(path: Path) -> None:
    """프로젝트 루트의 .env(KEY=VALUE)를 환경변수로 로드. 이미 설정된 값은 덮어쓰지 않음."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env(BASE_DIR.parent / ".env")

# 위치: 서울 (기상청 격자 nx=55, ny=127)
LAT, LON = 37.5665, 126.9780
KMA_NX, KMA_NY = 55, 127
KMA_BASE_URL = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0"
KMA_API_KEY = os.getenv("KMA_API_KEY", "")  # 환경변수 / .env 에서만 읽음 (코드에 하드코딩 금지)

WMO = {0: "맑음", 1: "대체로 맑음", 2: "구름 조금", 3: "흐림", 45: "안개", 48: "안개",
       51: "이슬비", 53: "이슬비", 55: "이슬비", 61: "비", 63: "비", 65: "강한 비",
       71: "눈", 73: "눈", 75: "강한 눈", 80: "소나기", 81: "소나기", 82: "강한 소나기",
       95: "뇌우", 96: "뇌우", 99: "뇌우"}

AGENT_LOGS: list[dict] = []
_cache: dict = {"t": 0, "data": None}


def log(msg: str, level: str = "INFO") -> None:
    AGENT_LOGS.append({"time": datetime.now().strftime("%H:%M:%S"), "level": level, "msg": msg})
    del AGENT_LOGS[:-50]


def _scrub(text: str) -> str:
    """로그/에러 메시지에 인증키가 노출되지 않도록 마스킹."""
    return text.replace(KMA_API_KEY, "***") if KMA_API_KEY else text


def _kma_get(endpoint: str, base_date: str, base_time: str, rows: int) -> list[dict]:
    r = requests.get(
        f"{KMA_BASE_URL}/{endpoint}",
        params={"serviceKey": KMA_API_KEY, "pageNo": 1, "numOfRows": rows, "dataType": "JSON",
                "base_date": base_date, "base_time": base_time, "nx": KMA_NX, "ny": KMA_NY},
        timeout=8,
    )
    r.raise_for_status()
    try:
        body = r.json()["response"]
    except ValueError:  # 인증 오류 시 XML이 내려오는 경우
        raise RuntimeError(f"기상청 응답 오류: {_scrub(r.text[:160])}")
    if body["header"]["resultCode"] != "00":
        raise RuntimeError(f"기상청 오류 {body['header']['resultCode']}: {body['header']['resultMsg']}")
    return body["body"]["items"]["item"]


def fetch_kma_weather() -> dict:
    """기상청 초단기실황(현재 기온/습도/풍속/강수형태) + 초단기예고(하늘상태, 6시간 기온 추이)."""
    now = datetime.now()
    # 실황: 매시 정각 생성, 40분 이후 제공
    t = now - timedelta(minutes=40)
    ncst = {i["category"]: i["obsrValue"]
            for i in _kma_get("getUltraSrtNcst", t.strftime("%Y%m%d"), f"{t.hour:02d}00", 10)}
    # 초단기예보: 매시 30분 생성, 45분 이후 제공
    t = now - timedelta(minutes=45)
    fcst = _kma_get("getUltraSrtFcst", t.strftime("%Y%m%d"), f"{t.hour:02d}30", 60)
    slots: dict = {}
    for i in fcst:
        slots.setdefault((i["fcstDate"], i["fcstTime"]), {})[i["category"]] = i["fcstValue"]
    ordered = sorted(slots.items())

    pty = {"1": "비", "2": "비/눈", "3": "눈", "5": "빗방울", "6": "빗방울/눈날림", "7": "눈날림"}
    sky = {"1": "맑음", "3": "구름많음", "4": "흐림"}
    first = ordered[0][1] if ordered else {}
    code = ncst.get("PTY", "0")
    condition = pty.get(code) or sky.get(first.get("SKY", ""), "맑음")

    trend = [{"time": f"{k[1][:2]}:{k[1][2:]}", "temp": float(v["T1H"])} for k, v in ordered if "T1H" in v]
    return {"temperature": float(ncst["T1H"]), "humidity": float(ncst["REH"]),
            "wind_speed": float(ncst["WSD"]), "condition": condition, "trend": trend}


def fetch_open_meteo() -> dict:
    """키가 필요 없는 공개 날씨 데이터(Open-Meteo)."""
    r = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={"latitude": LAT, "longitude": LON, "timezone": "Asia/Seoul", "forecast_days": 2,
                "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
                "hourly": "temperature_2m"},
        timeout=8,
    )
    r.raise_for_status()
    j = r.json()
    c = j["current"]
    hours, temps = j["hourly"]["time"], j["hourly"]["temperature_2m"]
    start = next((i for i, t in enumerate(hours) if t >= c["time"]), 0)
    return {"temperature": c["temperature_2m"], "humidity": c["relative_humidity_2m"],
            "wind_speed": c["wind_speed_10m"], "condition": WMO.get(c["weather_code"], "알 수 없음"),
            "trend": [{"time": h[11:16], "temp": t} for h, t in zip(hours[start:start + 12], temps[start:start + 12])]}


def get_weather(force: bool = False) -> dict:
    if not force and _cache["data"] and time.time() - _cache["t"] < 300:
        return _cache["data"]
    data, source = None, ""
    if KMA_API_KEY:
        try:
            data, source = fetch_kma_weather(), "기상청 (KMA)"
        except Exception as e:
            log(f"기상청 API 실패, 대체 소스 사용: {_scrub(str(e))}", "WARN")
    else:
        log("KMA_API_KEY 미설정 - 대체 소스 사용", "WARN")
    if data is None:
        try:
            data, source = fetch_open_meteo(), "Open-Meteo (대체)"
        except Exception as e:
            log(f"Open-Meteo 실패: {_scrub(str(e))}", "WARN")
    if data is None:  # 모든 API 실패 시 샘플 데이터
        data = {"temperature": 18.0, "humidity": 55.0, "wind_speed": 2.5, "condition": "샘플 데이터",
                "trend": [{"time": f"{h:02d}:00", "temp": 15 + (h % 12) * 0.6} for h in range(12)]}
        source = "fallback"
    data.update(location="Seoul", source=source, updated=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    _cache.update(t=time.time(), data=data)
    if source != "fallback":
        try:
            data["record_id"] = save_weather(data["temperature"], data["condition"])
        except sqlite3.Error as e:
            log(f"DB 저장 실패: {e}", "WARN")
    log(f"기상 데이터 수신 ({source}): {data['temperature']}°C, {data['condition']}")
    return data


@app.get("/api/weather")
def api_weather(refresh: bool = False):
    return get_weather(force=refresh)


@app.get("/api/history")
def api_history(limit: int = Query(20, ge=1, le=500), offset: int = Query(0, ge=0)):
    """DB에 적재된 기상 기록을 최신순으로 조회."""
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT id, temperature, condition, timestamp FROM weather_logs ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM weather_logs").fetchone()[0]
    return {"total": total, "items": [dict(r) for r in rows]}


@app.get("/api/logs")
def api_logs():
    return AGENT_LOGS


class ReportRequest(BaseModel):
    title: str = "Daily Weather Report"


@app.post("/api/sync")
def api_sync():
    w = get_weather(force=True)
    log("수동 데이터 동기화 완료")
    return {"ok": True, "weather": w}


@app.post("/api/report")
def api_report(req: ReportRequest):
    w = get_weather()
    log(f"리포트 생성: {req.title}")
    return {"ok": True, "title": req.title,
            "summary": f"{w['location']} 현재 {w['temperature']}°C, {w['condition']}, 습도 {w['humidity']}%, 풍속 {w['wind_speed']}km/h"}


@app.get("/")
def index():
    return FileResponse(FRONTEND_DIR / "index.html")
