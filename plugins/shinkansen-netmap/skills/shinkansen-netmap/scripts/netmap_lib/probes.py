"""計測のループ。runner が 1 種類ずつ別プロセスで起動する。どれも固定の周期で、止める時刻（until）を過ぎたら終わる。

ログの形式（1 行目は見出し）:
  ping.tsv   epoch, rtt_ms（空ならロス）
  http.tsv   epoch, exit, http, dns_s, connect_s, tls_s, ttfb_s, total_s, speedtest（1 なら速度の計測と重なった）
  speed.tsv  dir, start_epoch, end_epoch, exit, http, bytes, total_s, Bps
  svc.tsv    epoch, svc, exit, http, connect_s, tls_s, ttfb_s, total_s
  work.tsv   epoch, svc, exit, http, bytes, total_s
  llm.tsv    start_epoch, up_ok, up_s, up_err, st_ok, st_bytes, st_s, max_gap_s, st_err
"""
import os, re, subprocess, time, urllib.request

from .common import CURL, UA

PERIOD = {"ping": 1, "http": 5, "speed": 60, "svc": 10, "work": 60, "llm": 5}
HEAD = {
    "ping": "epoch\trtt_ms",
    "http": "epoch\texit\thttp\tdns_s\tconnect_s\ttls_s\tttfb_s\ttotal_s\tspeedtest",
    "speed": "dir\tstart_epoch\tend_epoch\texit\thttp\tbytes\ttotal_s\tBps",
    "svc": "epoch\tsvc\texit\thttp\tconnect_s\ttls_s\tttfb_s\ttotal_s",
    "work": "epoch\tsvc\texit\thttp\tbytes\ttotal_s",
    "llm": "start_epoch\tup_ok\tup_s\tup_err\tst_ok\tst_bytes\tst_s\tmax_gap_s\tst_err",
}
# 応答の中身は問わず、届いたかと時間だけを見る。応答コードが 4xx でも届いている
SVC = {
    "anthropic": "https://api.anthropic.com/v1/messages",
    "claude": "https://claude.ai/",
    "cosense": "https://scrapbox.io/api/projects/help-jp",
    "openai_api": "https://api.openai.com/v1/models",
    "slack": "https://slack.com/api/api.test",
}
# 作業の 1 操作の代わり。30 秒以内に取り切れたかを見る
WORK = {
    "cosense": "https://scrapbox.io/api/pages/help-jp?limit=100",
    "slack": "https://slack.com/api/api.test",
    "artifact": "https://speed.cloudflare.com/__down?bytes=420000",
}
DOWN = "https://speed.cloudflare.com/__down?bytes=1000000"
UP = "https://speed.cloudflare.com/__up"
# httpbin の drip は 15 秒以上を 400 で断るので 10 秒にする
DRIP = "https://httpbin.org/drip?duration=10&numbytes=10&code=200&delay=0"


def curl(url, timeout, fmt, data_file=None):
    cmd = CURL + ["-m", str(timeout), "-o", "/dev/null", "-w", fmt]
    if data_file:
        cmd += ["--data-binary", "@" + data_file]
    r = subprocess.run(cmd + [url], capture_output=True, text=True)
    return r.returncode, r.stdout.split("\t")


class Log:
    def __init__(self, d, kind):
        self.path = os.path.join(d, kind + ".tsv")
        if not os.path.exists(self.path):
            with open(self.path, "w") as f:
                f.write(HEAD[kind] + "\n")

    def write(self, *cols):
        with open(self.path, "a") as f:
            f.write("\t".join(str(c) for c in cols) + "\n")


