# -*- coding: utf-8 -*-
"""
رادار واي فاي بسيط بقوة الإشارة (RSSI) — من غير أي شريحة إضافية.
WiFi RSSI radar — no ESP32 needed, laptop WiFi only.

الفكرة: لما حد يتحرك بين اللابتوب والراوتر، قوة إشارة الواي فاي
بتتهز. السكربت ده بيقرأ قوة الإشارة كذا مرة في الثانية، وبيحسب
"نقطة حركة" من تذبذبها، وبيعرضها لايف في صفحة ويب.

التشغيل:
    python3 radar.py            (وضع حقيقي — لابتوب على واي فاي)
    python3 radar.py --demo     (وضع تجريبي — بيانات وهمية لعرض الواجهة)
بعدها افتح: http://localhost:8000

متطلبات: لابتوب فيه واي فاي ومتصل بالراوتر (مش كابل إيثرنت)،
وبايثون 3 فقط — مفيش مكتبات خارجية.
"""
import json
import math
import os
import platform
import random
import re
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8000
POLL_INTERVAL = 0.2          # ثانية بين كل قراءة
WINDOW = 60                  # ثواني معروضة في الرسم
CALIBRATION_SECONDS = 10     # أول 10 ثواني: الأوضة هادية — معايرة

samples = deque(maxlen=2000)  # (time, rssi)
events = deque(maxlen=50)     # (time, text)
lock = threading.Lock()
state = {"rssi": None, "unit": "", "score": 0.0, "threshold": None,
         "motion": False, "calibrating": True, "source": ""}
stop_flag = False
demo_mode = "--demo" in sys.argv


# ---------------- قراءة قوة الإشارة ----------------

