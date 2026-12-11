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
from fastapi import FastAPI, HTTPException, Query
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
                   timestamp TEXT NOT NULL,
                   region TEXT NOT NULL DEFAULT 'seoul'
               )"""
        )
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(weather_logs)")]
        if "region" not in cols:  # 기존 DB 마이그레이션
            conn.execute("ALTER TABLE weather_logs ADD COLUMN region TEXT NOT NULL DEFAULT 'seoul'")


def save_weather(temperature: float, condition: str, region: str = "seoul") -> int:
    """값은 항상 파라미터 바인딩(?)으로 전달 -> SQL 인젝션 방지."""
    with db_connect() as conn:
        cur = conn.execute(
            "INSERT INTO weather_logs (temperature, condition, timestamp, region) VALUES (?, ?, ?, ?)",
            (float(temperature), str(condition), datetime.now().isoformat(timespec="seconds"), region),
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

# 지역별 기상청 격자 좌표
SOURCE_NAME = "Korea Meteorological Administration (KMA)"
DEFAULT_REGION = "seoul"
# id: (표시명, 기상청 격자 nx, ny)
REGIONS = {
    "seoul": ("서울", 55, 127),
    "incheon": ("인천", 55, 124),
    "suwon": ("수원", 60, 121),
    "chuncheon": ("춘천", 73, 134),
    "gangneung": ("강릉", 92, 131),
    "daejeon": ("대전", 67, 100),
    "sejong": ("세종", 66, 103),
    "jeonju": ("전주", 63, 89),
    "gwangju": ("광주", 58, 74),
    "daegu": ("대구", 89, 90),
    "ulsan": ("울산", 102, 84),
    "busan": ("부산", 98, 76),
    "jeju": ("제주", 52, 38),
}
KMA_BASE_URL = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0"
KMA_API_KEY = os.getenv("KMA_API_KEY", "")  # 환경변수 / .env 에서만 읽음 (코드에 하드코딩 금지)

AGENT_LOGS: list[dict] = []
_last_good: dict[str, dict] = {}  # region id -> 마지막 KMA 정상 응답 (실패 시 폴백용)
_cache: dict[str, dict] = {}  # region id -> {"t": ts, "data": {...}}


def log(msg: str, level: str = "INFO") -> None:
    AGENT_LOGS.append({"time": datetime.now().strftime("%H:%M:%S"), "level": level, "msg": msg})
    del AGENT_LOGS[:-50]


def _scrub(text: str) -> str:
    """로그/에러 메시지에 인증키가 노출되지 않도록 마스킹."""
    return text.replace(KMA_API_KEY, "***") if KMA_API_KEY else text


def _kma_get(endpoint: str, base_date: str, base_time: str, rows: int, nx: int, ny: int) -> list[dict]:
    try:
        r = requests.get(
            f"{KMA_BASE_URL}/{endpoint}",
            params={"serviceKey": KMA_API_KEY, "pageNo": 1, "numOfRows": rows, "dataType": "JSON",
                    "base_date": base_date, "base_time": base_time, "nx": nx, "ny": ny},
            timeout=8,
        )
    except requests.RequestException as e:  # 예외 메시지에 요청 URL(키 포함)이 들어갈 수 있어 유형만 기록
        raise RuntimeError(f"기상청 호출 실패({type(e).__name__})") from None
    if r.status_code != 200:  # raise_for_status는 URL(키 포함)을 메시지에 넣으므로 사용하지 않음
        hint = " (403: 키 미등록/만료/승인대기 - 코드 문제 아님)" if r.status_code == 403 else ""
        raise RuntimeError(f"기상청 HTTP {r.status_code}{hint}")
    try:
        body = r.json()["response"]
        code = body["header"]["resultCode"]
    except (ValueError, KeyError, TypeError):  # 인증 오류 시 XML 등 비JSON/스키마 불일치
        raise RuntimeError(f"기상청 응답 형식 오류: {_scrub(r.text[:160])}") from None
    if code != "00":
        raise RuntimeError(f"기상청 오류 {code}: {body['header'].get('resultMsg', '')}")
    try:
        items = body["body"]["items"]["item"]
    except (KeyError, TypeError):  # NODATA 등으로 items가 비어 있는 경우
        raise RuntimeError("기상청 응답에 items 없음") from None
    if isinstance(items, dict):
        items = [items]
    if not items:
        raise RuntimeError("기상청 응답 items 비어 있음")
    return items


def fetch_kma_weather(nx: int, ny: int) -> dict:
    """기상청 초단기실황(현재 기온/습도/풍속/강수형태) + 초단기예고(하늘상태, 6시간 기온 추이)."""
    now = datetime.now()
    # 실황: 매시 정각 생성, 40분 이후 제공
    t = now - timedelta(minutes=40)
    ncst = {i["category"]: i["obsrValue"]
            for i in _kma_get("getUltraSrtNcst", t.strftime("%Y%m%d"), f"{t.hour:02d}00", 10, nx, ny)}
    # 초단기예보(하늘상태, 6시간 기온 추이): 보조 데이터 - 실패해도 실황은 유지
    ordered: list = []
    try:
        t = now - timedelta(minutes=45)  # 매시 30분 생성, 45분 이후 제공
        slots: dict = {}
        for i in _kma_get("getUltraSrtFcst", t.strftime("%Y%m%d"), f"{t.hour:02d}30", 60, nx, ny):
            slots.setdefault((i["fcstDate"], i["fcstTime"]), {})[i["category"]] = i["fcstValue"]
        ordered = sorted(slots.items())
    except Exception as e:
        log(f"초단기예보 조회 실패(실황은 정상): {_scrub(str(e))}", "WARN")

    pty = {"1": "비", "2": "비/눈", "3": "눈", "5": "빗방울", "6": "빗방울/눈날림", "7": "눈날림"}
    sky = {"1": "맑음", "3": "구름많음", "4": "흐림"}
    first = ordered[0][1] if ordered else {}
    code = ncst.get("PTY", "0")
    condition = pty.get(code) or sky.get(first.get("SKY", ""), "맑음")

    trend = [{"time": f"{k[1][:2]}:{k[1][2:]}", "temp": float(v["T1H"])} for k, v in ordered if "T1H" in v]
    return {"temperature": float(ncst["T1H"]), "humidity": float(ncst["REH"]),
            "wind_speed": float(ncst["WSD"]), "condition": condition, "trend": trend}


def get_weather(region: str = DEFAULT_REGION, force: bool = False) -> dict:
    name, nx, ny = REGIONS[region]
    hit = _cache.get(region)
    if not force and hit and time.time() - hit["t"] < 300:
        return hit["data"]
    data, source = None, ""
    if KMA_API_KEY:
        try:
            data, source = fetch_kma_weather(nx, ny), SOURCE_NAME
        except Exception as e:
            log(f"[{name}] {SOURCE_NAME} 호출 실패: {_scrub(str(e))}", "WARN")
    else:
        log("KMA_API_KEY 미설정 (.env 확인)", "WARN")
    if data is None and region in _last_good:  # KMA 실패 시 마지막 정상값 재사용 (DB 재저장 안 함)
        data = dict(_last_good[region])
        source = "cache"
        log(f"[{name}] KMA 실패 - 마지막 정상값 사용 (기준 {data.get('updated')})", "WARN")
        data["stale_since"] = data.get("stale_since") or data.get("updated")
        data.pop("record_id", None)
    if data is None:  # 캐시도 없으면 샘플 데이터 (DB에는 저장하지 않음)
        data = {"temperature": 18.0, "humidity": 55.0, "wind_speed": 2.5, "condition": "샘플 데이터",
                "trend": [{"time": f"{h:02d}:00", "temp": 15 + (h % 12) * 0.6} for h in range(12)]}
        source = "fallback"
    if source == SOURCE_NAME:
        data.pop("stale_since", None)
        data.update(region=region, location=name, source=source, updated=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    else:  # cache/fallback: updated(마지막 정상 시각)는 유지, 출처만 갱신
        data.update(region=region, location=name, source=source)
        data.setdefault("updated", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    _cache[region] = {"t": time.time(), "data": data}
    if source == SOURCE_NAME:
        _last_good[region] = dict(data)
        try:
            data["record_id"] = save_weather(data["temperature"], data["condition"], region)
        except sqlite3.Error as e:
            log(f"DB 저장 실패: {e}", "WARN")
    log(f"[{name}] 기상 데이터 수신 [{source}]: {data['temperature']}°C, {data['condition']}")
    return data


def valid_region(region: str) -> str:
    if region not in REGIONS:
        raise HTTPException(status_code=404, detail=f"알 수 없는 지역: {region}")
    return region


@app.get("/api/regions")
def api_regions():
    return {"default": DEFAULT_REGION,
            "items": [{"id": k, "name": v[0]} for k, v in REGIONS.items()]}


@app.get("/api/weather")
def api_weather(region: str = DEFAULT_REGION, refresh: bool = False):
    return get_weather(valid_region(region), force=refresh)


@app.get("/api/history")
def api_history(region: str | None = None, limit: int = Query(20, ge=1, le=500), offset: int = Query(0, ge=0)):
    """DB에 적재된 기상 기록을 최신순으로 조회. region 지정 시 해당 지역만."""
    where, args = ("WHERE region = ?", [valid_region(region)]) if region else ("", [])
    with db_connect() as conn:
        rows = conn.execute(
            f"SELECT id, temperature, condition, timestamp, region FROM weather_logs {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        ).fetchall()
        total = conn.execute(f"SELECT COUNT(*) FROM weather_logs {where}", args).fetchone()[0]
    return {"total": total, "items": [dict(r) for r in rows]}


@app.get("/api/logs")
def api_logs():
    return AGENT_LOGS


class ReportRequest(BaseModel):
    title: str = "Daily Weather Report"
    region: str = DEFAULT_REGION


@app.post("/api/sync")
def api_sync(region: str = DEFAULT_REGION):
    w = get_weather(valid_region(region), force=True)
    log(f"[{w['location']}] 수동 데이터 동기화 완료")
    return {"ok": True, "weather": w}


@app.post("/api/report")
def api_report(req: ReportRequest):
    w = get_weather(valid_region(req.region))
    log(f"[{w['location']}] 리포트 생성: {req.title}")
    return {"ok": True, "title": req.title,
            "summary": f"{w['location']} 현재 {w['temperature']}°C, {w['condition']}, 습도 {w['humidity']}%, 풍속 {w['wind_speed']}km/h"}


@app.get("/")
def index():
    return FileResponse(FRONTEND_DIR / "index.html")
