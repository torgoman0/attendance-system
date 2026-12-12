# -*- coding: utf-8 -*-
"""
الأداة المحلية لنظام إدارة أجهزة البصمة المتعددة (ZKTeco)
=========================================================
بتشتغل على الكمبيوتر اللي في نفس شبكة أجهزة البصمة، وبتخلي صفحة الويب
تقدر تكلّم الأجهزة: فحص اتصال، سحب الحركات، ضبط التوقيت، إعادة التشغيل،
وإرسال رسايل التلجرام.

التشغيل: دبل كليك على RUN-local.bat
المتطلبات: Python 3 + مكتبة pyzk (pip install pyzk) للسحب الحقيقي من الأجهزة.

مفيش أي باسورد أو توكن مكتوب في الكود: مفتاح الجهاز (Comm Key) وتوكن البوت
بيتبعتوا من الصفحة وقت الطلب، وبيتخزنوا في ملف الإعدادات على جهازك بس.
"""
import argparse
import datetime
import hmac
import json
import os
import secrets
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE, "sync-state.json")
DEVICES_FILE = os.path.join(BASE, "devices_config.json")
PAGE_FILE = os.path.join(BASE, "index.html")
KEY_FILE = os.path.join(BASE, "local_key.txt")

LOCK = threading.Lock()

# مفتاح الأداة: بيتولد أول مرة وبعد كده بيتقرأ من الملف
KEY = ""

# حد المحاولات: أقصى عدد طلبات في الدقيقة لكل IP
RATE_MAX = 120
RATE_WINDOW = 60
RATE_FAIL_MAX = 10
RATE = {}          # ip -> {"hits": [ts...], "fails": [ts...]}
RATE_LOCK = threading.Lock()

DEFAULT_DEVICES = [
    {"id": "d1", "name": "جهاز البصمة الرئيسي", "ip": "192.168.1.100", "port": 4370, "key": "", "enabled": True},
]

STATE = {
    "interval": 5,          # دقايق بين كل سحب وسحب
    "last_try": None,
    "last_sync": None,
    "device_ok": False,
    "mode": "demo",
    "msg": "لسه مجربتش السحب",
    "count": 0,
    "reboot": {"on": False, "time": "03:00", "last_day": ""},
}
DEVICES = list(DEFAULT_DEVICES)
PUNCHES = []                # [{"c": "1", "t": "...", "dev": "d1"}]
USERS = []
SEEN = set()


def say(*a):
    print(*a, flush=True)


def load_key():
    """يقرأ مفتاح الأداة من الملف، أو يولّد واحد جديد أول مرة."""
    global KEY
    try:
        with open(KEY_FILE, "r", encoding="utf-8") as fh:
            k = fh.read().strip()
        if len(k) >= 20:
            KEY = k
            return KEY
    except Exception:
        pass
    KEY = secrets.token_urlsafe(32)
    try:
        fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(KEY + "\n")
    except Exception:
        say("!! مش قادر أكتب ملف المفتاح. المفتاح هيبقى للجلسة دي بس.")
    return KEY


def rate_check(ip, failed=False):
    """يرجع (مسموح؟، ثواني الاستنى). حد بسيط لكل IP."""
    now = time.time()
    with RATE_LOCK:
        rec = RATE.setdefault(ip, {"hits": [], "fails": []})
        rec["hits"] = [t for t in rec["hits"] if now - t < RATE_WINDOW]
        rec["fails"] = [t for t in rec["fails"] if now - t < RATE_WINDOW]
        if failed:
            rec["fails"].append(now)
        if len(rec["hits"]) >= RATE_MAX:
            return False, int(RATE_WINDOW - (now - rec["hits"][0])) + 1
        if len(rec["fails"]) >= RATE_FAIL_MAX:
            return False, int(RATE_WINDOW - (now - rec["fails"][0])) + 1
        rec["hits"].append(now)
        return True, 0


def load_files():
    global DEVICES
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        for k in ("interval", "last_sync", "reboot"):
            if k in d:
                STATE[k] = d[k]
    except Exception:
        pass
    try:
        with open(DEVICES_FILE, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, list) and d:
            DEVICES = d
    except Exception:
        pass


def save_files():
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as fh:
            json.dump({k: STATE[k] for k in ("interval", "last_sync", "reboot")}, fh, ensure_ascii=False)
    except Exception:
        pass
    try:
        with open(DEVICES_FILE, "w", encoding="utf-8") as fh:
            json.dump(DEVICES, fh, ensure_ascii=False, indent=1)
    except Exception:
        pass


