"""myAISky - AI Weather & Agent Monitoring Dashboard (1교시 백엔드)

실행:
    pip install -r requirements.txt
    uvicorn app:app --reload --host 127.0.0.1 --port 8000
샌드박스:
    uvicorn app:app --host 0.0.0.0 --port 8000
"""
import os
import time
from datetime import datetime
from pathlib import Path

import requests
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
app = FastAPI(title="myAISky")
app.mount("/images", StaticFiles(directory=BASE_DIR / "images"), name="images")

# 기본 위치: 서울
LAT, LON = 37.5665, 126.9780
KMA_API_KEY = os.getenv("KMA_API_KEY", "")  # 공공데이터포털 기상청 단기예보 서비스 키 (선택)

WMO = {0: "맑음", 1: "대체로 맑음", 2: "구름 조금", 3: "흐림", 45: "안개", 48: "안개",
       51: "이슬비", 53: "이슬비", 55: "이슬비", 61: "비", 63: "비", 65: "강한 비",
       71: "눈", 73: "눈", 75: "강한 눈", 80: "소나기", 81: "소나기", 82: "강한 소나기",
       95: "뇌우", 96: "뇌우", 99: "뇌우"}

AGENT_LOGS: list[dict] = []
_cache: dict = {"t": 0, "data": None}


def log(msg: str, level: str = "INFO") -> None:
    AGENT_LOGS.append({"time": datetime.now().strftime("%H:%M:%S"), "level": level, "msg": msg})
    del AGENT_LOGS[:-50]


