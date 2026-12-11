const $=id=>document.getElementById(id);
function icon(c){return /뇌우/.test(c)?'⛈️':/눈/.test(c)?'❄️':/비|소나기|이슬비|빗방울/.test(c)?'🌧️':/안개/.test(c)?'🌫️':/흐림/.test(c)?'☁️':/구름/.test(c)?'⛅':'☀️'}
async function load(){
 const w=await (await fetch('/api/weather')).json();
 $('s-temp').textContent=w.temperature+'°C';$('s-hum').textContent=w.humidity+'%';
 $('s-wind').textContent=w.wind_speed+' km/h';$('s-cond').textContent=w.condition;
 $('temp').textContent=w.temperature+'°C';$('cond').textContent=w.condition;$('icon').textContent=icon(w.condition);
 $('meta').textContent=w.location+' · '+w.source+' · '+w.updated;
 if(!w.trend.length){$('chart').innerHTML='';logs();return}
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
