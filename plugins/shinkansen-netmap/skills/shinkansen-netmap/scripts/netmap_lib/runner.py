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


def _ps(pid, field):
    return subprocess.run(["ps", "-p", str(pid), "-o", field + "="], capture_output=True, text=True).stdout.strip()


def _entry(pid):
    """run.json に残す、そのプロセスを見分ける情報。PID と起動した時刻の組で 1 つに決まる"""
    return {"pid": pid, "lstart": _ps(pid, "lstart")}


def _alive(kind, e, d):
    """記録した計測が今も動いているかを確かめる。PID が別のプロセスに使い回されていても、無関係なプロセスを止めないため"""
    # 古い形式の run.json は PID だけの整数。起動した時刻は照合できないので、計測はコマンドラインの便のフォルダで見分ける。
    # caffeinate はコマンドラインに便の手がかりが無く、利用者の別の caffeinate と区別できないので、照合できないものとして止めない
    if not isinstance(e, dict):
        if kind == "caffeinate":
            return False
        e = {"pid": e, "lstart": None}
    try:
        os.kill(e["pid"], 0)
    except OSError:
        return False
    if e["lstart"] is not None and _ps(e["pid"], "lstart") != e["lstart"]:
        return False
    cmd = _ps(e["pid"], "command")
    return cmd.startswith("caffeinate -i -t") if kind == "caffeinate" else ("_probe" in cmd and f"--dir {d} " in cmd + " ")


def _run(d):
    p = os.path.join(d, "run.json")
    try:
        return json.load(open(p)) if os.path.exists(p) else {}
    except ValueError:
        return {}


def _write_json(path, obj):
    tmp = path + ".tmp"
    json.dump(obj, open(tmp, "w"), ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def latest():
    if not os.path.isdir(DATA_ROOT):
        return None
    # 最後に計測を始めた便を選ぶ。meta.json は stop でも書くので、更新時刻では選ばない
    def started(x):
        try:
            return max(ss["start"] for ss in json.load(open(os.path.join(DATA_ROOT, x, "meta.json"))).get("sessions") or [{"start": 0}])
        except (OSError, ValueError, KeyError, TypeError):
            return 0
    ds = [x for x in os.listdir(DATA_ROOT) if os.path.exists(os.path.join(DATA_ROOT, x, "meta.json"))]
    return max(ds, key=started) if ds else None


def _kill(kind, e):
    pid = e["pid"] if isinstance(e, dict) else e
    try:
        if kind == "caffeinate":
            os.kill(pid, signal.SIGTERM)
        else:
            os.killpg(pid, signal.SIGTERM)   # start_new_session で起動したので、グループ番号はその計測の PID
    except ProcessLookupError:
        pass


def start(name, until=None, network=None, light=False):
    d = trip_dir(name)
    os.makedirs(d, exist_ok=True)
    lock = os.path.join(d, ".start.lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL)
    except FileExistsError:
        raise ActionError("計測を始める", f"{name} の計測を別の所で始めている途中か、前回の開始が途中で終わった",
                          [f"netmap status {name} で様子を見る", f"何も動いていなければ {lock} を消してからやり直す"])
    started = {}
    try:
        running = {k: v for k, v in _run(d).items() if _alive(k, v, d) and k != "caffeinate"}
        if running:
            raise ActionError("計測を始める", f"{name} の計測はすでに動いている（{', '.join(running)}）",
                              [f"netmap status {name} で様子を見る", f"止めてやり直すなら netmap stop {name} の後に start"])
        meta_p = os.path.join(d, "meta.json")
        meta = json.load(open(meta_p)) if os.path.exists(meta_p) else {"name": name, "sessions": []}
        if network and meta.get("network") and network != meta["network"] and meta.get("sessions"):
            raise ActionError("計測を始める", f"{name} は回線「{meta['network']}」で記録してある",
                              ["回線を変えたなら、別の名前のフォルダで netmap start する。回線の違う記録を 1 つの便に混ぜないため"])
        kinds = LIGHT if light else ALL
        end = _until(until)
        if network:
            meta["network"] = network
        meta["sessions"].append({"start": int(time.time()), "until": int(end), "kinds": kinds})
        entry = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "netmap")
        for k in kinds:
            err = open(os.path.join(d, k + ".err"), "a")
            started[k] = _entry(subprocess.Popen([sys.executable, entry, "_probe", k, "--dir", d, "--until", str(int(end))],
                                                 stdin=subprocess.DEVNULL, stdout=err, stderr=err, start_new_session=True).pid)
        # 計測の間 Mac がアイドルで眠らないようにする。止める時刻まで効き、蓋を閉じると止まる
        # 出力を捨てる。呼び出し元の端末やパイプを握ったまま残ると、パイプの先が止める時刻まで待ち続けるため
        started["caffeinate"] = _entry(subprocess.Popen(["caffeinate", "-i", "-t", str(max(1, int(end - time.time())))],
                                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                        start_new_session=True).pid)
        _write_json(os.path.join(d, "run.json"), started)
        _write_json(meta_p, meta)
    except BaseException:
        for k, pid in started.items():
            _kill(k, pid)
        raise
    finally:
        os.close(fd)
        os.remove(lock)
    out(f"計測を始めた: {name}")
    out(f"  置き場: {d}")
    out(f"  計測: {', '.join(kinds)}")
    out(f"  止まる時刻: {datetime.fromtimestamp(end, JST):%m-%d %H:%M}（netmap stop で先に止められる）")
    out(f"  通信量の目安: 1 時間あたり約 {sum(MB_PER_H[k] for k in kinds):.0f}MB")
    if not meta.get("network"):
        out("  回線の名前が未設定。地図に出すため、次からは netmap start に --network を付ける")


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
        last = _last_epoch(os.path.join(d, k + ".tsv"), 1 if k == "speed" else 0)
        alive = _alive(k, run[k], d)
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
        out(f"途中で止まった計測がある（{', '.join(stopped)}）。それまでの記録は残っている。"
            f"続けるなら netmap stop {name} の後に netmap start {name} で全部を起動し直す。止まった理由は {d} の <計測名>.err にある")


def _last_epoch(path, col):
    rows = _tail(path, 0)
    for r in reversed(rows):
        try:
            return float(r[col])
        except (IndexError, ValueError):
            continue
    return None


def _tail(path, since):
    if not os.path.exists(path):
        return []
    out_ = []
    with open(path) as f:
        for l in f.readlines()[1:]:
            r = l.rstrip("\n").split("\t")
            if len(r) < 2:
                continue   # 書きかけの末尾の行
            try:
                if float(r[0] if r[0] not in ("dl", "ul") else r[1]) >= since:
                    out_.append(r)
            except (IndexError, ValueError):
                continue
    return out_


def stop(name):
    d = trip_dir(name)
    run = _run(d)
    done = []
    for k, pid in run.items():
        if _alive(k, pid, d):
            _kill(k, pid)
            done.append(k)
    lock = os.path.join(d, "speedtest.lock")
    os.path.exists(lock) and os.remove(lock)
    meta_p = os.path.join(d, "meta.json")
    if os.path.exists(meta_p):
        meta = json.load(open(meta_p))
        if meta.get("sessions"):
            meta["sessions"][-1]["stopped"] = int(time.time())
        _write_json(meta_p, meta)
    out(f"止めた: {', '.join(done) if done else '動いている計測は無かった'}（{name}、{hhmmss(time.time())}）")
