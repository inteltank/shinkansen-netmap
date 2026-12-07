"""共通の道具: 置き場、時刻、TSV、エラーの出し方"""
import json, math, os, re, statistics, sys
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA_ROOT = os.environ.get("NETMAP_DATA", os.path.expanduser("~/.local/share/shinkansen-netmap"))
CACHE = os.environ.get("NETMAP_CACHE", os.path.expanduser("~/.cache/shinkansen-netmap"))
# Python の既定の User-Agent は Cloudflare の速度測定の口と httpbin に 403/400 で断られる
UA = "curl/8.7.1"
# curl は先頭の -q で ~/.curlrc を読まない。利用者の設定にある認証ヘッダー等を計測先に送らないため
CURL = ["curl", "-q", "-s", "-A", UA]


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
    """便のフォルダ。名前は 1 つのフォルダ名に限る。置き場の外に書いたり、./x と x を別の便として二重に起動したりしないため"""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name or ""):
        raise ActionError("便のフォルダを決める", f"便の名前「{name}」は使えない",
                          ["英数字で始まり、英数字と . _ - だけの名前にする（例: 2026-12-24-osaka）"])
    return os.path.join(DATA_ROOT, name)


def load_thresholds(path=None):
    """判定の基準を読む。ページに文字として出す値に、HTML として働く文字が無い事を確かめる"""
    p = path or os.path.join(SKILL_DIR, "thresholds.json")
    th = json.load(open(p, encoding="utf-8"))
    texts = th["meeting"]["levels"] + th["meeting"].get("sources", []) + [v[k] for v in th["work"].values() for k in ("label", "why")]
    bad = [t for t in texts if re.search(r"[<>&\"']", str(t))] + [k for k in th["work"] if not re.fullmatch(r"[a-z_]+", k)]
    # 数値の欄は数値か null だけを許す。ページに文字として出るので、文字列を入れると HTML として働く
    nums = [th[k] for k in ("slow_s", "probe_gap_s", "smooth_km", "window_min")]
    nums += [v[k] for v in th["work"].values() for k in ("outage_s", "ul", "dl")]
    nums += [r[k] for r in th["meeting"]["rules"].values() for k in ("ul", "dl", "gap_s", "rtt_ms", "loss")]
    bad += [n for n in nums if n is not None and (isinstance(n, bool) or not isinstance(n, (int, float)))]
    bad += [k for k in ("window_min", "smooth_km") if not (isinstance(th[k], int) and not isinstance(th[k], bool) and th[k] >= 0)]
    # 変えてよいのは値と表示名だけ。判定のコードが鍵を名前で引くので、work の鍵の組と段階の鍵は変えられない
    bad += [] if set(th["work"]) == {"llm", "cosense", "slack", "artifact"} else ["work の鍵"]
    bad += [] if set(th["meeting"]["rules"]) == {"1", "2", "3"} else ["meeting.rules の鍵"]
    if bad or len(th["meeting"]["levels"]) != 4:
        raise ActionError("判定の基準を読む", f"{p} に使えない値がある: {bad or '段階は 4 つ'}",
                          ["同梱の thresholds.json を写し、値と表示名だけを変える。表示名から < > & \" ' を除き、数値の欄は数値か null にする"])
    return th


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
    # 列の数が見出しと合わない行は、計測中に書きかけだった末尾の行か壊れた行なので落とす
    return [dict(zip(head, cols)) for cols in (l.split("\t") for l in lines[1:]) if len(cols) == len(head)]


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
