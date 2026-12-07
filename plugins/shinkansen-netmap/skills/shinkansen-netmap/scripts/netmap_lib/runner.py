"""計測の開始・確認・停止。計測は便ごとのフォルダ（DATA_ROOT/<名前>/）に書く"""
import json, os, signal, subprocess, sys, time
from datetime import datetime, timedelta

from .common import DATA_ROOT, JST, ActionError, hhmmss, out, trip_dir
from .probes import PERIOD

ALL = ["ping", "http", "speed", "svc", "work", "llm"]
LIGHT = ["ping", "http"]
# 1 時間あたりのおおよその通信量（MB）。従量の回線で始める前に見せる
MB_PER_H = {"ping": 0.3, "http": 1, "speed": 75, "svc": 3, "work": 30, "llm": 65}


def _until(s):
    if not s:
        return time.time() + 12 * 3600
    now = datetime.now(JST)
    h, m = map(int, s.split(":"))
    t = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if t <= now:
        t += timedelta(days=1)
    return t.timestamp()


def _alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
    return "_probe" in cmd or "caffeinate" in cmd


def _run(d):
    p = os.path.join(d, "run.json")
    return json.load(open(p)) if os.path.exists(p) else {}


def latest():
    if not os.path.isdir(DATA_ROOT):
        return None
    ds = [x for x in os.listdir(DATA_ROOT) if os.path.exists(os.path.join(DATA_ROOT, x, "meta.json"))]
    return max(ds, key=lambda x: os.path.getmtime(os.path.join(DATA_ROOT, x, "meta.json"))) if ds else None


def start(name, until=None, network=None, light=False):
    d = trip_dir(name)
    os.makedirs(d, exist_ok=True)
    running = {k: v for k, v in _run(d).items() if _alive(v)}
    if running:
        raise ActionError("計測を始める", f"{name} の計測はすでに動いている（{', '.join(running)}）",
                          [f"netmap status {name} で様子を見る", f"止めてやり直すなら netmap stop {name} の後に start"])
    kinds = LIGHT if light else ALL
    end = _until(until)
    meta_p = os.path.join(d, "meta.json")
    meta = json.load(open(meta_p)) if os.path.exists(meta_p) else {"name": name, "sessions": []}
    if network:
        meta["network"] = network
    meta["sessions"].append({"start": int(time.time()), "until": int(end), "kinds": kinds})
    json.dump(meta, open(meta_p, "w"), ensure_ascii=False, indent=1)
    entry = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "netmap")
    pids = {}
    for k in kinds:
        err = open(os.path.join(d, k + ".err"), "a")
        p = subprocess.Popen([sys.executable, entry, "_probe", k, "--dir", d, "--until", str(int(end))],
                             stdout=err, stderr=err, start_new_session=True)
        pids[k] = p.pid
    # 計測の間 Mac がアイドルで眠らないようにする。蓋を閉じると止まる
    pids["caffeinate"] = subprocess.Popen(["caffeinate", "-i", "-w", str(pids[kinds[0]])], start_new_session=True).pid
    json.dump(pids, open(os.path.join(d, "run.json"), "w"))
    out(f"計測を始めた: {name}")
    out(f"  置き場: {d}")
    out(f"  計測: {', '.join(kinds)}")
    out(f"  止まる時刻: {datetime.fromtimestamp(end, JST):%m-%d %H:%M}（netmap stop で先に止められる）")
    out(f"  通信量の目安: 1 時間あたり約 {sum(MB_PER_H[k] for k in kinds):.0f}MB")
    if not network:
        out("  回線の名前が未設定。地図に出すため netmap start に --network を付けるか、meta.json の network に書く")


def status(name):
    d = trip_dir(name)
    if not os.path.isdir(d):
        raise ActionError("計測の様子を見る", f"{name} のフォルダが無い", ["netmap start で計測を始める"])
    run = _run(d)
    now = time.time()
    out(f"計測: {name}（{d}）")
    stopped = []
    for k in ALL:
        if k not in run:
            continue
        p = os.path.join(d, k + ".tsv")
        last = None
        if os.path.exists(p):
            with open(p) as f:
                rows = f.read().strip().split("\n")[1:]
            if rows:
                last = float(rows[-1].split("\t")[1 if k == "speed" else 0])
        alive = _alive(run[k])
        age = f"最後の記録 {int(now - last)} 秒前" if last else "まだ記録なし"
        late = last is not None and now - last > PERIOD[k] * 3 + 30
        out(f"  {k:6s} {'動いている' if alive else '止まっている'}・{age}{'・遅れている' if alive and late else ''}")
        if not alive:
            stopped.append(k)
    pings = _tail(os.path.join(d, "ping.tsv"), now - 600)
    if pings:
        lost = sum(1 for r in pings if not r[1])
        out(f"  直近 10 分の ping: {len(pings)} 回中 {lost} 回ロス（{100 * lost / len(pings):.0f}%）")
    meta_p = os.path.join(d, "meta.json")
    last = (json.load(open(meta_p)).get("sessions") or [{}])[-1] if os.path.exists(meta_p) else {}
    if stopped and last.get("stopped"):
        out(f"{hhmmss(last['stopped'])} に netmap stop で止めた。続けるなら netmap start {name} で同じフォルダに書き足せる")
    elif stopped and now > last.get("until", now + 1):
        out(f"止める時刻（{hhmmss(last['until'])}）を過ぎたので止まった。続けるなら netmap start {name} で書き足せる")
    elif stopped:
        out(f"途中で止まった計測がある（{', '.join(stopped)}）。それまでの記録は残っている。続けるなら netmap start {name} で再開できる。"
            f"止まった理由は {d} の <計測名>.err にある")


def _tail(path, since):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        rows = [l.rstrip("\n").split("\t") for l in f.readlines()[1:]]
    return [r for r in rows if r and r[0] and float(r[0]) >= since]


def stop(name):
    d = trip_dir(name)
    run = _run(d)
    done = []
    for k, pid in run.items():
        if _alive(pid):
            os.killpg(os.getpgid(pid), signal.SIGTERM) if k != "caffeinate" else os.kill(pid, signal.SIGTERM)
            done.append(k)
    lock = os.path.join(d, "speedtest.lock")
    os.path.exists(lock) and os.remove(lock)
    meta_p = os.path.join(d, "meta.json")
    if os.path.exists(meta_p):
        meta = json.load(open(meta_p))
        if meta.get("sessions"):
            meta["sessions"][-1]["stopped"] = int(time.time())
        json.dump(meta, open(meta_p, "w"), ensure_ascii=False, indent=1)
    out(f"止めた: {', '.join(done) if done else '動いている計測は無かった'}（{name}、{hhmmss(time.time())}）")