def active_devices():
    return [d for d in DEVICES if d.get("enabled", True) and str(d.get("ip") or "").strip()]


def add_punches(rows):
    added = 0
    with LOCK:
        for r in rows:
            key = (str(r["c"]), r["t"], str(r.get("dev") or ""))
            if key in SEEN:
                continue
            SEEN.add(key)
            PUNCHES.append({"c": key[0], "t": key[1], "dev": key[2]})
            added += 1
        PUNCHES.sort(key=lambda p: (p["t"], p["c"]))
        STATE["count"] = len(PUNCHES)
    return added


def demo_rows(dev_id="d1"):
    now = datetime.datetime.now()
    rows = []
    for i in range(1, 4):
        d = now - datetime.timedelta(days=i % 3)
        for hh, mm in ((9, 2 * i), (17, 5 + i)):
            t = d.replace(hour=hh, minute=mm, second=0, microsecond=0)
            rows.append({"c": str(i), "t": t.strftime("%Y-%m-%d %H:%M:%S"), "dev": dev_id})
    return rows


def friendly_error(text, dev):
    low = (text or "").lower()
    where = "%s:%s" % (dev.get("ip"), dev.get("port", 4370))
    if "unauthenticated" in low or "unauthorized" in low:
        return "الجهاز %s رفض الاتصال: مفتاح الاتصال (Comm Key) غلط." % where
    if "refused" in low or "timeout" in low or "timed out" in low or "no route" in low or "unreachable" in low:
        return "مفيش رد من الجهاز %s - اتأكد من IP الجهاز والكابل والشبكة." % where
    return "مش قادر أوصل للجهاز %s: %s" % (where, text)


def connect(dev):
    """يرجع (اتصال، رسالة خطأ)."""
    try:
        from zk import ZK
    except ImportError:
        return None, "مكتبة pyzk مش متثبتة على الكمبيوتر ده. شغّل: pip install pyzk"
    try:
        key = int(str(dev.get("key") or 0).strip() or 0)
    except Exception:
        key = 0
    zk = ZK(str(dev.get("ip")), port=int(dev.get("port") or 4370), timeout=15,
            password=key, force_udp=False, ommit_ping=True)
    try:
        return zk.connect(), None
    except Exception as e:
        return None, friendly_error(str(e), dev)


def test_device(dev):
    conn, err = connect(dev)
    if conn is None:
        return {"ok": False, "msg": err}
    try:
        conn.disconnect()
    except Exception:
        pass
    return {"ok": True, "msg": "متصل"}