def run_ping(d, until):
    """ping を 1 本動かし続け、応答とロスを epoch つきで書く"""
    log = Log(d, "ping")
    while time.time() < until:
        # -t で ping 自身が終わる時刻を決める。出力が途切れて読み待ちのままでも、止める時刻を過ぎて残らないため。
        # macOS の ping は -t に 3600 秒までしか受け付けないので、1 時間ずつ起動し直す
        secs = max(1, min(3600, int(until - time.time())))
        p = subprocess.Popen(["ping", "-i", "1", "-t", str(secs), "1.1.1.1"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            for line in p.stdout:
                m = re.search(r"time=([\d.]+) ms", line)
                if m:
                    log.write(f"{time.time():.3f}", m.group(1))
                elif "Request timeout" in line:
                    log.write(f"{time.time():.3f}", "")
        finally:
            p.terminate()
            err = p.stderr.read()
            p.wait()
        if err.strip():
            raise RuntimeError(f"ping が止まった: {err.strip()}")


def _loop(kind, until, step):
    nxt = time.time()
    while True:
        while time.time() < nxt:
            time.sleep(0.2)
        now = time.time()
        if now > until:
            break
        # 記録には実際に測り始めた時刻を渡す。スリープから戻った後の計測に、スリープ前の時刻を付けないため
        step(int(now))
        nxt += PERIOD[kind]
        if nxt <= time.time():
            nxt = time.time() + 1


def run_http(d, until):
    log, lock = Log(d, "http"), os.path.join(d, "speedtest.lock")
    fmt = "%{http_code}\t%{time_namelookup}\t%{time_connect}\t%{time_appconnect}\t%{time_starttransfer}\t%{time_total}"

    def step(t):
        st = 1 if os.path.exists(lock) else 0
        ec, f = curl("https://www.google.com/generate_204", 3, fmt)
        log.write(t, ec, *(f + [""] * 6)[:6], st)
    _loop("http", until, step)


def run_speed(d, until):
    log, lock = Log(d, "speed"), os.path.join(d, "speedtest.lock")
    up = os.path.join(d, ".up.bin")
    if not os.path.exists(up):
        with open(up, "wb") as f:
            f.write(os.urandom(256 * 1024))

    def step(t):
        open(lock, "w").close()
        try:
            for direction, url, fmt, data in (
                ("dl", DOWN, "%{http_code}\t%{size_download}\t%{time_total}\t%{speed_download}", None),
                ("ul", UP, "%{http_code}\t%{size_upload}\t%{time_total}\t%{speed_upload}", up)):
                s = time.time()
                ec, f = curl(url, 15, fmt, data)
                log.write(direction, int(s), int(time.time()), ec, *(f + [""] * 4)[:4])
        finally:
            os.path.exists(lock) and os.remove(lock)
    _loop("speed", until, step)


def _parallel(urls, timeout, fmt):
    procs = {k: subprocess.Popen(CURL + ["-m", str(timeout), "-o", "/dev/null", "-w", fmt, u],
                                 stdout=subprocess.PIPE, text=True) for k, u in urls.items()}
    return {k: (p.wait(), p.stdout.read().split("\t")) for k, p in procs.items()}


def run_svc(d, until):
    log = Log(d, "svc")
    fmt = "%{http_code}\t%{time_connect}\t%{time_appconnect}\t%{time_starttransfer}\t%{time_total}"

    def step(t):
        for k, (ec, f) in _parallel(SVC, 10, fmt).items():
            log.write(t, k, ec, *(f + [""] * 5)[:5])
    _loop("svc", until, step)


def run_work(d, until):
    log = Log(d, "work")

    def step(t):
        for k, (ec, f) in _parallel(WORK, 30, "%{http_code}\t%{size_download}\t%{time_total}").items():
            log.write(t, k, ec, *(f + [""] * 3)[:3])
    _loop("work", until, step)


def run_llm(d, until):
    """LLM の 1 往復の模擬: 300KB を送り、1 秒に 1 バイト返るストリームを 10 秒読み切れるか"""
    log, body, hdr = Log(d, "llm"), os.urandom(300 * 1024), {"User-Agent": UA}
    while time.time() <= until:
        t0 = time.time()
        up_ok, up_err = 0, ""
        try:
            with urllib.request.urlopen(urllib.request.Request(UP, data=body, method="POST", headers=hdr), timeout=30) as r:
                r.read()
            up_ok = 1
        except Exception as e:
            up_err = type(e).__name__
        up_s = time.time() - t0
        t1 = last = time.time()
        n, gap, st_err = 0, 0.0, ""
        try:
            with urllib.request.urlopen(urllib.request.Request(DRIP, headers=hdr), timeout=60) as r:
                while True:
                    b = r.read(1)
                    now = time.time()
                    if not b:
                        break
                    gap, last, n = max(gap, now - last), now, n + 1
        except Exception as e:
            gap, st_err = max(gap, time.time() - last), type(e).__name__
        st_ok = 1 if n >= 10 else 0
        if not st_ok and not st_err:
            st_err = f"short:{n}"
        log.write(int(t0), up_ok, f"{up_s:.2f}", up_err, st_ok, n, f"{time.time() - t1:.1f}", f"{gap:.1f}", st_err)
        time.sleep(max(0, PERIOD["llm"] - (time.time() - t0) % PERIOD["llm"]))


RUN = {"ping": run_ping, "http": run_http, "speed": run_speed, "svc": run_svc, "work": run_work, "llm": run_llm}