def read_windows():
    """Windows: netsh wlan show interfaces -> Signal: 82%"""
    try:
        out = subprocess.run(["netsh", "wlan", "show", "interfaces"],
                             capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return None, ""
    # كل كارت واي فاي بلوك لوحده؛ خد أول واحد متصل
    for block in re.split(r"\n\s*\n", out):
        if "connected" in block.lower():
            m = re.search(r"Signal\s*:\s*(\d+)\s*%", block)
            if m:
                return float(m.group(1)), "%"
    return None, ""


def read_linux():
    """Linux: iw dev <iface> link -> signal: -55 dBm"""
    try:
        devs = subprocess.run(["iw", "dev"], capture_output=True,
                              text=True, timeout=5).stdout
    except Exception:
        return None, ""
    for iface in re.findall(r"Interface\s+(\S+)", devs):
        try:
            out = subprocess.run(["iw", "dev", iface, "link"],
                                 capture_output=True, text=True, timeout=5).stdout
        except Exception:
            continue
        if "Connected to" in out:
            m = re.search(r"signal:\s*(-?\d+)\s*dBm", out)
            if m:
                return float(m.group(1)), "dBm"
    return None, ""


def read_rssi():
    if platform.system() == "Windows":
        return read_windows()
    return read_linux()


# ---------------- حساب نقطة الحركة ----------------

def motion_score(values):
    """الانحراف المعياري لآخر عينات — كل ما زاد يعني حركة أكتر."""
    if len(values) < 5:
        return 0.0
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    return math.sqrt(var)


def sampler():
    """ثريد بيقرأ الإشارة باستمرار ويحدّث الحالة."""
    global stop_flag
    if demo_mode:
        state["source"] = "تجريبي (بيانات وهمية)"
    while not stop_flag:
        t = time.time()
        if demo_mode:
            # إشارة وهمية حوالين -55 مع هزة حركة كل ~12 ثانية
            base = -55 + random.uniform(-0.6, 0.6)
            if int(t) % 12 in (4, 5, 6):
                base += random.uniform(-6, 6)
            rssi, unit = base, "dBm"
        else:
            rssi, unit = read_rssi()
        if rssi is not None:
            ingest(rssi, unit)
        time.sleep(POLL_INTERVAL)


def ingest(rssi, unit, source=None):
    """أدخل قراءة إشارة جديدة — من اللابتوب نفسه أو من آيفون عبر /report."""
    t = time.time()
    with lock:
        samples.append((t, rssi))
        state["rssi"] = rssi
        state["unit"] = unit
        if source:
            state["source"] = source
        recent = [v for _, v in list(samples)[-15:]]
        state["score"] = motion_score(recent)
        if t - ingest.start < CALIBRATION_SECONDS:
            ingest.baseline.append(state["score"])
            state["calibrating"] = True
        else:
            state["calibrating"] = False
            if state["threshold"] is None and ingest.baseline:
                # العتبة = ضعف متوسط التذبذب الطبيعي، بحد أدنى
                floor = 1.0 if unit == "dBm" else 1.5
                state["threshold"] = max(2 * (sum(ingest.baseline) / len(ingest.baseline)), floor)
            thr = state["threshold"] or 1.0
            moving = state["score"] > thr
            if moving and not state["motion"]:
                events.append((t, "🔴 حركة! (نقطة %.1f > عتبة %.1f)" % (state["score"], thr)))
            state["motion"] = moving


ingest.start = time.time()
ingest.baseline = []


# ---------------- صفحة الويب ----------------

PAGE = r"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>رادار الواي فاي 📡</title>
<style>
body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:20px}
h1{margin:0 0 4px} .sub{color:#94a3b8;margin-bottom:16px}
.card{background:#1e293b;border-radius:12px;padding:16px;margin-bottom:12px}
#status{font-size:28px;font-weight:bold}
#status.calm{color:#4ade80} #status.move{color:#f87171}
#status.cal{color:#facc15}
canvas{width:100%;height:220px;background:#0b1220;border-radius:8px}
.row{display:flex;gap:16px;flex-wrap:wrap}.row div{font-size:15px}
.log{font-size:14px;line-height:1.9;color:#cbd5e1}
.badge{display:inline-block;background:#334155;border-radius:6px;padding:2px 8px;font-size:13px}
</style></head>
<body>
<h1>📡 رادار الواي فاي</h1>
<div class="sub">بيقرأ قوة إشارة الواي فاي وبيكشف الحركة من تذبذبها — من غير كاميرا ولا حساس</div>
<div class="card"><div id="status" class="cal">⏳ جاري المعايرة… خلي الأوضة هادية 10 ثواني</div>
<div class="row" style="margin-top:10px">
<div>الإشارة: <b id="rssi">—</b></div>
<div>نقطة الحركة: <b id="score">—</b></div>
<div>العتبة: <b id="thr">—</b></div>
<div>المصدر: <span class="badge" id="src">—</span></div>
</div></div>
<div class="card"><canvas id="chart" width="900" height="220"></canvas>
<div style="color:#94a3b8;font-size:13px;margin-top:6px">الخط الأبيض = قوة الإشارة — لما حد يمشي بين اللابتوب والراوتر هتلاقيه بيتهز جامد</div></div>
<div class="card"><b>📋 الأحداث</b><div class="log" id="log">لسه مفيش أحداث…</div></div>
<script>
const pts=[]; const evts=[];
const cv=document.getElementById('chart'), ctx=cv.getContext('2d');
function draw(){
  ctx.clearRect(0,0,cv.width,cv.height);
  if(pts.length<2) return;
  const t0=pts[0].t, t1=pts[pts.length-1].t;
  let mn=Math.min(...pts.map(p=>p.v)), mx=Math.max(...pts.map(p=>p.v));
  if(mx-mn<2){mx=mn+2;}
  ctx.strokeStyle='#334155'; ctx.beginPath();
  for(let i=0;i<=4;i++){const y=20+i*45; ctx.moveTo(0,y); ctx.lineTo(cv.width,y);} ctx.stroke();
  ctx.strokeStyle='#38bdf8'; ctx.lineWidth=2; ctx.beginPath();
  pts.forEach((p,i)=>{const x=(p.t-t0)/Math.max(t1-t0,1)*cv.width;
    const y=200-((p.v-mn)/(mx-mn))*180; i?ctx.lineTo(x,y):ctx.moveTo(x,y);});
  ctx.stroke();
}
const es=new EventSource('/stream');
es.onmessage=e=>{
  const d=JSON.parse(e.data);
  const st=document.getElementById('status');
  if(d.calibrating){st.className='cal'; st.textContent='⏳ جاري المعايرة… خلي الأوضة هادية 10 ثواني';}
  else if(d.motion){st.className='move'; st.textContent='🔴 فيه حركة!';}
  else{st.className='calm'; st.textContent='🟢 هادي — مفيش حركة';}
  document.getElementById('rssi').textContent=d.rssi==null?'—':d.rssi+' '+d.unit;
  document.getElementById('score').textContent=d.score.toFixed(2);
  document.getElementById('thr').textContent=d.threshold==null?'—':d.threshold.toFixed(2);
  document.getElementById('src').textContent=d.source||'—';
  if(d.rssi!=null){pts.push({t:Date.now()/1000,v:d.rssi}); while(pts.length&&pts[0].t<pts[pts.length-1].t-60)pts.shift(); draw();}
  if(d.events.length){document.getElementById('log').innerHTML=d.events.map(x=>new Date(x[0]*1000).toLocaleTimeString('ar-EG')+' — '+x[1]).join('<br>');}
};
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _cors(self):
        # عشان صفحة العرض على GitHub Pages تقدر تتصل بالسيرفر ده
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_POST(self):
        # آيفون (أو أي جهاز) يبعت قراءة إشارة: POST /report {"rssi": -55}
        if self.path == "/report":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
                rssi = float(data["rssi"])
            except Exception:
                self.send_response(400)
                self.end_headers()
                return
            ingest(rssi, "dBm", source="آيفون (Shortcut)")
            body = b'{"ok": true}'
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self._cors()
            self.end_headers()

    def do_GET(self):
        if self.path == "/":
            body = PAGE.encode()
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/stream":
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            last = 0
            while not stop_flag:
                with lock:
                    payload = {
                        "rssi": state["rssi"], "unit": state["unit"],
                        "score": state["score"], "threshold": state["threshold"],
                        "motion": state["motion"], "calibrating": state["calibrating"],
                        "source": state["source"],
                        "events": list(events),
                    }
                try:
                    self.wfile.write(("data: %s\n\n" % json.dumps(payload)).encode())
                    self.wfile.flush()
                except Exception:
                    break
                time.sleep(0.5)
        else:
            self.send_response(404)
            self.end_headers()


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


def main():
    if not demo_mode and platform.system() not in ("Windows", "Linux"):
        print("نظام التشغيل ده مش مدعوم — جرّب: python3 radar.py --demo")
        return
    threading.Thread(target=sampler, daemon=True).start()
    if demo_mode:
        state["source"] = "تجريبي (بيانات وهمية)"
    print("📡 رادار الواي فاي شغال — افتح: http://localhost:%d" % PORT)
    ip = lan_ip()
    if ip:
        print("📱 من الآيفون (نفس الواي فاي): http://%s:%d" % (ip, PORT))
    print("   أول 10 ثواني معايرة: خلي الأوضة هادية، وبعدها امشي بين اللابتوب والراوتر.")
    print("   للإيقاف: Ctrl+C")
    try:
        # 0.0.0.0 = السيرفر متاح لأجهزة الشبكة المحلية (الآيفون مثلًا)، مش localhost بس
        ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        print("\nتم الإيقاف 👋")


if __name__ == "__main__":
    main()