def pull_once(devices=None):
    """سحب من كل الأجهزة المفعّلة (أو الأجهزة الممررة)."""
    devs = devices or active_devices()
    with LOCK:
        STATE["last_try"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        STATE["last_sync"] = STATE["last_try"]
    if not devs:
        with LOCK:
            STATE["device_ok"] = False
            STATE["msg"] = "مفيش أجهزة مفعّلة في الإعدادات."
        return
    total_new = 0
    ok_count = 0
    errors = []
    names = []
    for dev in devs:
        conn, err = connect(dev)
        if conn is None:
            errors.append("%s: %s" % (dev.get("name") or dev.get("ip"), err))
            continue
        try:
            att = conn.get_attendance()
            rows = []
            for p in att:
                uid = str(getattr(p, "user_id", "") or "").strip()
                if not uid:
                    continue
                rows.append({"c": uid, "t": p.timestamp.strftime("%Y-%m-%d %H:%M:%S"), "dev": str(dev.get("id") or "")})
            total_new += add_punches(rows)
            try:
                for u in conn.get_users():
                    uid = str(getattr(u, "user_id", "") or "").strip()
                    if uid:
                        names.append({"c": uid, "name": (getattr(u, "name", "") or "").strip()})
            except Exception:
                pass
            ok_count += 1
        except Exception as e:
            errors.append("%s: %s" % (dev.get("name") or dev.get("ip"), friendly_error(str(e), dev)))
        finally:
            try:
                conn.disconnect()
            except Exception:
                pass
    with LOCK:
        if names:
            USERS[:] = names
        STATE["device_ok"] = ok_count > 0
        STATE["mode"] = "device" if ok_count else "demo"
        if ok_count and not errors:
            STATE["msg"] = "تم السحب من %d جهاز: %d بصمة جديدة (إجمالي %d)" % (ok_count, total_new, len(PUNCHES))
        elif ok_count:
            STATE["msg"] = "تم السحب من %d جهاز (%d بصمة جديدة). أجهزة فيها مشكلة: %s" % (
                ok_count, total_new, " | ".join(errors))
        else:
            STATE["msg"] = "مش قادر أسحب من أي جهاز. " + " | ".join(errors)
    say("[%s] %s" % (STATE["last_try"], STATE["msg"]))


def set_time(when=None):
    """ضبط وقت كل الأجهزة المفعّلة."""
    devs = active_devices()
    if not devs:
        return {"ok": False, "msg": "مفيش أجهزة مفعّلة في الإعدادات."}
    if when:
        try:
            target = datetime.datetime.strptime(str(when)[:19], "%Y-%m-%d %H:%M:%S")
        except Exception:
            return {"ok": False, "msg": "صيغة الوقت غلط. المطلوب: YYYY-MM-DD HH:MM:SS"}
    else:
        target = datetime.datetime.now().replace(microsecond=0)
    done, errors = 0, []
    for dev in devs:
        conn, err = connect(dev)
        if conn is None:
            errors.append("%s: %s" % (dev.get("name") or dev.get("ip"), err))
            continue
        try:
            conn.set_time(target)
            done += 1
        except Exception as e:
            errors.append("%s: %s" % (dev.get("name") or dev.get("ip"), friendly_error(str(e), dev)))
        finally:
            try:
                conn.disconnect()
            except Exception:
                pass
    if done and not errors:
        return {"ok": True, "msg": "تم ضبط وقت %d جهاز على %s" % (done, target.strftime("%Y-%m-%d %H:%M:%S"))}
    if done:
        return {"ok": True, "msg": "تم ضبط %d جهاز. فيه مشاكل في: %s" % (done, " | ".join(errors))}
    return {"ok": False, "msg": "مش قادر أضبط وقت أي جهاز. " + " | ".join(errors)}


def reboot_now():
    devs = active_devices()
    if not devs:
        return {"ok": False, "msg": "مفيش أجهزة مفعّلة في الإعدادات."}
    done, errors = 0, []
    for dev in devs:
        conn, err = connect(dev)
        if conn is None:
            errors.append("%s: %s" % (dev.get("name") or dev.get("ip"), err))
            continue
        try:
            conn.restart()
            done += 1
        except Exception as e:
            errors.append("%s: %s" % (dev.get("name") or dev.get("ip"), friendly_error(str(e), dev)))
        finally:
            try:
                conn.disconnect()
            except Exception:
                pass
    if done and not errors:
        return {"ok": True, "msg": "تم إرسال أمر إعادة التشغيل لـ %d جهاز." % done}
    if done:
        return {"ok": True, "msg": "تم إعادة تشغيل %d جهاز. فيه مشاكل في: %s" % (done, " | ".join(errors))}
    return {"ok": False, "msg": "مش قادر أعيد تشغيل أي جهاز. " + " | ".join(errors)}


def telegram_send(token, chat, text, keyboard=False):
    if not token or not chat:
        return {"ok": False, "msg": "محتاج توكن البوت ومعرف الشات."}
    payload = {"chat_id": chat, "text": text or ""}
    if keyboard:
        payload["reply_markup"] = {
            "keyboard": [
                [{"text": "تقرير اليوم"}, {"text": "الغائبين"}],
                [{"text": "حالة الأجهزة"}, {"text": "مساعدة"}],
            ],
            "resize_keyboard": True,
        }
    data = json.dumps(payload).encode("utf-8")
    url = "https://api.telegram.org/bot%s/sendMessage" % token
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.loads(r.read().decode("utf-8"))
        if j.get("ok"):
            return {"ok": True, "msg": "اتبعت للتلجرام."}
        return {"ok": False, "msg": "تلجرام رفض الرسالة: %s" % (j.get("description") or "")}
    except Exception as e:
        return {"ok": False, "msg": "مش قادر أبعت للتلجرام: %s" % e}


def reboot_loop():
    """تنفيذ جدولة إعادة التشغيل اليومية."""
    while True:
        try:
            cfg = STATE.get("reboot") or {}
            if cfg.get("on"):
                now = datetime.datetime.now()
                today = now.strftime("%Y-%m-%d")
                hm = now.strftime("%H:%M")
                if hm == str(cfg.get("time") or "")[:5] and cfg.get("last_day") != today:
                    cfg["last_day"] = today
                    STATE["reboot"] = cfg
                    save_files()
                    say("[%s] إعادة تشغيل مجدولة" % now.strftime("%Y-%m-%d %H:%M:%S"))
                    reboot_now()
        except Exception:
            pass
        time.sleep(20)


def auto_loop():
    while True:
        with LOCK:
            last = STATE["last_try"]
            interval = max(1, int(STATE["interval"]))
        due = True
        if last:
            try:
                due = (datetime.datetime.now() - datetime.datetime.strptime(
                    last, "%Y-%m-%d %H:%M:%S")).total_seconds() >= interval * 60
            except Exception:
                due = True
        if due and active_devices():
            pull_once()
        time.sleep(5)


class Handler(BaseHTTPRequestHandler):
    server_version = "attendance-local/5"

    def log_message(self, fmt, *args):
        pass

    def _allowed_origins(self):
        port = self.server.server_address[1]
        return {
            "https://torgoman0.github.io",
            "http://127.0.0.1:%d" % port,
            "http://localhost:%d" % port,
        }

    def _host_ok(self):
        """فحص الهوست: 127.0.0.1 أو localhost بنفس البورت المضبوط بس.
        ده اللي بيقفل DNS rebinding: دومين غريب بيوصل لـ 127.0.0.1 بيبعت
        Host بالدومين بتاعه، فبيترفض قبل أي حاجة."""
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.server_address[1]
        return host in ("127.0.0.1:%d" % port, "localhost:%d" % port)

    def _origin_ok(self):
        """يقبل الطلبات من صفحتنا بس: من غير Origin (نفس الأصل/أمر مباشر)،
        أو من الأصل المسموح. أي أصل تاني (ومنه null) بيترفض."""
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        return origin in self._allowed_origins()

    def _cors(self):
        origin = (self.headers.get("Origin") or "").strip()
        if origin and origin in self._allowed_origins():
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-ZK-Key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self._cors()
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _client_ip(self):
        return (self.client_address or ("?",))[0]

    def _guard(self, need_key=True):
        """يفحص الهوست والأصل وحد المحاولات والمفتاح قبل أي مسار."""
        if not self._host_ok():
            self._json({"ok": False, "msg": "الأداة بتقبل طلبات من 127.0.0.1 أو localhost بس. افتح الصفحة من العنوان اللي طلع في شباك الأداة."}, 403)
            return False
        if not self._origin_ok():
            self._json({"ok": False, "msg": "الأصل ده مش مسموح يتكلم مع الأداة المحلية."}, 403)
            return False
        ok, wait = rate_check(self._client_ip())
        if not ok:
            self._json({"ok": False, "msg": "محاولات كتير في وقت قصير. استنى %d ثانية وجرب تاني." % wait}, 429)
            return False
        if need_key:
            got = (self.headers.get("X-ZK-Key") or "").strip()
            if not got or not hmac.compare_digest(got, KEY):
                rate_check(self._client_ip(), failed=True)
                self._json({"ok": False, "msg": "مفتاح الأداة غلط أو ناقص. هاته من شباك الأداة أو من ملف local_key.txt وحطه في تاب التلجرام → مفتاح الأداة المحلية."}, 401)
                return False
        return True

    def do_OPTIONS(self):
        if not self._host_ok():
            self._json({"ok": False, "msg": "الأداة بتقبل طلبات من 127.0.0.1 أو localhost بس."}, 403)
            return
        if not self._origin_ok():
            self._json({"ok": False, "msg": "الأصل ده مش مسموح."}, 403)
            return
        self._send(204, b"")

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            if not self._guard(need_key=False):
                return
            try:
                with open(PAGE_FILE, "rb") as fh:
                    html = fh.read().decode("utf-8")
            except FileNotFoundError:
                self._send(404, "<h1>index.html مش موجود جنب الأداة</h1>", "text/html; charset=utf-8")
                return
            # المفتاح بيتحقن بس لما الصفحة تتفتح من الأداة نفسها (نفس الأصل).
            origin = (self.headers.get("Origin") or "").strip()
            if not origin or origin.startswith("http://127.0.0.1") or origin.startswith("http://localhost"):
                inject = '<script>window.ZK_KEY=%s;</script>' % json.dumps(KEY)
                if "</body>" in html:
                    html = html.replace("</body>", inject + "</body>", 1)
                else:
                    html += inject
            self._send(200, html, "text/html; charset=utf-8")
            return
        if not self._guard():
            return
        if path == "/api/status":
            with LOCK:
                st = dict(STATE)
                st["users"] = list(USERS)
                st["punches"] = len(PUNCHES)
                st["devices"] = [{"id": d.get("id"), "name": d.get("name"), "ip": d.get("ip"),
                                  "enabled": d.get("enabled", True)} for d in DEVICES]
            self._json({"ok": True, "status": st})
            return
        if path == "/api/punches":
            q = parse_qs(urlparse(self.path).query)
            since = (q.get("since") or [""])[0]
            with LOCK:
                rows = [p for p in PUNCHES if not since or p["t"] >= since]
                users = list(USERS)
                st = dict(STATE)
            self._json({"ok": True, "punches": rows, "users": users,
                        "last_sync": st["last_sync"], "mode": st["mode"], "msg": st["msg"]})
            return
        self._send(404, '{"ok":false}', "application/json; charset=utf-8")

    def do_POST(self):
        global DEVICES
        if not self._guard():
            return
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = {}

        if path == "/api/settings":
            with LOCK:
                if body.get("interval"):
                    STATE["interval"] = max(1, int(body["interval"]))
                STATE["msg"] = "الإعدادات اتحدثت - السحب كل %d دقيقة" % STATE["interval"]
            save_files()
            self._json({"ok": True, "status": dict(STATE)})
            return

        if path == "/api/devices":
            devs = body.get("devices")
            if isinstance(devs, list) and devs:
                DEVICES = [{"id": str(d.get("id") or ""), "name": d.get("name") or "",
                            "ip": str(d.get("ip") or ""), "port": int(d.get("port") or 4370),
                            "key": str(d.get("key") or ""), "enabled": d.get("enabled", True)} for d in devs]
                save_files()
            self._json({"ok": True, "devices": DEVICES})
            return

        if path == "/api/test":
            dev = {"ip": str(body.get("ip") or ""), "port": int(body.get("port") or 4370),
                   "key": body.get("key") or "", "name": body.get("name") or body.get("ip")}
            if not dev["ip"]:
                self._json({"ok": False, "msg": "اكتب IP الجهاز الأول."})
                return
            self._json(test_device(dev))
            return

        if path == "/api/pull":
            devs = body.get("devices") if isinstance(body.get("devices"), list) else None
            if devs:
                devs = [{"id": str(d.get("id") or ""), "name": d.get("name") or "",
                         "ip": str(d.get("ip") or ""), "port": int(d.get("port") or 4370),
                         "key": d.get("key") or "", "enabled": d.get("enabled", True)} for d in devs]
            pull_once(devs)
            with LOCK:
                st = dict(STATE)
            self._json({"ok": True, "status": st, "punches": len(PUNCHES)})
            return

        if path == "/api/device/time":
            self._json(set_time(body.get("when")))
            return

        if path == "/api/device/reboot":
            self._json(reboot_now())
            return

        if path == "/api/reboot-schedule":
            with LOCK:
                STATE["reboot"] = {"on": bool(body.get("on")), "time": str(body.get("time") or "03:00")[:5],
                                   "last_day": (STATE.get("reboot") or {}).get("last_day", "")}
                cfg = dict(STATE["reboot"])
            save_files()
            self._json({"ok": True, "msg": "الجدولة اتحفظت: %s الساعة %s" % ("مفعّلة" if cfg["on"] else "متوقفة", cfg["time"])})
            return

        if path in ("/api/telegram", "/api/telegram/keyboard"):
            self._json(telegram_send(str(body.get("token") or "").strip(), str(body.get("chat") or "").strip(),
                                     body.get("text") or "أهلاً 👋", path.endswith("keyboard")))
            return

        self._send(404, '{"ok":false}', "application/json; charset=utf-8")


def main():
    ap = argparse.ArgumentParser(description="الأداة المحلية لنظام إدارة أجهزة البصمة")
    ap.add_argument("--http-port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-pull", action="store_true", help="افتح من غير سحب تلقائي")
    args = ap.parse_args()

    load_files()
    key = load_key()
    url = "http://127.0.0.1:%d/" % args.http_port
    say("=" * 60)
    say(" الأداة المحلية لنظام إدارة أجهزة البصمة")
    say(" المتصفح: %s" % url)
    say(" الأجهزة: %s" % (", ".join("%s (%s)" % (d.get("name"), d.get("ip")) for d in active_devices()) or "مفيش"))
    say(" مفتاح الأداة: %s" % key)
    say(" (نفس المفتاح محفوظ في ملف local_key.txt جنب الأداة)")
    say(" الأداة بتسمع على 127.0.0.1 بس، ومش بتقبل غير صفحتنا.")
    say(" اقفل الشباك ده عشان توقف الأداة.")
    say("=" * 60)

    if not args.no_pull:
        threading.Thread(target=auto_loop, daemon=True).start()
    threading.Thread(target=reboot_loop, daemon=True).start()
    # 127.0.0.1 بس: مفيش وصول من الشبكة أو من بره الجهاز
    srv = ThreadingHTTPServer(("127.0.0.1", args.http_port), Handler)
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        say("تم الإيقاف.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