def fetch_kma_weather(nx: int = 60, ny: int = 127) -> dict:
    """기상청 초단기실황 API 초안 (nx, ny = 서울 격자). KMA_API_KEY 필요."""
    now = datetime.now()
    base_hour = now.hour if now.minute >= 45 else now.hour - 1  # 정시 데이터는 45분 이후 제공
    base_hour = max(base_hour, 0)
    r = requests.get(
        "http://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getUltraSrtNcst",
        params={"serviceKey": KMA_API_KEY, "pageNo": 1, "numOfRows": 10, "dataType": "JSON",
                "base_date": now.strftime("%Y%m%d"), "base_time": f"{base_hour:02d}00",
                "nx": nx, "ny": ny},
        timeout=8,
    )
    r.raise_for_status()
    items = r.json()["response"]["body"]["items"]["item"]
    v = {i["category"]: i["obsrValue"] for i in items}
    pty = {"0": "맑음", "1": "비", "2": "비/눈", "3": "눈", "5": "빗방울", "6": "빗방울눈날림", "7": "눈날림"}
    return {"temperature": float(v["T1H"]), "humidity": float(v["REH"]),
            "wind_speed": float(v["WSD"]), "condition": pty.get(v.get("PTY", "0"), "맑음")}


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
    try:
        data, source = fetch_open_meteo(), "Open-Meteo"
        if KMA_API_KEY:  # 키가 있으면 기상청 실황으로 현재값 덮어쓰기
            data.update(fetch_kma_weather())
            source = "KMA + Open-Meteo"
    except Exception as e:  # 네트워크/키 오류 시 샘플 데이터로 대체
        log(f"날씨 API 실패: {e}", "WARN")
        data = {"temperature": 18.0, "humidity": 55.0, "wind_speed": 2.5, "condition": "샘플 데이터",
                "trend": [{"time": f"{h:02d}:00", "temp": 15 + (h % 12) * 0.6} for h in range(12)]}
        source = "fallback"
    data.update(location="Seoul", source=source, updated=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    _cache.update(t=time.time(), data=data)
    log(f"기상 데이터 수신 ({source}): {data['temperature']}°C, {data['condition']}")
    return data


@app.get("/api/weather")
def api_weather(refresh: bool = False):
    return get_weather(force=refresh)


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


HTML = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>myAISky</title>
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100vh;font-family:'Segoe UI','Apple SD Gothic Neo','Malgun Gothic',sans-serif;color:#3b3a36;
background:url('/images/sky.jpg') center/cover no-repeat fixed;background-size:cover;background-position:center;background-attachment:fixed;padding:32px 16px}
.container{max-width:1100px;margin:0 auto;background:rgba(248,245,238,.92);border-radius:24px;padding:28px 32px;box-shadow:0 12px 40px rgba(40,50,70,.25)}
header{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px}
h1{margin:0;font-size:2rem;letter-spacing:-.5px}.sub{color:#7a766c;margin-top:2px}
.badge{background:#e3f1e4;color:#2f6b3a;padding:8px 16px;border-radius:999px;font-weight:600;font-size:.9rem}
.badge::before{content:"";display:inline-block;width:9px;height:9px;border-radius:50%;background:#3fb55a;margin-right:8px;animation:p 1.6s infinite}
@keyframes p{50%{opacity:.3}}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;margin:22px 0}
.stat,.card{background:#fff;border-radius:16px;padding:16px 18px;box-shadow:0 4px 14px rgba(0,0,0,.06)}
.stat small{color:#8a8578}.stat b{display:block;font-size:1.7rem;margin-top:4px}
.main{display:grid;grid-template-columns:3fr 2fr;gap:18px}
@media(max-width:800px){.main{grid-template-columns:1fr}}
h2{margin:0 0 12px;font-size:1.1rem}
.big{font-size:3rem;font-weight:700}
.logs{background:#2b2d31;color:#d8dadf;border-radius:16px;padding:18px;font-family:Consolas,monospace;font-size:.82rem;height:100%;min-height:260px;max-height:340px;overflow:auto}
.logs h2{color:#fff;font-family:inherit}.logs div{margin-bottom:6px}.logs .t{color:#7d8590}.logs .WARN{color:#e8b04a}
.panel{margin-top:18px;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
button{border:0;border-radius:12px;padding:11px 20px;font-size:.95rem;cursor:pointer;background:#3d5a80;color:#fff}
button.alt{background:#e8e2d3;color:#3b3a36}button:hover{filter:brightness(1.1)}
#out{color:#6a6659;font-size:.9rem}
</style></head><body>
<div class="container">
<header><div><h1>myAISky</h1><div class="sub">AI Weather &amp; Agent Monitoring Dashboard</div></div>
<div class="badge">24/7 Sandbox Active</div></header>
<section class="stats">
<div class="stat"><small>기온</small><b id="s-temp">-</b></div>
<div class="stat"><small>습도</small><b id="s-hum">-</b></div>
<div class="stat"><small>풍속</small><b id="s-wind">-</b></div>
<div class="stat"><small>상태</small><b id="s-cond">-</b></div></section>
<section class="main">
<div class="card"><h2>실시간 기상 데이터 분석</h2>
<div><span class="big" id="temp">-</span> <span id="cond"></span></div>
<div class="sub" id="meta"></div>
<h2 style="margin-top:18px">온도 트렌드 (12시간)</h2><svg id="chart" viewBox="0 0 500 160" width="100%"></svg></div>
<div class="logs"><h2>AI 에이전트 실시간 로그</h2><div id="logs"></div></div></section>
<section class="card panel" style="margin-top:18px"><h2 style="margin:0">Manual Control Panel</h2>
<button onclick="act('/api/sync')">데이터 동기화</button>
<button class="alt" onclick="act('/api/report',{title:'Daily Weather Report'})">리포트 생성</button><span id="out"></span></section>
</div>
<script>
const $=id=>document.getElementById(id);
async function load(){
 const w=await (await fetch('/api/weather')).json();
 $('s-temp').textContent=w.temperature+'°C';$('s-hum').textContent=w.humidity+'%';
 $('s-wind').textContent=w.wind_speed+' km/h';$('s-cond').textContent=w.condition;
 $('temp').textContent=w.temperature+'°C';$('cond').textContent=w.condition;
 $('meta').textContent=w.location+' · '+w.source+' · '+w.updated;
 const t=w.trend.map(p=>p.temp),mn=Math.min(...t),mx=Math.max(...t),r=(mx-mn)||1;
 const pts=t.map((v,i)=>[20+i*(460/(t.length-1||1)),120-(v-mn)/r*90]);
 $('chart').innerHTML='<polyline fill="none" stroke="#3d5a80" stroke-width="3" points="'+pts.map(p=>p.join(',')).join(' ')+'"/>'
  +pts.map((p,i)=>'<circle cx="'+p[0]+'" cy="'+p[1]+'" r="3.5" fill="#3d5a80"/>'+(i%3==0?'<text x="'+p[0]+'" y="150" font-size="11" text-anchor="middle" fill="#8a8578">'+w.trend[i].time+'</text><text x="'+p[0]+'" y="'+(p[1]-9)+'" font-size="11" text-anchor="middle" fill="#3b3a36">'+t[i]+'°</text>':'')).join('');
 logs();
}
async function logs(){const l=await (await fetch('/api/logs')).json();
 $('logs').innerHTML=l.map(e=>'<div class="'+e.level+'"><span class="t">['+e.time+']</span> '+e.msg+'</div>').join('');$('logs').scrollTop=1e9}
async function act(u,b){const r=await (await fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})})).json();
 $('out').textContent=r.summary||'동기화 완료';load()}
load();setInterval(load,60000);
</script></body></html>"""


@app.get("/", response_class=HTMLResponse)
def index():
    return HTML


if __name__ == "__main__":
    print("서버 실행 명령어:")
    print("  로컬     : uvicorn app:app --reload --host 127.0.0.1 --port 8000")
    print("  샌드박스 : uvicorn app:app --host 0.0.0.0 --port 8000")
    print("  접속     : http://127.0.0.1:8000  |  API: http://127.0.0.1:8000/api/weather")
