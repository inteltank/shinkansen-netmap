"""共通の道具: 置き場、時刻、TSV、エラーの出し方"""
import json, math, os, statistics, sys
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_ROOT = os.environ.get("NETMAP_DATA", os.path.expanduser("~/.local/share/shinkansen-netmap"))
CACHE = os.environ.get("NETMAP_CACHE", os.path.expanduser("~/.cache/shinkansen-netmap"))
# Python の既定の User-Agent は Cloudflare の速度測定の口と httpbin に 403/400 で断られる
UA = "curl/8.7.1"


class ActionError(Exception):
    """失敗を、やろうとしていた事・今の状態・次に取れる手段で返す。読むのは利用者と AI の両方"""

    def __init__(self, goal, state, options):
        super().__init__(state)
        self.goal, self.state, self.options = goal, state, options

    def render(self):
        lines = [f"やろうとしていた事: {self.goal}", f"今の状態: {self.state}", "次に取れる手段:"]
        lines += [f"  - {o}" for o in self.options]
        return "\n".join(lines)


def trip_dir(name):
    return os.path.join(DATA_ROOT, name)


def load_thresholds(path=None):
    return json.load(open(path or os.path.join(SKILL_DIR, "thresholds.json"), encoding="utf-8"))


def hhmmss(t):
    return datetime.fromtimestamp(t, JST).strftime("%H:%M:%S")


def epoch(date, hhmm):
    fmt = "%Y-%m-%d %H:%M:%S" if hhmm.count(":") == 2 else "%Y-%m-%d %H:%M"
    return datetime.strptime(f"{date} {hhmm}", fmt).replace(tzinfo=JST).timestamp()


def read_tsv(path):
    """1 行目を見出しにした TSV。区切りが文字の \\t で書かれた行も本物のタブとして読む"""
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        lines = [l.rstrip("\n").replace("\\t", "\t") for l in f if l.strip()]
    if not lines:
        return []
    head = lines[0].split("\t")
    return [dict(zip(head, l.split("\t"))) for l in lines[1:]]


def med(xs):
    return round(statistics.median(xs), 3) if xs else None


def hav_km(a, b):
    """a, b は (lon, lat)"""
    lon1, lat1, lon2, lat2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(h))


def out(msg=""):
    print(msg, flush=True)


def fail(e):
    print(e.render(), file=sys.stderr)
    sys.exit(2)
